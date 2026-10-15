#include "lens_halcon_bridge.h"
#include "HalconCpp.h"
#include "HDevEngineCpp.h"

#include <algorithm>
#include <cstring>
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <mutex>
#include <memory>
#include <chrono>
#include <sstream>
#include <string>
#include <vector>

using namespace HalconCpp;
using namespace HDevEngineCpp;

namespace {
std::mutex inspection_mutex;
using Clock = std::chrono::steady_clock;
double milliseconds(Clock::time_point start, Clock::time_point end) {
    return std::chrono::duration<double, std::milli>(end-start).count();
}

// Only immutable compiled program/procedure state is reused. Every frame gets
// fresh images, a fresh call, and reset globals under the existing mutex.
struct InspectionRuntime {
    HDevEngine engine;
    HDevProgram program;
    HDevProcedure procedure;
    std::string path;
    std::filesystem::file_time_type program_time, library_time;
    InspectionRuntime(const std::filesystem::path& directory)
        : engine(), program(), procedure(), path(directory.string()) {
        engine.SetProcedurePath(path.c_str());
        program = HDevProgram((directory / "DSM_BV.hdev").string().c_str());
        procedure = HDevProcedure(program, "Inspection");
        program_time = std::filesystem::last_write_time(directory / "DSM_BV.hdev");
        library_time = std::filesystem::last_write_time(directory / "DSM_BV.hdpl");
    }
};
std::unique_ptr<InspectionRuntime> runtime;

std::filesystem::path algorithm_directory() {
    const char* configured = std::getenv("DSM_ALGO_DIR");
    if (configured && *configured) return std::filesystem::path(configured);
    return std::filesystem::path(DSM_ALGO_DIR);
}

class WorkingDirectoryGuard {
public:
    WorkingDirectoryGuard() : original_(std::filesystem::current_path()) {}
    ~WorkingDirectoryGuard() {
        std::error_code error;
        std::filesystem::current_path(original_, error);
    }
private:
    std::filesystem::path original_;
};

std::string json_escape(const std::string& value) {
    std::ostringstream output;
    for (const unsigned char character : value) {
        switch (character) {
            case '"': output << "\\\""; break;
            case '\\': output << "\\\\"; break;
            case '\n': output << "\\n"; break;
            case '\r': output << "\\r"; break;
            case '\t': output << "\\t"; break;
            default:
                if (character < 0x20) output << '?';
                else output << static_cast<char>(character);
        }
    }
    return output.str();
}

int copy_result(const std::string& result, char* output, int output_size) {
    if (!output || output_size <= 0) return 10;
    if (static_cast<int>(result.size()) + 1 > output_size) return 20;
    std::memcpy(output, result.c_str(), result.size() + 1);
    return 0;
}

std::string tuple_string(const HTuple& tuple, Hlong index) {
    return std::string(tuple[index].S().Text());
}

std::string trim(std::string value) {
    while (!value.empty() && std::isspace(static_cast<unsigned char>(value.front()))) value.erase(value.begin());
    while (!value.empty() && std::isspace(static_cast<unsigned char>(value.back()))) value.pop_back();
    return value;
}

std::vector<std::string> defect_names(const HTuple& results) {
    std::vector<std::string> names;
    for (Hlong tuple_index = 0; tuple_index < results.Length(); ++tuple_index) {
        const std::string value = tuple_string(results, tuple_index);
        std::vector<std::size_t> starts;
        for (const char* marker : {"Defect:", "Fail:"}) {
            std::size_t position = value.find(marker);
            while (position != std::string::npos) {
                starts.push_back(position);
                position = value.find(marker, position + 1);
            }
        }
        std::sort(starts.begin(), starts.end());
        if (starts.empty()) {
            const std::string name = trim(value);
            if (!name.empty() && name != "Pass") names.push_back(name);
            continue;
        }
        for (std::size_t index = 0; index < starts.size(); ++index) {
            const std::size_t end = index + 1 < starts.size() ? starts[index + 1] : value.size();
            const std::string name = trim(value.substr(starts[index], end - starts[index]));
            if (!name.empty() && name != "Pass") names.push_back(name);
        }
    }
    return names;
}

int clock_hour(double column, double row, double image_width, double image_height) {
    // Image coordinates grow downwards; 12 o'clock is the image top.
    const double angle = std::atan2(column - image_width / 2.0, -(row - image_height / 2.0));
    int hour = static_cast<int>(std::lround(angle * 6.0 / M_PI));
    if (hour <= 0) hour += 12;
    return hour;
}
}

extern "C" LENS_API const char* bridge_version(void) {
    return "dsm-bv-4cam-halcon-22.11";
}

extern "C" LENS_API int bridge_health_json(char* out_json, int out_size) {
    try {
        HTuple version;
        GetSystem("version", &version);
        return copy_result(std::string("{\"ready\":true,\"halcon_version\":\"")
            + json_escape(tuple_string(version, 0)) + "\"}", out_json, out_size);
    } catch (const HException& error) {
        return copy_result(std::string("{\"ready\":false,\"error\":\"")
            + json_escape(error.ErrorMessage().Text()) + "\"}", out_json, out_size);
    }
}

extern "C" LENS_API int inspect_lens_quad_json(
    const char* bright_field_path,
    const char* dark_field_path,
    const char* spot_path,
    const char* phase_contrast_path,
    char* out_json,
    int out_size
) {
    if (!bright_field_path || !dark_field_path || !spot_path || !phase_contrast_path) return 10;
    std::lock_guard<std::mutex> guard(inspection_mutex);
    WorkingDirectoryGuard working_directory_guard;
    try {
        const auto started = Clock::now();
        HObject image_bf, image_df, image_sp, image_pc;
        ReadImage(&image_bf, bright_field_path);
        ReadImage(&image_df, dark_field_path);
        ReadImage(&image_sp, spot_path);
        ReadImage(&image_pc, phase_contrast_path);
        const auto read_done = Clock::now();

        const std::filesystem::path algorithm_path = algorithm_directory();
        const std::filesystem::path program_path = algorithm_path / "DSM_BV.hdev";
        if (!std::filesystem::exists(program_path))
            throw std::runtime_error("DSM algorithm was not found: " + program_path.string());

        if (!runtime || runtime->path != algorithm_path.string()
            || runtime->program_time != std::filesystem::last_write_time(program_path)
            || runtime->library_time != std::filesystem::last_write_time(algorithm_path / "DSM_BV.hdpl")) {
            runtime.reset();
            runtime = std::make_unique<InspectionRuntime>(algorithm_path);
        }
        HDevEngine& engine = runtime->engine;

        // The exported Inspection procedure uses timing counters declared as
        // globals by DSM_BV.hdev's interactive main program.  A local
        // procedure call does not execute that main program, so initialise
        // the same state explicitly for every isolated inspection call.
        const HTuple zero(0);
        for (const char* name : {"LensLocationTime", "NonCircularTime", "MultipleLensesTime",
                                 "FlippedLensTime", "HammerEdgeTime", "DoubleEdgeTime", "Count"}) {
            engine.SetGlobalCtrlVarTuple(name, zero);
        }
        HDevProcedureCall call(runtime->procedure);
        call.SetInputIconicParamObject("ImageBF", image_bf);
        call.SetInputIconicParamObject("ImageDF", image_df);
        call.SetInputIconicParamObject("ImageSP", image_sp);
        call.SetInputIconicParamObject("ImagePC", image_pc);
        call.SetInputCtrlParamTuple("IsStepMode", HTuple(false));
        const auto execution_start = Clock::now();
        call.Execute();
        const auto execution_done = Clock::now();

        const HTuple results = call.GetOutputCtrlParamTuple("ResultString");
        const HTuple flags = call.GetOutputCtrlParamTuple("FlagsSet");
        const HTuple colors = call.GetOutputCtrlParamTuple("RegionColors");
        const HObject defect_regions = call.GetOutputIconicParamObject("DefectRegions");
        HTuple width, height;
        GetImageSize(image_bf, &width, &height);

        const std::vector<std::string> names = defect_names(results);
        HTuple region_count;
        CountObj(defect_regions, &region_count);
        const Hlong number_of_regions = region_count.Length() ? region_count[0].I() : 0;
        const double image_width = static_cast<double>(width[0].I());
        const double image_height = static_cast<double>(height[0].I());

        std::ostringstream json;
        json << "{\"status\":\"" << (!names.empty() ? "NOK" : "OK") << "\",\"defects\":[";
        bool first = true;
        for (std::size_t index = 0; index < names.size(); ++index) {
            if (!first) json << ',';
            first = false;
            json << "{\"name\":\"" << json_escape(names[index])
                 << "\",\"confidence\":1.0,\"severity\":\"major\",\"tolerance\":\"AT\"";
            if (static_cast<Hlong>(index) < flags.Length()) {
                json << ",\"position_text\":\"Flag "
                     << json_escape(tuple_string(flags, static_cast<Hlong>(index))) << "\"";
            }
            if (number_of_regions > 0) {
                const Hlong region_index = std::min<Hlong>(static_cast<Hlong>(index) + 1, number_of_regions);
                HObject selected_region, combined_region;
                SelectObj(defect_regions, &selected_region, region_index);
                Union1(selected_region, &combined_region);
                HTuple row1, column1, row2, column2, area, center_row, center_column;
                SmallestRectangle1(combined_region, &row1, &column1, &row2, &column2);
                AreaCenter(combined_region, &area, &center_row, &center_column);
                if (row1.Length() && column1.Length() && row2.Length() && column2.Length()) {
                    const double x = std::max(0.0, column1[0].D() / image_width);
                    const double y = std::max(0.0, row1[0].D() / image_height);
                    const double box_width = std::min(1.0 - x, (column2[0].D() - column1[0].D() + 1.0) / image_width);
                    const double box_height = std::min(1.0 - y, (row2[0].D() - row1[0].D() + 1.0) / image_height);
                    json << ",\"bbox_xywh_norm\":[" << x << ',' << y << ',' << box_width << ',' << box_height << ']';
                    const double normalized_dx = center_column[0].D() / image_width - .5;
                    const double normalized_dy = center_row[0].D() / image_height - .5;
                    const bool is_center_defect = std::hypot(normalized_dx, normalized_dy) < .12;
                    const bool is_large_region = box_width > .35 || box_height > .35 || box_width * box_height > .12;
                    json << ",\"position_text\":\"X " << static_cast<Hlong>(center_column[0].D())
                         << " · Y " << static_cast<Hlong>(center_row[0].D());
                    if (!is_center_defect && !is_large_region)
                        json << " (" << clock_hour(center_column[0].D(), center_row[0].D(), image_width, image_height)
                             << " o'clock)";
                    json << "\"";
                    if (area.Length()) json << ",\"size_px\":" << area[0].D();
                }
            }
            if (static_cast<Hlong>(index) < colors.Length())
                json << ",\"overlay_color\":\"" << json_escape(tuple_string(colors, static_cast<Hlong>(index))) << "\"";
            json << '}';
        }
        json << "],\"measurements\":{\"width_px\":" << width[0].I()
             << ",\"height_px\":" << height[0].I()
             << ",\"camera_count\":4"
             << ",\"image_read_ms\":" << milliseconds(started, read_done)
             << ",\"program_setup_ms\":" << milliseconds(read_done, execution_start)
             << ",\"algorithm_ms\":" << milliseconds(execution_start, execution_done)
             << ",\"overlay_serialization_ms\":" << milliseconds(execution_done, Clock::now()) << "}}";
        return copy_result(json.str(), out_json, out_size);
    } catch (const HDevEngineException& error) {
        return copy_result(std::string("{\"error\":\"HDevEngine: ")
            + json_escape(error.Message()) + "\"}", out_json, out_size);
    } catch (const HException& error) {
        return copy_result(std::string("{\"error\":\"HALCON: ")
            + json_escape(error.ErrorMessage().Text()) + "\"}", out_json, out_size);
    } catch (const std::exception& error) {
        return copy_result(std::string("{\"error\":\"")
            + json_escape(error.what()) + "\"}", out_json, out_size);
    } catch (...) {
        return 30;
    }
}
