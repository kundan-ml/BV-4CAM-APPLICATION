#pragma once

#if defined(_WIN32)
#  if defined(LENS_BRIDGE_BUILD)
#    define LENS_API __declspec(dllexport)
#  else
#    define LENS_API __declspec(dllimport)
#  endif
#else
#  define LENS_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

LENS_API const char* bridge_version(void);
LENS_API int bridge_health_json(char* out_json, int out_size);
LENS_API int inspect_lens_quad_json(
    const char* bright_field_path,
    const char* dark_field_path,
    const char* spot_path,
    const char* phase_contrast_path,
    char* out_json,
    int out_size
);

#ifdef __cplusplus
}
#endif
