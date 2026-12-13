# Select the same SDK 4 ARM9 members as HeartGold Silicon from the fork's
# manifests. Native compatibility copies live under build/game/native-sdk.
add_library(nitro_config INTERFACE)
target_compile_features(nitro_config INTERFACE c_std_11)
target_compile_definitions(nitro_config INTERFACE
    SDK_PORT SDK_AARCH64 SDK_BUILD_MACOS SDK_64BIT SDK_NATIVE_G3 SDK_VERSION_MAJOR=4
    BUGFIX_SPRITE_ANIM_SIZE HG_LIBNTR_REVISION="${LIBNTR_COMMIT}"
    SDK_CW_FORCE_EXPORT_SUPPORT SDK_TS SDK_4M SDK_FINALROM NNS_FINALROM _NITRO)
target_compile_options(nitro_config INTERFACE -fno-common)
target_include_directories(nitro_config INTERFACE "${ntr_source}/include"
    "${PROJECT_BINARY_DIR}/include" "${gen4_shared}/firmware")

set(fx_tool "${gen4_shared}/tools/gen_fx_consts")
add_executable(gen_fx_consts "${fx_tool}/main.c" "${fx_tool}/fx_data.c" "${fx_tool}/fx_encode.c")
target_compile_definitions(gen_fx_consts PRIVATE SOURCE_DIR="${ntr_source}/gen/nitro/fx")
set(fx_input "${ntr_source}/gen/nitro/fx/fx_const.csv")
set(fx_header "${PROJECT_BINARY_DIR}/include/nitro/fx/fx_const.h")
add_custom_command(OUTPUT "${fx_header}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${PROJECT_BINARY_DIR}/include/nitro/fx"
    COMMAND $<TARGET_FILE:gen_fx_consts> include/nitro/fx/fx_const.h
    DEPENDS gen_fx_consts "${fx_input}"
    WORKING_DIRECTORY "${PROJECT_BINARY_DIR}"
    VERBATIM)
add_custom_target(fx_constants DEPENDS "${fx_header}")
add_dependencies(nitro_config fx_constants)

find_library(COREFOUNDATION CoreFoundation REQUIRED)
add_library(native_host STATIC hardware_drivers/os/os.c
    "${gen4_shared}/cartridge/cartridge.c" "${gen4_shared}/cartridge/backup.c")
target_compile_definitions(native_host PRIVATE HG_CARTRIDGE_PLATINUM)
target_include_directories(native_host PUBLIC "${ntr_source}/include")
target_link_libraries(native_host PUBLIC "${COREFOUNDATION}")

function(ntr_library target)
    add_library(${target} STATIC ${ARGN})
    target_link_libraries(${target} PUBLIC nitro_config native_host)
    target_compile_options(${target} PRIVATE -include "${ntr_source}/include/pch/nitro_pch.h")
    set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${PROJECT_BINARY_DIR}/libntr")
endfunction()

include("${gen4_shared}/cmake/native_sources.cmake")

function(ntr_adapt kind source_name)
    set(input "${directory}/src/${source_name}")
    set(output "${PROJECT_BINARY_DIR}/native-sdk/${source_name}")
    list(FIND sources "${input}" index)
    if(index EQUAL -1)
        message(FATAL_ERROR "SDK source manifest no longer owns ${source_name}")
    endif()
    ntr_generate("${kind}" "${input}" "${output}")
    list(REMOVE_AT sources ${index})
    list(INSERT sources ${index} "${output}")
    set(sources "${sources}" PARENT_SCOPE)
endfunction()

add_library(nitro_sdk INTERFACE)
foreach(component os mi pxi ctrdg spi std card cp fx fs math dgt rtc gx snd)
    set(directory "${ntr_source}/libraries/${component}")
    set(manifest_path "${directory}/src/meson.build")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest_path}")
    file(READ "${manifest_path}" manifest)
    string(REGEX MATCH "lib${component}_srcs = files\\(([^)]*)\\)" declaration "${manifest}")
    if(NOT declaration)
        message(FATAL_ERROR "Source manifest changed for ${component}; inspect the pinned revision")
    endif()
    string(REGEX MATCH "if\\(sdk_version_major == 4\\)[ \t\r\n]*lib${component}_srcs \\+= files\\(([^)]*)\\)" additions "${manifest}")
    string(APPEND declaration "${additions}")
    string(REGEX MATCHALL "'[^']+\\.c'" names "${declaration}")
    set(sources)
    foreach(name IN LISTS names)
        string(REPLACE "'" "" name "${name}")
        list(APPEND sources "${directory}/src/${name}")
    endforeach()

    if(component STREQUAL "fs")
        ntr_adapt(fs-overlay fs_overlay.c)
        ntr_adapt(fs-rom fs_rom.c)
    elseif(component STREQUAL "gx")
        ntr_adapt(g3x g3x.c)
        ntr_adapt(bg-char-address gx_bgcnt.c)
        ntr_adapt(palette-transport gx_load2d.c)
    elseif(component STREQUAL "snd")
        list(APPEND sources "${directory}/src/snd_native_storage.c")
    elseif(component STREQUAL "mi")
        list(APPEND sources "${PROJECT_SOURCE_DIR}/hardware_drivers/os/mi.c")
    elseif(component STREQUAL "std")
        ntr_adapt(std-sprintf std_sprintf.c)
    endif()

    ntr_library(ntr_${component} ${sources})
    target_include_directories(ntr_${component} PRIVATE "${directory}/include" "${directory}/src")
    if(component STREQUAL "fs")
        target_include_directories(ntr_fs PRIVATE hardware_drivers/os)
    endif()
    target_link_libraries(nitro_sdk INTERFACE ntr_${component})
endforeach()
target_link_options(nitro_sdk INTERFACE -Wl,-dead_strip)

add_executable(test_sdk_crc "${gen4_tests}/test_sdk_crc.c")
target_compile_options(test_sdk_crc PRIVATE -UNDEBUG)
target_link_libraries(test_sdk_crc PRIVATE ntr_math)
add_test(NAME sdk_crc COMMAND test_sdk_crc)

add_executable(test_qsort "${gen4_tests}/test_qsort.c")
target_compile_options(test_qsort PRIVATE -UNDEBUG)
target_link_libraries(test_qsort PRIVATE ntr_math)
add_test(NAME native_qsort COMMAND test_qsort)

add_executable(test_sdk_interfaces tests/test_sdk_interfaces.c)
target_compile_options(test_sdk_interfaces PRIVATE -UNDEBUG)
target_link_libraries(test_sdk_interfaces PRIVATE nitro_sdk)
add_test(NAME sdk_interfaces COMMAND test_sdk_interfaces)

add_executable(test_host "${gen4_tests}/test_host.c")
target_compile_options(test_host PRIVATE -UNDEBUG)
target_link_libraries(test_host PRIVATE native_host)
add_test(NAME native_host COMMAND test_host)
set_tests_properties(native_host PROPERTIES TIMEOUT 10)
