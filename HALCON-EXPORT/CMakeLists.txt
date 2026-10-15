cmake_minimum_required(VERSION 3.18)
project(oaklin_dsm_halcon_bridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

set(HALCON_ROOT "$ENV{HALCONROOT}" CACHE PATH "HALCON installation root")
set(DSM_ALGO_DIR "${CMAKE_CURRENT_SOURCE_DIR}/DSM BV 4Cam")

if(NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR
    "The DSM bridge requires a 64-bit compiler and HALCON installation. "
    "For Visual Studio, configure a new build directory with -A x64.")
endif()

if(NOT HALCON_ROOT)
  message(FATAL_ERROR
    "HALCON was not found. Set HALCON_ROOT to your actual licensed HALCON "
    "development installation (for example HALCON 26.05 Progress), containing "
    "include/halconcpp/HalconCpp.h and the platform-specific lib directory.")
endif()

if(NOT EXISTS "${HALCON_ROOT}/include/halconcpp/HalconCpp.h")
  message(FATAL_ERROR
    "Invalid HALCON_ROOT='${HALCON_ROOT}': include/halconcpp/HalconCpp.h does not exist. "
    "Install the matching HALCON development package or pass its actual install directory.")
endif()

if(NOT EXISTS "${HALCON_ROOT}/include/hdevengine/HDevEngineCpp.h")
  message(FATAL_ERROR "HALCON HDevEngine C++ headers are required for the local Inspection procedure.")
endif()

foreach(required_file DSM_BV.hdev DSM_BV.hdpl)
  if(NOT EXISTS "${DSM_ALGO_DIR}/${required_file}")
    message(FATAL_ERROR "Missing DSM algorithm file: ${DSM_ALGO_DIR}/${required_file}")
  endif()
endforeach()

if(WIN32)
  set(HALCON_PLATFORM "x64-win64")
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  set(HALCON_PLATFORM "x64-linux")
else()
  message(FATAL_ERROR "This bridge build supports Windows x64 and Linux x64.")
endif()
set(HALCON_LIBRARY_DIR "${HALCON_ROOT}/lib/${HALCON_PLATFORM}")

if(NOT IS_DIRECTORY "${HALCON_LIBRARY_DIR}")
  message(FATAL_ERROR
    "HALCON libraries were not found at '${HALCON_LIBRARY_DIR}'. "
    "Install the ${HALCON_PLATFORM} development files; a Linux .so cannot be used on Windows.")
endif()

find_library(HALCONCPP_LIBRARY NAMES halconcpp HINTS "${HALCON_LIBRARY_DIR}" NO_DEFAULT_PATH REQUIRED)
find_library(HDEVENGINECPP_LIBRARY NAMES hdevenginecpp HINTS "${HALCON_LIBRARY_DIR}" NO_DEFAULT_PATH REQUIRED)

add_library(lens_halcon_dsm_bridge SHARED src/dsm_halcon_bridge.cpp)
target_include_directories(lens_halcon_dsm_bridge PRIVATE include "${HALCON_ROOT}/include" "${HALCON_ROOT}/include/halconcpp" "${HALCON_ROOT}/include/hdevengine")
target_link_libraries(lens_halcon_dsm_bridge PRIVATE "${HALCONCPP_LIBRARY}" "${HDEVENGINECPP_LIBRARY}")
target_compile_definitions(lens_halcon_dsm_bridge PRIVATE
  LENS_BRIDGE_BUILD=1
  DSM_ALGO_DIR="${DSM_ALGO_DIR}"
)
if(WIN32)
  # M_PI is used for clock-position labels; MSVC requires this definition
  # before <cmath>. Prevent Windows SDK min/max macros affecting std::min/max.
  target_compile_definitions(lens_halcon_dsm_bridge PRIVATE _USE_MATH_DEFINES NOMINMAX)
endif()
if(MSVC)
  # Preserve UTF-8 position labels independently of the Windows system locale.
  target_compile_options(lens_halcon_dsm_bridge PRIVATE /utf-8)
endif()
set_target_properties(lens_halcon_dsm_bridge PROPERTIES
  OUTPUT_NAME "lens_halcon_dsm_bridge"
  BUILD_RPATH "${HALCON_LIBRARY_DIR}"
  INSTALL_RPATH "${HALCON_LIBRARY_DIR}"
)

message(STATUS "HALCON root: ${HALCON_ROOT}")
message(STATUS "HALCON platform: ${HALCON_PLATFORM}")
message(STATUS "DSM algorithm: ${DSM_ALGO_DIR}")
