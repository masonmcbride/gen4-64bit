# Select the SDK 4 ARM9 sources from libntr for both Windows games.
if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(ARM64|arm64|aarch64)$")
    set(GEN4_SDK_CPU SDK_AARCH64)
else()
    set(GEN4_SDK_CPU SDK_X86)
endif()
add_library(nitro_config INTERFACE)
target_compile_features(nitro_config INTERFACE c_std_11)
target_compile_definitions(nitro_config INTERFACE
    SDK_PORT ${GEN4_SDK_CPU} SDK_BUILD_WIN64 SDK_64BIT SDK_NATIVE_G3 SDK_VERSION_MAJOR=4
    BUGFIX_SPRITE_ANIM_SIZE HG_LIBNTR_REVISION="${LIBNTR_COMMIT}"
    SDK_CW_FORCE_EXPORT_SUPPORT SDK_TS SDK_4M SDK_FINALROM NNS_FINALROM _NITRO)
target_compile_options(nitro_config INTERFACE -fno-common -ffunction-sections -fdata-sections)
target_include_directories(nitro_config INTERFACE "${ntr_source}/include"
    "${GEN4_GENERATED}/include" "${gen4_common}/firmware"
    "${gen4_common}" "${gen4_common}/runtime" "${gen4_common}/wireless"
        "${gen4_common}/graphics" "${gen4_common}/overlays")

add_executable(gen_fx_consts IMPORTED GLOBAL)
set_target_properties(gen_fx_consts PROPERTIES IMPORTED_LOCATION "${GEN4_FX_GENERATOR}")
set(fx_input "${ntr_source}/gen/nitro/fx/fx_const.csv")
set(fx_header "${GEN4_GENERATED}/include/nitro/fx/fx_const.h")
add_custom_command(OUTPUT "${fx_header}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${GEN4_GENERATED}/include/nitro/fx"
    COMMAND $<TARGET_FILE:gen_fx_consts> include/nitro/fx/fx_const.h
    DEPENDS gen_fx_consts "${fx_input}"
    WORKING_DIRECTORY "${GEN4_GENERATED}" VERBATIM)
add_custom_target(fx_constants DEPENDS "${fx_header}")
add_dependencies(nitro_config fx_constants)
add_library(native_host ALIAS ntr_windows_host)

set(native_sdk "${GEN4_GENERATED}/sdk")
gen4_sdk_libraries()
target_link_options(nitro_sdk INTERFACE -Wl,--gc-sections)
# The original SDK thread registry still uses its existing POSIX lock contract.
# LLVM-MinGW supplies that Windows implementation; host services use Win32 above.
target_link_libraries(nitro_sdk INTERFACE winpthread)
