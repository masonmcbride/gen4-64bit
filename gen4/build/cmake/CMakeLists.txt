cmake_minimum_required(VERSION 3.30)
if(CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_CURRENT_LIST_DIR)
    project(gen4_tools LANGUAGES C CXX)
else()
    # The game projects include this file to build against the same Win32 host.
    set(GEN4_STAGE windows-game)
endif()
include("${GEN4_ROOT}/gen4/common/compiler/native_sources.cmake")
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
include("${gen4_tests}/checks.cmake")
if(WIN32)
    # Make PE images independent of the wall clock at link time.
    if(NOT CMAKE_C_COMPILER_ID STREQUAL "Clang")
        message(FATAL_ERROR "Use Clang for Windows x64")
    endif()
    if(MINGW)
        # Link libc++ and libunwind into the executables. The OS supplies UCRT.
        add_link_options(-static LINKER:--no-insert-timestamp LINKER:--gc-sections)
    else()
        set(CMAKE_MSVC_RUNTIME_LIBRARY MultiThreaded)
        set(CMAKE_LINKER_TYPE LLD)
        add_link_options(LINKER:/timestamp:0 LINKER:/opt:ref)
    endif()
    include_directories("${gen4_common}/runtime/windows/sdk")
    add_compile_definitions(NOMINMAX _CRT_SECURE_NO_WARNINGS)
endif()

function(gen4_windows_resources work)
    string(JSON upstream GET "${gen4_pins}" games "${GEN4_GAME}" upstream)
    set(banner "${gen4_upstream}/${upstream}/${GEN4_GAME}.us/icon.png")
    set(generator "${gen4_root}/gen4/build/desktop.py")
    get_filename_component(tools "${CMAKE_C_COMPILER}" DIRECTORY)
    set(rc "${tools}/llvm-rc${gen4_host_suffix}")
    add_custom_command(OUTPUT "${work}/game.res"
        BYPRODUCTS "${work}/game.ico" "${work}/game.rc"
        COMMAND "${Python3_EXECUTABLE}" -B "${generator}" --windows-resources "${GEN4_GAME}" "${banner}" "${work}"
        COMMAND "${CMAKE_COMMAND}" -E chdir "${work}" "${rc}" /fo game.res game.rc
        DEPENDS "${banner}" "${generator}" "${rc}" VERBATIM)
    set_source_files_properties("${work}/game.res" PROPERTIES EXTERNAL_OBJECT TRUE)
    foreach(target IN LISTS ARGN)
        target_sources(${target} PRIVATE "${work}/game.res")
    endforeach()
endfunction()

function(gen4_windows_host)
    # Shared host implementation consumed by both games; no engine replacement.
    add_library(ntr_windows_host STATIC
        "${gen4_common}/runtime/host.cpp" "${gen4_common}/runtime/image_file.c"
        "${gen4_common}/overlays/overlay_native.c")
    target_include_directories(ntr_windows_host PUBLIC "${gen4_common}/runtime" "${gen4_common}/overlays")
    target_include_directories(ntr_windows_host PUBLIC "${ntr_source}/include")
    target_compile_features(ntr_windows_host PUBLIC c_std_11 PRIVATE cxx_std_17)
    target_compile_definitions(ntr_windows_host PRIVATE _WIN32_WINNT=0x0602)
    gen4_network(ntr_windows_host "${GEN4_GAME}")
    target_link_libraries(ntr_windows_host PUBLIC user32 ws2_32)
    # CMake's MSVC ABI link rule uses -nostdlib. G3 fixed-point division
    # needs Clang's 128-bit integer helpers even with the Microsoft CRT.
    if(NOT MINGW AND NOT GEN4_COMPILER_RT)
        execute_process(COMMAND "${CMAKE_C_COMPILER}" -print-resource-dir
            OUTPUT_VARIABLE resource_dir OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
        set(GEN4_COMPILER_RT "${resource_dir}/lib/windows/clang_rt.builtins-x86_64.lib")
    endif()
    if(NOT MINGW)
        target_link_libraries(ntr_windows_host PUBLIC "${GEN4_COMPILER_RT}")
    endif()
    target_compile_options(ntr_windows_host PRIVATE -Wall -Wextra -Werror)
    add_library(ntr_windows_desktop STATIC "${gen4_common}/runtime/windows/desktop.c")
    target_compile_features(ntr_windows_desktop PUBLIC c_std_11)
    target_compile_options(ntr_windows_desktop PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(ntr_windows_desktop PUBLIC ntr_windows_host gdi32 ole32 avrt normaliz)
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    gen4_guest_runtime(ntr_guest32)
    target_include_directories(ntr_guest32 PUBLIC "${gen4_common}/guest32")

    set(vulkan_root "${gen4_common}/graphics/vulkan")
    if(NOT EXISTS "${GLSLANG_VALIDATOR}")
        message(FATAL_ERROR "Missing the pinned glslang compiler")
    endif()
    add_library(ntr_vulkan_ds STATIC "${vulkan_root}/device.cpp"
        "${vulkan_root}/raster.cpp" "${vulkan_root}/renderer.cpp")
    target_include_directories(ntr_vulkan_ds PUBLIC "${gen4_common}/graphics" "${ntr_source}/include"
        PRIVATE "${GEN4_GENERATED}" "${GEN4_VULKAN_INCLUDE}")
    target_compile_features(ntr_vulkan_ds PUBLIC cxx_std_17)
    target_compile_options(ntr_vulkan_ds PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(ntr_vulkan_ds PRIVATE ntr_windows_desktop)

    function(ntr_vulkan_pipeline shader)
        set(outputs)
        if(shader MATCHES "^g[23]$")
            set(source "${gen4_common}/graphics/${shader}.glsl")
        else()
            set(source "${vulkan_root}/${shader}.glsl")
        endif()
        foreach(stage IN LISTS ARGN)
            set(output "${GEN4_GENERATED}/${shader}_${stage}.spv")
            set(validate)
            if(SPIRV_VAL)
                set(validate COMMAND "${SPIRV_VAL}" --target-env vulkan1.1 "${output}")
            endif()
            add_custom_command(OUTPUT "${output}"
                COMMAND "${CMAKE_COMMAND}" -E make_directory "${GEN4_GENERATED}"
                COMMAND "${GLSLANG_VALIDATOR}" --glsl-version 450 -V --target-env vulkan1.1 -S ${stage} "${source}" -o "${output}"
                ${validate}
                DEPENDS "${source}" "${GLSLANG_VALIDATOR}" ${SPIRV_VAL} VERBATIM)
            list(APPEND outputs "${output}")
        endforeach()
        set(header "${GEN4_GENERATED}/${shader}_spirv.h")
        gen4_shader_header("${header}" ${outputs})
        target_sources(ntr_vulkan_ds PRIVATE "${header}")
    endfunction()

    ntr_vulkan_pipeline(raster vert frag)
    ntr_vulkan_pipeline(g2 comp)
    ntr_vulkan_pipeline(g3 vert frag comp)
    set_source_files_properties("${vulkan_root}/device.cpp" "${vulkan_root}/raster.cpp"
        PROPERTIES COMPILE_OPTIONS -Wno-missing-field-initializers)
endfunction()

if(GEN4_STAGE STREQUAL "compiler")
    gen4_guest_compiler()

elseif(GEN4_STAGE STREQUAL "assets")
    if(WIN32)
        include_directories("${CMAKE_CURRENT_LIST_DIR}/windows/crt")
    endif()
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_OUTPUT_ROOT}/bin/tools")
    gen4_fx_constants("${GEN4_OUTPUT_ROOT}/generated")
    if(GEN4_GAME_SOURCE)
        include("${GEN4_GAME_SOURCE}/assets/assets.cmake")
    endif()

elseif(GEN4_STAGE STREQUAL "windows-sources")
    string(JSON upstream GET "${gen4_pins}" games "${GEN4_GAME}" upstream)
    file(REAL_PATH "${gen4_upstream}/${upstream}" game_source)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
    if(GEN4_GUEST_LLVM)
        set(lowerer "${GEN4_BIN}/tools/guest32-lower${gen4_host_suffix}")
        if(NOT EXISTS "${lowerer}")
            message(FATAL_ERROR "Build --stage compiler for this game/target first.")
        endif()
        add_executable(guest32-lower IMPORTED)
        set_target_properties(guest32-lower PROPERTIES IMPORTED_LOCATION "${lowerer}"
            GEN4_LLVM_TOOLS_DIR "${GEN4_GUEST_LLVM}")
    endif()
    gen4_string_checks("${GEN4_GAME}")

elseif(GEN4_STAGE STREQUAL "windows-host")
    if(NOT CMAKE_RUNTIME_OUTPUT_DIRECTORY)
        set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/../../bin")
    endif()
    set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
    gen4_windows_host()
    export(TARGETS ntr_windows_host ntr_windows_desktop ntr_guest32 ntr_vulkan_ds
        FILE "${CMAKE_BINARY_DIR}/host.cmake")
    gen4_windows_host_checks()
    gen4_windows_resources("${CMAKE_BINARY_DIR}/desktop" test_windows_heartgold test_windows_platinum)

elseif(GEN4_STAGE MATCHES "^windows-(sdk|game)$")
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
    # Preserve include order and warning policy across project boundaries.
    set(CMAKE_NO_SYSTEM_FROM_IMPORTED ON)
    include("${CMAKE_BINARY_DIR}/../host/host.cmake")
    add_library(native_host ALIAS ntr_windows_host)
    add_custom_target(fx_constants DEPENDS "${GEN4_GENERATED}/include/nitro/fx/fx_const.h")

    if(GEN4_STAGE STREQUAL "windows-sdk")
        gen4_windows_sdk()
        get_target_property(components nitro_sdk INTERFACE_LINK_LIBRARIES)
        export(TARGETS nitro_config nitro_sdk ${components} FILE "${CMAKE_BINARY_DIR}/sdk.cmake")
        gen4_math_checks()
        return()
    endif()

    include("${CMAKE_BINARY_DIR}/../sdk/sdk.cmake")
    gen4_simulation("${GEN4_GAME}" "${GEN4_GENERATED}/sdk")

    gen4_game("${GEN4_GAME}")
    gen4_windows_resources("${GEN4_GENERATED}/desktop" ${GEN4_GAME})
    target_link_libraries(${GEN4_GAME} PRIVATE nitro_sdk ntr_guest32)
    if(NOT MINGW)
        target_link_options(${GEN4_GAME} PRIVATE LINKER:/errorlimit:0)
    endif()
    set_target_properties(${GEN4_GAME} PROPERTIES LINKER_LANGUAGE CXX)

    get_target_property(sdk_resident nitro_sdk INTERFACE_LINK_LIBRARIES)
    list(APPEND sdk_resident ntr_windows_host ntr_windows_desktop ntr_guest32)
    gen4_windows_game_checks()

else()
    message(FATAL_ERROR "Unknown GEN4_STAGE '${GEN4_STAGE}'")
endif()
