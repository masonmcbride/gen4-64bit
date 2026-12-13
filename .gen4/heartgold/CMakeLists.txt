cmake_minimum_required(VERSION 3.30)
project(heartgold_silicon LANGUAGES C CXX)
if(WIN32)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../../.gen4/build/cmake/windows-game.cmake")
    return()
endif()
set(HG_SDK_ADAPTER "${PROJECT_SOURCE_DIR}/cmake/native_sources.py")
set(HG_SDK_ADAPTER_INPUTS "${HG_SDK_ADAPTER}" "${PROJECT_SOURCE_DIR}/cmake/data/catalogue.json.gz")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${HG_SDK_ADAPTER_INPUTS})
# The native decoder and source adapter share one canonical template record.
set(hg_source_catalogue "${PROJECT_SOURCE_DIR}/cmake/data/catalogue.json.gz")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_source_catalogue}")
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
execute_process(COMMAND "${Python3_EXECUTABLE}" -B
    "${PROJECT_SOURCE_DIR}/cmake/native_image_graph.py" --task catalogue
    OUTPUT_VARIABLE hg_source_catalogue_json COMMAND_ERROR_IS_FATAL ANY)
string(JSON hg_cell_view GET "${hg_source_catalogue_json}" cell_view_template)
file(GENERATE OUTPUT "${PROJECT_BINARY_DIR}/native-sdk/cell_view.inc" CONTENT "${hg_cell_view}")
include_directories("${PROJECT_BINARY_DIR}/native-sdk")
# Source and ABI regression tests inspect the actual compiler invocations.
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
# Emit each static archive's index in the creating command. CMake still removes
# the previous archive first, so deleted members cannot survive regeneration.
foreach(hg_archive_language C CXX OBJCXX)
    set(CMAKE_${hg_archive_language}_ARCHIVE_CREATE "<CMAKE_AR> qcs <TARGET> <LINK_FLAGS> <OBJECTS>")
    set(CMAKE_${hg_archive_language}_ARCHIVE_APPEND "<CMAKE_AR> qs <TARGET> <LINK_FLAGS> <OBJECTS>")
    set(CMAKE_${hg_archive_language}_ARCHIVE_FINISH "")
endforeach()


# --- 1. Pinned repositories ---------------------------------------------------
set(HEARTGOLD_URL https://github.com/ctrl-cheeb-del/pokeheartgold.git)
set(HEARTGOLD_COMMIT 6d2947303134256e90144b6aaedc5c3cf6a593d2)
set(LIBNTR_URL https://github.com/masonmcbride/libntr.git)
set(LIBNTR_COMMIT 3e9746c2ec48929af1657abc610869491d08b1bb)

# --- 2. Native platform and source compiler -----------------------------------
if(NOT APPLE OR NOT CMAKE_HOST_SYSTEM_PROCESSOR STREQUAL "arm64")
    message(FATAL_ERROR "Use native Apple Silicon")
endif()
if(NOT (CMAKE_C_COMPILER_ID STREQUAL "AppleClang" AND CMAKE_CXX_COMPILER_ID STREQUAL "AppleClang") AND
   NOT (CMAKE_C_COMPILER_ID STREQUAL "Clang" AND CMAKE_CXX_COMPILER_ID STREQUAL "Clang" AND
        CMAKE_C_COMPILER_VERSION VERSION_GREATER_EQUAL 23 AND CMAKE_C_COMPILER_VERSION VERSION_LESS 24 AND
        CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 23 AND CMAKE_CXX_COMPILER_VERSION VERSION_LESS 24))
    message(FATAL_ERROR "Use a matching Apple Clang or LLVM 23 C/C++ compiler pair")
endif()
# Native artifacts must use Darwin archive indexes, including when LLVM's C
# frontend is selected. Its default llvm-ar selection emits GNU indexes.
set(CMAKE_AR /usr/bin/ar CACHE FILEPATH "Native Darwin archiver" FORCE)
set(CMAKE_RANLIB /usr/bin/ranlib CACHE FILEPATH "Native Darwin archive indexer" FORCE)
set(CMAKE_AR /usr/bin/ar)
set(CMAKE_RANLIB /usr/bin/ranlib)
# Objective-C++ implements the platform frameworks and keeps the platform
# compiler even when ordinary C uses the shared LLVM frontend.
execute_process(COMMAND xcrun --find clang++ OUTPUT_VARIABLE hg_platform_cxx
    OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
set(CMAKE_OBJCXX_COMPILER "${hg_platform_cxx}" CACHE FILEPATH "Platform Objective-C++ compiler" FORCE)
if(CMAKE_C_COMPILER_ID STREQUAL "Clang")
    # Match the established Apple C frontend's diagnostic policy for legacy
    # source interfaces; retain the diagnostic instead of changing source casts.
    add_compile_options($<$<COMPILE_LANGUAGE:C>:-Wno-error=incompatible-pointer-types>)
endif()

set(CMAKE_OSX_ARCHITECTURES arm64)
find_package(Git REQUIRED)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
file(MAKE_DIRECTORY "${PROJECT_SOURCE_DIR}/upstream")
find_library(COREFOUNDATION CoreFoundation REQUIRED)

# --- 3. Safe, offline-capable source checkouts ---------------------------------
function(dependency name url revision)
    set(source "${PROJECT_SOURCE_DIR}/upstream/${name}")
    set(head "")
    if(EXISTS "${source}")
        if(NOT EXISTS "${source}/.git")
            message(FATAL_ERROR "${source} is not a managed Git checkout; move it aside")
        endif()
        execute_process(
            COMMAND "${GIT_EXECUTABLE}" -C "${source}" rev-parse HEAD
            OUTPUT_VARIABLE head OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY
        )
        if(NOT head STREQUAL revision)
            execute_process(
                COMMAND "${GIT_EXECUTABLE}" -C "${source}" status --porcelain --untracked-files=all
                OUTPUT_VARIABLE dirty COMMAND_ERROR_IS_FATAL ANY
            )
            if(dirty)
                message(FATAL_ERROR "${source} has local changes. Commit or move them aside before changing its pin.")
            endif()
        endif()
    else()
        execute_process(
            COMMAND "${GIT_EXECUTABLE}" clone --no-checkout --no-tags --no-recurse-submodules "${url}" "${source}"
            RESULT_VARIABLE failed ERROR_VARIABLE error
        )
        if(failed)
            message(FATAL_ERROR "Cannot clone ${name} from ${url} (${failed}): ${error}. Check network access; existing checkouts are never recloned.")
        endif()
    endif()
    if(NOT head STREQUAL revision)
        execute_process(
            COMMAND "${GIT_EXECUTABLE}" -C "${source}" cat-file -e "${revision}^{commit}"
            RESULT_VARIABLE missing OUTPUT_QUIET ERROR_QUIET
        )
        if(missing)
            execute_process(
                COMMAND "${GIT_EXECUTABLE}" -C "${source}" fetch --no-tags --no-recurse-submodules "${url}" "${revision}"
                RESULT_VARIABLE failed ERROR_VARIABLE error
            )
            if(failed)
                message(FATAL_ERROR "Cannot fetch ${name} commit ${revision}: ${error}. Check the pin and network access; the working tree was not switched.")
            endif()
        endif()
        execute_process(
            COMMAND "${GIT_EXECUTABLE}" -C "${source}" checkout --no-overwrite-ignore --detach "${revision}"
            COMMAND_ERROR_IS_FATAL ANY
        )
    endif()
    execute_process(
        COMMAND "${GIT_EXECUTABLE}" -C "${source}" rev-parse HEAD
        OUTPUT_VARIABLE actual OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY
    )
    if(NOT actual STREQUAL revision)
        message(FATAL_ERROR "${name}: expected ${revision}, found ${actual}")
    endif()
    execute_process(COMMAND "${GIT_EXECUTABLE}" -C "${source}" status --porcelain --untracked-files=all
        OUTPUT_VARIABLE dirty COMMAND_ERROR_IS_FATAL ANY)
    if(dirty)
        message(FATAL_ERROR "${name} must match its pinned commit with a clean working tree; existing changes are preserved.")
    endif()

endfunction()

include("${PROJECT_SOURCE_DIR}/../../.gen4/build/cmake/workspace.cmake")

# --- 4. Source roots ---------------------------------------------------------
file(REAL_PATH "${PROJECT_SOURCE_DIR}/upstream/pokeheartgold" game_source)
file(REAL_PATH "${PROJECT_SOURCE_DIR}/upstream/libntr" ntr_source)
# --- 5. Fixed-point constants: original C generator, libntr's pinned CSV --------
set(fx_tool "${game_source}/tools/gen_fx_consts")
add_executable(gen_fx_consts "${fx_tool}/main.c" "${fx_tool}/fx_data.c" "${fx_tool}/fx_encode.c")
target_compile_definitions(gen_fx_consts PRIVATE SOURCE_DIR="${ntr_source}/gen/nitro/fx"
    HG_GAME_REVISION="${HEARTGOLD_COMMIT}")
set(fx_header "${PROJECT_BINARY_DIR}/include/nitro/fx/fx_const.h")
add_custom_command(OUTPUT "${fx_header}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${PROJECT_BINARY_DIR}/include/nitro/fx"
    # The original tool derives its C guard from argv[1]; keep that path relative.
    COMMAND $<TARGET_FILE:gen_fx_consts> include/nitro/fx/fx_const.h
    DEPENDS gen_fx_consts "${ntr_source}/gen/nitro/fx/fx_const.csv"
    WORKING_DIRECTORY "${PROJECT_BINARY_DIR}"
    VERBATIM)
add_custom_target(fx_constants DEPENDS "${fx_header}")

# --- 6. Native host services --------------------------------------------------
add_library(native_host STATIC "${gen4_shared}/cartridge/cartridge.c" "${gen4_shared}/cartridge/backup.c" hardware_drivers/os/os.c hardware_drivers/wireless/mb_native.c)
target_compile_definitions(native_host PRIVATE HG_CARTRIDGE_HEARTGOLD)
target_sources(native_host PRIVATE "${gen4_shared}/wireless/native_network.c")
target_include_directories(native_host PUBLIC "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless"
    "${gen4_shared}/wireless")
target_include_directories(native_host PUBLIC "${ntr_source}/include")
target_link_libraries(native_host PUBLIC "${COREFOUNDATION}")
add_library(nitro_config INTERFACE)
target_compile_features(nitro_config INTERFACE c_std_11)
target_compile_definitions(nitro_config INTERFACE
    SDK_PORT SDK_AARCH64 SDK_BUILD_MACOS SDK_64BIT SDK_NATIVE_G3 SDK_VERSION_MAJOR=4
    # Use the original source's sizeof-based sprite animation storage. The DS
    # 29-word buffer cannot contain the native pointer-bearing records.
    BUGFIX_SPRITE_ANIM_SIZE
    HG_LIBNTR_REVISION="${LIBNTR_COMMIT}"
    SDK_CW_FORCE_EXPORT_SUPPORT SDK_TS SDK_4M SDK_FINALROM NNS_FINALROM _NITRO)
target_compile_options(nitro_config INTERFACE -fno-common)
target_include_directories(nitro_config INTERFACE "${ntr_source}/include" "${PROJECT_BINARY_DIR}/include")
target_include_directories(nitro_config INTERFACE "${gen4_shared}" "${gen4_shared}/firmware")

# Native Metal raster target: an actual offscreen GPU pipeline, not a simulator
# G3SIM symbol shim. DS command/state translation is integrated separately.
enable_language(OBJCXX)
find_library(HG_METAL_FRAMEWORK Metal REQUIRED)
find_library(HG_FOUNDATION_FRAMEWORK Foundation REQUIRED)
find_library(HG_SECURITY_FRAMEWORK Security REQUIRED)
target_sources(native_host PRIVATE "${gen4_shared}/wireless/native_http.mm" "${gen4_shared}/wireless/native_http_trust.mm")
target_sources(native_host PRIVATE hardware_drivers/wireless/local_plaza_join.mm)
set_source_files_properties(hardware_drivers/wireless/local_plaza_join.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
set_source_files_properties("${gen4_shared}/wireless/native_http.mm" "${gen4_shared}/wireless/native_http_trust.mm" PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
target_link_libraries(native_host PUBLIC "${HG_FOUNDATION_FRAMEWORK}" "${HG_SECURITY_FRAMEWORK}")
find_library(HG_APPKIT_FRAMEWORK AppKit REQUIRED)
find_library(HG_CORETEXT_FRAMEWORK CoreText REQUIRED)
set(hg_unicode_map "${PROJECT_BINARY_DIR}/native-sdk/hg_unicode_map.inc")
add_custom_command(OUTPUT "${hg_unicode_map}"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tools/unicode_map.py"
        --charmap "${PROJECT_SOURCE_DIR}/upstream/pokeheartgold/charmap.txt" --output "${hg_unicode_map}"
    DEPENDS tools/unicode_map.py upstream/pokeheartgold/charmap.txt VERBATIM)
add_custom_target(hg_unicode_map DEPENDS "${hg_unicode_map}")
add_dependencies(native_host hg_unicode_map)
target_sources(native_host PRIVATE hardware_drivers/os/unicode_text.mm)
set_source_files_properties(hardware_drivers/os/unicode_text.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
target_compile_features(native_host PRIVATE cxx_std_17)
target_link_libraries(native_host PUBLIC "${HG_APPKIT_FRAMEWORK}" "${HG_CORETEXT_FRAMEWORK}")
add_executable(test_unicode_text tests/test_unicode_text.mm)
set(hg_unicode_fixture "${PROJECT_BINARY_DIR}/native-sdk/unicode_game_fixture.c")
add_custom_command(OUTPUT "${hg_unicode_fixture}"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tests/unicode_game_fixture.py" "${hg_unicode_fixture}"
    DEPENDS tests/unicode_game_fixture.py tests/test_radio_distribution.py tools/radio/encode_distribution.py tools/unicode_map.py
        cmake/native_sources.py cmake/native_image_graph.py cmake/data/catalogue.json.gz
        upstream/pokeheartgold/src/font_data.c upstream/pokeheartgold/src/application/main_menu/wonder_card_album.c
        upstream/pokeheartgold/src/naming_screen.c
        upstream/pokeheartgold/src/text.c upstream/pokeheartgold/src/string_control_code.c upstream/pokeheartgold/charmap.txt VERBATIM)
target_sources(test_unicode_text PRIVATE "${hg_unicode_fixture}")
target_compile_options(test_unicode_text PRIVATE -fobjc-arc -UNDEBUG)
target_compile_features(test_unicode_text PRIVATE cxx_std_17)
target_compile_definitions(test_unicode_text PRIVATE HG_SOURCE_DIR="${PROJECT_SOURCE_DIR}")
target_include_directories(test_unicode_text PRIVATE hardware_drivers/os)
target_link_libraries(test_unicode_text PRIVATE native_host)
add_test(NAME native_unicode_text COMMAND test_unicode_text "${PROJECT_BINARY_DIR}/tests/unicode-glyphs.png")
set_tests_properties(native_unicode_text PROPERTIES TIMEOUT 30)
find_library(HG_QUARTZCORE_FRAMEWORK QuartzCore REQUIRED)
find_library(HG_AUDIOTOOLBOX_FRAMEWORK AudioToolbox REQUIRED)
find_library(HG_GAMECONTROLLER_FRAMEWORK GameController REQUIRED)
add_library(hg_desktop STATIC hardware_drivers/os/desktop.mm hardware_drivers/os/trainer_input.mm)
target_compile_options(hg_desktop PRIVATE -fobjc-arc)
target_compile_features(hg_desktop PRIVATE cxx_std_17)
target_include_directories(hg_desktop PUBLIC "${ntr_source}/include")
target_link_libraries(hg_desktop PUBLIC "${HG_APPKIT_FRAMEWORK}" "${HG_AUDIOTOOLBOX_FRAMEWORK}" "${HG_METAL_FRAMEWORK}" "${HG_QUARTZCORE_FRAMEWORK}" "${HG_GAMECONTROLLER_FRAMEWORK}")
add_executable(test_trainer_input tests/test_trainer_input.mm)
target_compile_options(test_trainer_input PRIVATE -fobjc-arc -UNDEBUG)
target_link_libraries(test_trainer_input PRIVATE hg_desktop)
add_test(NAME native_trainer_input COMMAND test_trainer_input)
set_tests_properties(native_trainer_input PROPERTIES TIMEOUT 20)
add_library(hg_metal_raster STATIC hardware_drivers/metal/metal_raster.mm)
target_include_directories(hg_metal_raster PUBLIC "${PROJECT_SOURCE_DIR}/hardware_drivers/metal")
target_compile_options(hg_metal_raster PRIVATE -fobjc-arc)
target_link_libraries(hg_metal_raster PUBLIC
    "${HG_METAL_FRAMEWORK}" "${HG_FOUNDATION_FRAMEWORK}")

set(HG_METAL_SHADER_INPUT "${PROJECT_SOURCE_DIR}/hardware_drivers/metal/ds_graphics.metal")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${HG_METAL_SHADER_INPUT}")
file(READ "${HG_METAL_SHADER_INPUT}" HG_METAL_SHADER_SOURCE)
file(MAKE_DIRECTORY "${PROJECT_BINARY_DIR}/native")
configure_file("${PROJECT_SOURCE_DIR}/hardware_drivers/metal/shader.h.in"
    "${PROJECT_BINARY_DIR}/native/hg_ds_graphics_shader.h" @ONLY)
set(HG_METAL_LIBRARY "${PROJECT_BINARY_DIR}/native/ds_graphics.metallib")
set(HG_METAL_LIBRARY_HEADER "${PROJECT_BINARY_DIR}/native/hg_ds_graphics_library.h")
add_custom_command(OUTPUT "${HG_METAL_LIBRARY}" "${HG_METAL_LIBRARY_HEADER}"
    COMMAND xcrun -sdk macosx metal -std=metal3.1 -fno-fast-math
        -c "${HG_METAL_SHADER_INPUT}" -o "${PROJECT_BINARY_DIR}/native/ds_graphics.air"
    COMMAND xcrun -sdk macosx metallib "${PROJECT_BINARY_DIR}/native/ds_graphics.air"
        -o "${HG_METAL_LIBRARY}"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/assets/asset_manifest.py"
        --task embed_metal --input "${HG_METAL_LIBRARY}" --output "${HG_METAL_LIBRARY_HEADER}"
    DEPENDS "${HG_METAL_SHADER_INPUT}" "${PROJECT_SOURCE_DIR}/cmake/assets/asset_manifest.py"
    BYPRODUCTS "${PROJECT_BINARY_DIR}/native/ds_graphics.air"
    VERBATIM)
add_library(hg_g3_metal STATIC hardware_drivers/metal/g3_metal.mm
    hardware_drivers/metal/lighting_capture.cpp "${HG_METAL_LIBRARY_HEADER}")
target_include_directories(hg_g3_metal PRIVATE "${PROJECT_BINARY_DIR}/native")
target_include_directories(hg_g3_metal PRIVATE "${PROJECT_SOURCE_DIR}/hardware_drivers/os")
target_include_directories(hg_g3_metal PUBLIC "${ntr_source}/include")
target_compile_features(hg_g3_metal PRIVATE cxx_std_17)
target_compile_options(hg_g3_metal PRIVATE -fobjc-arc)
target_link_libraries(hg_g3_metal PUBLIC "${HG_METAL_FRAMEWORK}" "${HG_FOUNDATION_FRAMEWORK}" hg_desktop)

# --- 7. Native SDK components (reuse pinned source manifests, not Meson) -------
function(ntr_library target)
    add_library(${target} STATIC ${ARGN})
    target_link_libraries(${target} PUBLIC nitro_config native_host)
    target_compile_options(${target} PRIVATE -include "${ntr_source}/include/pch/nitro_pch.h")
    add_dependencies(${target} fx_constants)
    set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${PROJECT_BINARY_DIR}/libntr")
endfunction()

add_library(nitro_sdk INTERFACE)
foreach(component os mi pxi ctrdg spi std card cp fx fs math dgt rtc gx snd)
    set(directory "${ntr_source}/libraries/${component}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${directory}/src/meson.build")
    file(READ "${directory}/src/meson.build" manifest)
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
        set(HG_NATIVE_FS_OVERLAY_INPUT
            "${directory}/src/fs_overlay.c")
        set(HG_NATIVE_FS_OVERLAY_OUTPUT
            "${PROJECT_BINARY_DIR}/native-sdk/fs_overlay.c")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${HG_NATIVE_FS_OVERLAY_INPUT}"
            "${HG_SDK_ADAPTER}"
            "${PROJECT_SOURCE_DIR}/hardware_drivers/os/overlay_disk_format.h")
        execute_process(
            COMMAND "${Python3_EXECUTABLE}" -B
                "${HG_SDK_ADAPTER}" --task sdk --kind fs-overlay
                --input "${HG_NATIVE_FS_OVERLAY_INPUT}"
                --output "${HG_NATIVE_FS_OVERLAY_OUTPUT}"
            COMMAND_ERROR_IS_FATAL ANY)
        list(REMOVE_ITEM sources "${HG_NATIVE_FS_OVERLAY_INPUT}")
        list(APPEND sources "${HG_NATIVE_FS_OVERLAY_OUTPUT}")
        set(HG_NATIVE_FS_ROM_INPUT "${directory}/src/fs_rom.c")
        set(HG_NATIVE_FS_ROM_OUTPUT "${PROJECT_BINARY_DIR}/native-sdk/fs_rom.c")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${HG_NATIVE_FS_ROM_INPUT}"
            "${HG_SDK_ADAPTER}")
        execute_process(
            COMMAND "${Python3_EXECUTABLE}" -B
                "${HG_SDK_ADAPTER}" --task sdk --kind fs-rom
                --input "${HG_NATIVE_FS_ROM_INPUT}"
                --output "${HG_NATIVE_FS_ROM_OUTPUT}"
            COMMAND_ERROR_IS_FATAL ANY)
        list(REMOVE_ITEM sources "${HG_NATIVE_FS_ROM_INPUT}")
        list(APPEND sources "${HG_NATIVE_FS_ROM_OUTPUT}")
    endif()
    if(component STREQUAL "gx")
        set(hg_g3x_input "${directory}/src/g3x.c")
        set(hg_g3x_output "${PROJECT_BINARY_DIR}/native-sdk/g3x.c")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${hg_g3x_input}" "${HG_SDK_ADAPTER}")
        execute_process(COMMAND "${Python3_EXECUTABLE}" -B
            "${HG_SDK_ADAPTER}" --task sdk --kind g3x
            --input "${hg_g3x_input}" --output "${hg_g3x_output}"
            COMMAND_ERROR_IS_FATAL ANY)
        list(REMOVE_ITEM sources "${hg_g3x_input}")
        list(APPEND sources "${hg_g3x_output}")
        set(hg_bg_address_input "${directory}/src/gx_bgcnt.c")
        set(hg_bg_address_output "${PROJECT_BINARY_DIR}/native-sdk/gx_bgcnt.c")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${hg_bg_address_input}")
        execute_process(COMMAND "${Python3_EXECUTABLE}" -B
            "${HG_SDK_ADAPTER}" --task sdk --kind bg-char-address
            --input "${hg_bg_address_input}" --output "${hg_bg_address_output}"
            COMMAND_ERROR_IS_FATAL ANY)
        list(REMOVE_ITEM sources "${hg_bg_address_input}")
        list(APPEND sources "${hg_bg_address_output}")
    endif()
    ntr_library(ntr_${component} ${sources})
    if(component STREQUAL "snd")
        target_sources(ntr_snd PRIVATE "${ntr_source}/libraries/snd/src/snd_native_storage.c")
    endif()
    if(component STREQUAL "mi")
        target_sources(ntr_mi PRIVATE hardware_drivers/os/mi.c)
    endif()
    target_include_directories(ntr_${component} PRIVATE "${directory}/include")
    if(component STREQUAL "fs")
        target_include_directories(ntr_fs PRIVATE
            "${PROJECT_SOURCE_DIR}/hardware_drivers/os")
    endif()

    target_link_libraries(nitro_sdk INTERFACE ntr_${component})
endforeach()

# HG_NATIVE_FRAME_ADAPTATION_BEGIN
set(HG_NATIVE_FRAME_INPUT
    "${ntr_source}/libraries/sim/src/native/sim_frame.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${HG_NATIVE_FRAME_INPUT}")
file(SHA256 "${HG_NATIVE_FRAME_INPUT}" HG_NATIVE_FRAME_SHA256)
if(NOT HG_NATIVE_FRAME_SHA256 STREQUAL "4eb24d5c05325671f1fea802b33ea3d9b9ad6777abe45c55347e832e104165ba")
    message(FATAL_ERROR "Native frame scheduler upstream drift")
endif()
file(READ "${HG_NATIVE_FRAME_INPUT}" HG_NATIVE_FRAME_TEXT)
string(PREPEND HG_NATIVE_FRAME_TEXT "#include \"graphics_memory.h\"\n")

string(REPLACE [=[static bool dispatching_vblank;]=] [=[static bool dispatching_vblank;
static bool rendering_frame;]=] HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

string(REPLACE [=[if (dispatching_vblank || OS_GetCpsrIrq() || !next_vblank) return;]=] [=[if (dispatching_vblank || rendering_frame || OS_GetCpsrIrq() || !next_vblank) return;]=] HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

string(REPLACE [=[if (monotonic_nanoseconds() >= next_vblank) dispatch_vblank();]=] [=[if (monotonic_nanoseconds() >= next_vblank) {
        SIM_PreRenderVBlank();
        SIM_Render(nullptr);
        SIM_PostRenderVBlank();
    }]=] HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

string(REPLACE [=[extern "C" void *SIM_Render(void *arg)
{]=] [=[extern "C" void *SIM_Render(void *arg)
{
    if (rendering_frame) return arg;
    rendering_frame = true;]=] HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

string(REPLACE [=[    dispatch_vblank();
    return arg;
}]=] [=[    dispatch_vblank();
    rendering_frame = false;
    return arg;
}]=] HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

string(REPLACE "if(HG_RuntimeActive()) G2Native_RenderFrame();"
    "if(HG_RuntimeActive()) G2Native_RenderFrame();\n    else if(!HG_GraphicsFinishReads())std::abort();"
    HG_NATIVE_FRAME_TEXT "${HG_NATIVE_FRAME_TEXT}")

file(MAKE_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/native")
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/native/hg_sim_frame.cpp"
    "${HG_NATIVE_FRAME_TEXT}")
# HG_NATIVE_FRAME_ADAPTATION_END

# Select a native renderer at build time; pinned upstream stays pristine.
set(HEARTGOLD_AUDIO_RENDERER original CACHE STRING "Audio renderer: original or enhanced")
set_property(CACHE HEARTGOLD_AUDIO_RENDERER PROPERTY STRINGS original enhanced)
set(hg_audio_source "${ntr_source}/libraries/sim/src/sim_audio.cpp")
set(hg_enhanced_audio_source "${PROJECT_BINARY_DIR}/native-sdk/sim_audio_enhanced.cpp")
add_custom_command(OUTPUT "${hg_enhanced_audio_source}"
    COMMAND "${Python3_EXECUTABLE}" -B "${HG_SDK_ADAPTER}" --task sdk --kind audio
        --input "${ntr_source}/libraries/sim/src/sim_audio.cpp" --output "${hg_enhanced_audio_source}"
    DEPENDS "${ntr_source}/libraries/sim/src/sim_audio.cpp"
        ${HG_SDK_ADAPTER_INPUTS} VERBATIM)
if(HEARTGOLD_AUDIO_RENDERER STREQUAL "enhanced")
    set(hg_audio_source "${hg_enhanced_audio_source}")
    set_source_files_properties("${hg_audio_source}" PROPERTIES COMPILE_OPTIONS "-O2")
elseif(NOT HEARTGOLD_AUDIO_RENDERER STREQUAL "original")
    message(FATAL_ERROR "HEARTGOLD_AUDIO_RENDERER must be original or enhanced")
endif()
message(STATUS "Audio renderer: ${HEARTGOLD_AUDIO_RENDERER}")


# HG_NATIVE_BG_EXT_PALETTE

set(hg_bg_palette_adapter
    "${PROJECT_SOURCE_DIR}/cmake/native_sources.py")

set(hg_bg_palette_input
    "${ntr_source}/libraries/sim/src/sim_g2.cpp")

set(hg_bg_palette_decoder
    "${PROJECT_BINARY_DIR}/native/hg_sim_g2.cpp")

set(hg_bg_transport_input
    "${ntr_source}/libraries/gx/src/gx_load2d.c")

set(hg_bg_transport_output
    "${PROJECT_BINARY_DIR}/native/hg_gx_load2d.c")

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_bg_palette_adapter}"
    "${hg_bg_palette_input}"
    "${hg_bg_transport_input}")

execute_process(COMMAND "${Python3_EXECUTABLE}" -B
    "${hg_bg_palette_adapter}" --task sdk palette decoder
    "${hg_bg_palette_input}" "${hg_bg_palette_decoder}"
    "924a892399dab3bb10b7546ae2a23c98e45bc336e0d5efb827da23a71976466f"
    COMMAND_ERROR_IS_FATAL ANY)

execute_process(COMMAND "${Python3_EXECUTABLE}" -B
    "${hg_bg_palette_adapter}" --task sdk palette transport
    "${hg_bg_transport_input}" "${hg_bg_transport_output}"
    "993553ef83d761a3f18eae7ebb1c438dad5f3e41bcac95b053349413669e86f4"
    COMMAND_ERROR_IS_FATAL ANY)

get_target_property(hg_gx_sources ntr_gx SOURCES)

list(FIND hg_gx_sources "${hg_bg_transport_input}" hg_gx_index)

if(hg_gx_index EQUAL -1)
    message(FATAL_ERROR "Extended palette transport source ownership changed")
endif()

list(REMOVE_AT hg_gx_sources ${hg_gx_index})
list(INSERT hg_gx_sources ${hg_gx_index} "${hg_bg_transport_output}")
set_property(TARGET ntr_gx PROPERTY SOURCES "${hg_gx_sources}")

set(hg_g2_input "${ntr_source}/libraries/sim/src/native/g2_frame.cpp")
set(hg_g2_output "${PROJECT_BINARY_DIR}/native/hg_g2_frame.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_g2_input}" "${HG_SDK_ADAPTER}")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B
    "${HG_SDK_ADAPTER}" --task sdk --kind g2-frame
    --input "${hg_g2_input}" --output "${hg_g2_output}"
    --reference-output "${PROJECT_BINARY_DIR}/native/hg_g2_reference.cpp"
    COMMAND_ERROR_IS_FATAL ANY)
# Retain the pinned fixed-point GX engine, with guarded native geometry fixes.
foreach(kind IN ITEMS math state)
    if(kind STREQUAL "math")
        set(extension c)
    else()
        set(extension cpp)
    endif()
    set(hg_g3_input "${ntr_source}/libraries/sim/src/native/g3_${kind}.${extension}")
    set(hg_g3_${kind}_output "${PROJECT_BINARY_DIR}/native/g3_${kind}.${extension}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${hg_g3_input}" "${HG_SDK_ADAPTER}")
    execute_process(COMMAND "${Python3_EXECUTABLE}" -B
        "${HG_SDK_ADAPTER}" --task sdk
        --input "${hg_g3_input}" --output "${hg_g3_${kind}_output}" --kind "g3-${kind}"
        COMMAND_ERROR_IS_FATAL ANY)
endforeach()
ntr_library(ntr_sim_state
    "${ntr_source}/libraries/sim/src/sim_vars.c"
    "${ntr_source}/libraries/sim/src/sim_assert.c"
    "${ntr_source}/libraries/sim/src/queue.c"
    "${hg_g3_math_output}"
    "${hg_g3_state_output}"
    "${ntr_source}/libraries/sim/src/native/g3_commands.cpp"
    "${CMAKE_CURRENT_BINARY_DIR}/native/hg_sim_frame.cpp"
    "${hg_g2_output}"
    "${hg_bg_palette_decoder}"
    "${hg_audio_source}"
    "${ntr_source}/libraries/sim/src/blip-buf/blip_buf.c"
    "${gen4_shared}/audio/native_audio.cpp"
    "${ntr_source}/libraries/sim7/src/snd/snd_channel.c"
    # Preserve the command processor ABI and original strip assembly.
    "${ntr_source}/libraries/sim/src/sim_g3_CommandProcessor.cpp"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/firmware/pxi.c"
    "${gen4_shared}/firmware/nvram.c")
target_sources(ntr_sim_state PRIVATE hardware_drivers/wireless/native_wireless.c)
# Original ARM7 sound sequencer, reused by the native PXI service.
# Preserve SSEQ execution rather than substituting sound-command stubs.
target_sources(ntr_sim_state PRIVATE
    "${ntr_source}/libraries/sim7/src/snd/snd_seq.c")

target_sources(ntr_sim_state PRIVATE
    "${ntr_source}/libraries/sim7/src/snd/snd_exchannel.c")
target_sources(ntr_sim_state PRIVATE
    "${gen4_shared}/audio/sim_sound_state.cpp")
# The host compositor must meet the DS frame period; keep ordinary IEEE math.
set_source_files_properties("${hg_g2_output}"
    "${hg_bg_palette_decoder}"
    PROPERTIES COMPILE_OPTIONS "-O2")
target_compile_features(ntr_sim_state PRIVATE cxx_std_17)
target_include_directories(ntr_sim_state PRIVATE "${ntr_source}/libraries/sim7/include")
target_include_directories(ntr_sim_state PRIVATE "${ntr_source}/libraries/sim/include")
target_include_directories(ntr_sim_state PRIVATE "${ntr_source}/libraries/sim/src/native")
target_include_directories(ntr_sim_state PRIVATE "${PROJECT_SOURCE_DIR}/hardware_drivers/metal")
target_link_libraries(ntr_sim_state PUBLIC hg_g3_metal hg_desktop)
target_link_libraries(nitro_sdk INTERFACE ntr_sim_state)
target_link_options(nitro_sdk INTERFACE -Wl,-dead_strip)

# --- 8. SDK correctness tests ------------------------------------------------
enable_testing()
add_executable(test_native_g2 tests/test_native_g2.cpp)
target_link_libraries(test_native_g2 PRIVATE nitro_sdk)
target_compile_options(test_native_g2 PRIVATE -UNDEBUG)
add_test(NAME native_g2 COMMAND test_native_g2)
add_executable(test_native_mixer tests/test_native_mixer.cpp)
target_link_libraries(test_native_mixer PRIVATE nitro_sdk)
target_compile_options(test_native_mixer PRIVATE -UNDEBUG)
add_test(NAME native_mixer COMMAND test_native_mixer)
add_executable(test_audio_event_timing tests/test_audio_event_timing.cpp)
set_source_files_properties(tests/test_audio_event_timing.cpp PROPERTIES
    OBJECT_DEPENDS "${hg_enhanced_audio_source}")
target_include_directories(test_audio_event_timing PRIVATE "${PROJECT_BINARY_DIR}/native-sdk"
    "${ntr_source}/libraries/sim/include" "${ntr_source}/libraries/sim7/include")
target_link_libraries(test_audio_event_timing PRIVATE nitro_sdk)
target_compile_options(test_audio_event_timing PRIVATE -O2 -UNDEBUG)
add_test(NAME audio_event_timing COMMAND test_audio_event_timing)

add_executable(test_native_desktop tests/test_native_desktop.mm)
target_compile_options(test_native_desktop PRIVATE -fobjc-arc -UNDEBUG)
target_link_libraries(test_native_desktop PRIVATE nitro_sdk)
add_test(NAME native_desktop COMMAND test_native_desktop)
set_tests_properties(native_desktop PROPERTIES TIMEOUT 20)
add_executable(test_native_nvram_compact "${gen4_tests}/test_native_nvram_compact.c" "${gen4_shared}/firmware/nvram.c")
target_compile_definitions(test_native_nvram_compact PRIVATE HG_NVRAM_UNIT_TEST)
target_include_directories(test_native_nvram_compact PRIVATE "${gen4_tests}" "${gen4_shared}/firmware")
target_compile_options(test_native_nvram_compact PRIVATE -UNDEBUG)
add_test(NAME native_nvram_compact COMMAND test_native_nvram_compact)

add_executable(test_native_cartridge_storage tests/test_native_cartridge_storage.c)
add_executable(test_native_backup "${gen4_tests}/test_native_backup.c")
target_link_libraries(test_native_backup PRIVATE nitro_sdk)
target_compile_options(test_native_backup PRIVATE -UNDEBUG)
add_test(NAME native_backup COMMAND test_native_backup "${PROJECT_BINARY_DIR}")
set_tests_properties(native_backup PROPERTIES TIMEOUT 20)
target_link_libraries(test_native_cartridge_storage PRIVATE native_host)
add_test(NAME native_cartridge_storage
    COMMAND test_native_cartridge_storage "${PROJECT_BINARY_DIR}")
add_executable(test_native_rom_fs tests/test_native_rom_fs.c)
target_link_libraries(test_native_rom_fs PRIVATE nitro_sdk)
target_compile_options(test_native_rom_fs PRIVATE -UNDEBUG)
add_test(NAME native_rom_fs COMMAND test_native_rom_fs "${PROJECT_BINARY_DIR}")
set_tests_properties(native_rom_fs PROPERTIES TIMEOUT 20)
add_executable(test_metal_raster "${gen4_tests}/test_metal_raster.c")
target_link_libraries(test_metal_raster PRIVATE hg_metal_raster)
set_target_properties(test_metal_raster PROPERTIES LINKER_LANGUAGE OBJCXX)
target_compile_options(test_metal_raster PRIVATE -UNDEBUG)
add_test(NAME real_metal_raster COMMAND test_metal_raster)
add_executable(test_sdk_interfaces tests/test_sdk_interfaces.c)
target_link_libraries(test_sdk_interfaces PRIVATE nitro_sdk)
target_compile_options(test_sdk_interfaces PRIVATE -UNDEBUG)
add_test(NAME sdk_interfaces COMMAND test_sdk_interfaces)
add_executable(test_qsort "${gen4_tests}/test_qsort.c")
target_link_libraries(test_qsort PRIVATE ntr_math)
target_compile_options(test_qsort PRIVATE -UNDEBUG)
add_test(NAME native_qsort COMMAND test_qsort)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
include("${PROJECT_SOURCE_DIR}/cmake/heartgold.cmake")
hg_platform()
option(HEARTGOLD_TRACE_BUILD "Record individual Make rule wall intervals" OFF)
hg_python_test(build_trace_observation test_build_trace.py --build "${PROJECT_BINARY_DIR}/trace-tests")
if(HEARTGOLD_TRACE_BUILD)
    foreach(kind COMPILE LINK CUSTOM)
        string(TOLOWER "${kind}" trace_kind)
        set_property(GLOBAL PROPERTY RULE_LAUNCH_${kind}
            "\"${Python3_EXECUTABLE}\" -B \"${PROJECT_SOURCE_DIR}/cmake/trace_build.py\" ${trace_kind}")
    endforeach()
endif()
hg_python_test(native_qsort_adaptations test_native_qsort.py)
add_executable(test_os tests/test_os.c)
target_link_libraries(test_os PRIVATE nitro_sdk)
add_test(NAME os_init COMMAND test_os)
set_tests_properties(os_init PROPERTIES TIMEOUT 10)
add_executable(test_host "${gen4_tests}/test_host.c")
target_link_libraries(test_host PRIVATE native_host)
add_test(NAME native_host COMMAND test_host)
set_tests_properties(native_host PROPERTIES TIMEOUT 10)
add_executable(test_heap tests/test_heap.c
    "${game_source}/lib/NitroSystem/src/fnd_expheap.c"
    "${game_source}/lib/NitroSystem/src/fnd_heapcommon.c"
    "${game_source}/lib/NitroSystem/src/fnd_list.c")
target_link_libraries(test_heap PRIVATE nitro_sdk)
target_compile_options(test_heap PRIVATE "-idirafter${game_source}/lib/include"
    -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_heap PRIVATE -fsanitize=address,undefined)
add_dependencies(test_heap fx_constants)
add_test(NAME nitrosystem_heap COMMAND test_heap)
# The game build selects the guarded native heap adaptation for this test.
set_tests_properties(nitrosystem_heap PROPERTIES TIMEOUT 30)
add_executable(uncompress_reference "${game_source}/tools/asmdiff/ntruncompbw.c")
add_executable(test_uncompress tests/test_uncompress.c hardware_drivers/os/mi.c)
target_link_libraries(test_uncompress PRIVATE nitro_sdk)
target_compile_options(test_uncompress PRIVATE -O2 -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_uncompress PRIVATE -fsanitize=address,undefined)
add_dependencies(test_uncompress fx_constants)
add_test(NAME backward_decompression COMMAND test_uncompress $<TARGET_FILE:uncompress_reference>)
set_tests_properties(backward_decompression PROPERTIES TIMEOUT 20 ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0")


# A game build always includes the complete source-owned image graph.
option(HEARTGOLD_NATIVE_OVERLAYS "Build the original native overlay integration" ON)

# --- 9. Original HeartGold (default), with its native build adaptations --------
function(heartgold_test_fixture fixture)
    set_property(GLOBAL APPEND PROPERTY HG_TEST_FIXTURE_NAMES "${fixture}")
    set_property(GLOBAL APPEND PROPERTY HG_TEST_FIXTURE_TARGETS ${ARGN})
endfunction()

option(HEARTGOLD_BUILD_GAME "Build original HeartGold and its assets" ON)
if(HEARTGOLD_BUILD_GAME)
    if(NOT CMAKE_GENERATOR STREQUAL "Ninja")
        message(FATAL_ERROR "The production game requires Ninja. Use a fresh Ninja build directory.")
    endif()
    if(NOT HEARTGOLD_NATIVE_OVERLAYS)
        message(FATAL_ERROR "heartgold requires the complete native image graph; HEARTGOLD_NATIVE_OVERLAYS must be ON")
    endif()
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    set(HG_GAME_SOURCES ON)
    include("${PROJECT_SOURCE_DIR}/cmake/heartgold.cmake")
    set(HEARTGOLD_GUEST32_LLVM_DIR "" CACHE PATH "LLVM 23 configuration required by the production game build")
    # Homebrew removes old versioned Cellar paths during patch upgrades.
    # Rediscover LLVM when an otherwise reusable cache points at that removal.
    if(NOT HEARTGOLD_GUEST32_LLVM_DIR OR
       NOT EXISTS "${HEARTGOLD_GUEST32_LLVM_DIR}/LLVMConfig.cmake")
        find_program(hg_llvm_config NAMES llvm-config)
        if(NOT hg_llvm_config)
            find_program(hg_brew NAMES brew)
            if(hg_brew)
                execute_process(COMMAND "${hg_brew}" --prefix llvm
                    OUTPUT_VARIABLE hg_llvm_prefix OUTPUT_STRIP_TRAILING_WHITESPACE
                    RESULT_VARIABLE hg_llvm_missing ERROR_QUIET)
                if(NOT hg_llvm_missing)
                    find_program(hg_llvm_config NAMES llvm-config HINTS "${hg_llvm_prefix}/bin")
                endif()
            endif()
        endif()
        if(NOT hg_llvm_config)
            message(FATAL_ERROR "The production game requires LLVM 23. Run ./build.sh to install its build dependencies.")
        endif()
        execute_process(COMMAND "${hg_llvm_config}" --cmakedir
            OUTPUT_VARIABLE hg_llvm_cmake OUTPUT_STRIP_TRAILING_WHITESPACE
            COMMAND_ERROR_IS_FATAL ANY)
        set(HEARTGOLD_GUEST32_LLVM_DIR "${hg_llvm_cmake}" CACHE PATH
            "LLVM 23 configuration required by the production game build" FORCE)
    endif()
    include("${CMAKE_CURRENT_LIST_DIR}/cmake/guest32.cmake")
    include("${CMAKE_CURRENT_LIST_DIR}/cmake/native_overlays.cmake")
endif()

# Geometry arithmetic is independently sanitizer-tested without the renderer.
add_executable(test_g3_native_math tests/test_g3_native_math.c
    "${hg_g3_math_output}")
target_include_directories(test_g3_native_math PRIVATE "${ntr_source}/include")
target_compile_options(test_g3_native_math PRIVATE -UNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_g3_native_math PRIVATE -fsanitize=address,undefined)
add_test(NAME native_g3_math COMMAND test_g3_native_math)
add_executable(test_g3_native "${gen4_tests}/test_g3_native.cpp")
target_link_libraries(test_g3_native PRIVATE nitro_sdk)
target_compile_options(test_g3_native PRIVATE -UNDEBUG)
add_test(NAME native_g3_commands_metal COMMAND test_g3_native)
set_tests_properties(native_g3_commands_metal PROPERTIES TIMEOUT 30)
add_executable(test_g3_raster_rules "${gen4_tests}/test_g3_raster_rules.cpp")
target_link_libraries(test_g3_raster_rules PRIVATE nitro_sdk)
target_compile_options(test_g3_raster_rules PRIVATE -UNDEBUG)
add_test(NAME native_g3_raster_rules COMMAND test_g3_raster_rules)
set_tests_properties(native_g3_raster_rules PROPERTIES TIMEOUT 30)
add_executable(test_g3_resolve tests/test_g3_resolve.mm)
target_link_libraries(test_g3_resolve PRIVATE nitro_sdk)
target_include_directories(test_g3_resolve PRIVATE "${PROJECT_BINARY_DIR}/native")
target_compile_features(test_g3_resolve PRIVATE cxx_std_17)
target_compile_options(test_g3_resolve PRIVATE -fobjc-arc -UNDEBUG)
add_test(NAME native_g3_tiled_resolve COMMAND test_g3_resolve)
set_tests_properties(native_g3_tiled_resolve PROPERTIES TIMEOUT 30)
add_executable(test_g3_point_sampling tests/test_g3_point_sampling.cpp)
target_link_libraries(test_g3_point_sampling PRIVATE nitro_sdk)
target_compile_features(test_g3_point_sampling PRIVATE cxx_std_17)
target_compile_options(test_g3_point_sampling PRIVATE -UNDEBUG)
add_test(NAME native_g3_point_sampling COMMAND test_g3_point_sampling)
set_tests_properties(native_g3_point_sampling PROPERTIES TIMEOUT 30)
add_executable(test_g2_metal_equivalence "${gen4_tests}/test_g2_metal_equivalence.cpp"
    "${PROJECT_BINARY_DIR}/native/hg_g2_reference.cpp")
target_link_libraries(test_g2_metal_equivalence PRIVATE nitro_sdk)
target_compile_features(test_g2_metal_equivalence PRIVATE cxx_std_17)
target_include_directories(test_g2_metal_equivalence PRIVATE
    "${ntr_source}/libraries/sim/src/native"
    "${ntr_source}/libraries/sim/include")
target_compile_options(test_g2_metal_equivalence PRIVATE -O2 -UNDEBUG)
add_test(NAME native_g2_metal_equivalence COMMAND test_g2_metal_equivalence)
set_tests_properties(native_g2_metal_equivalence PROPERTIES TIMEOUT 30)
add_executable(test_graphics_memory tests/test_graphics_memory.cpp)
add_executable(graphics_replay tools/graphics_replay.cpp)
target_link_libraries(graphics_replay PRIVATE nitro_sdk)
target_compile_features(graphics_replay PRIVATE cxx_std_17)
target_link_libraries(test_graphics_memory PRIVATE nitro_sdk)
target_compile_features(test_graphics_memory PRIVATE cxx_std_17)
target_compile_options(test_graphics_memory PRIVATE -UNDEBUG)
add_test(NAME native_graphics_memory COMMAND test_graphics_memory)
set_tests_properties(native_graphics_memory PROPERTIES TIMEOUT 30)
add_test(NAME native_graphics_cold_empty COMMAND test_graphics_memory empty)
add_test(NAME native_graphics_cold_geometry COMMAND test_graphics_memory geometry)
set_tests_properties(native_graphics_cold_empty native_graphics_cold_geometry PROPERTIES TIMEOUT 30)
add_executable(test_metal_presentation tests/test_metal_presentation.mm)
target_link_libraries(test_metal_presentation PRIVATE nitro_sdk)
target_compile_features(test_metal_presentation PRIVATE cxx_std_17)
target_compile_options(test_metal_presentation PRIVATE -fobjc-arc -UNDEBUG)
add_test(NAME native_metal_presentation COMMAND test_metal_presentation)
set_tests_properties(native_metal_presentation PROPERTIES TIMEOUT 30)
add_executable(test_raytraced_lighting tests/test_raytraced_lighting.mm)
target_link_libraries(test_raytraced_lighting PRIVATE nitro_sdk)
target_compile_features(test_raytraced_lighting PRIVATE cxx_std_17)
target_compile_options(test_raytraced_lighting PRIVATE -fobjc-arc -UNDEBUG)
add_test(NAME native_raytraced_lighting COMMAND test_raytraced_lighting)
set_tests_properties(native_raytraced_lighting PROPERTIES TIMEOUT 60
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
    ENVIRONMENT "HEARTGOLD_LIGHTING=raytraced;HEARTGOLD_RENDER_SCALE=2;HEARTGOLD_LIGHTING_SAMPLES=8;HEARTGOLD_SHADOW_SAMPLES=32;HEARTGOLD_SHADOW_ANGLE=3")
add_test(NAME native_raytraced_hard_shadows COMMAND test_raytraced_lighting)
set_tests_properties(native_raytraced_hard_shadows PROPERTIES TIMEOUT 60
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
    ENVIRONMENT "HEARTGOLD_LIGHTING=raytraced;HEARTGOLD_RENDER_SCALE=2;HEARTGOLD_LIGHTING_SAMPLES=8;HEARTGOLD_SHADOW_ANGLE=0")
add_test(NAME native_metal_native_scale COMMAND test_metal_presentation native)
set_tests_properties(native_metal_native_scale PROPERTIES TIMEOUT 30 ENVIRONMENT "HEARTGOLD_RENDER_SCALE=1")
foreach(scale IN ITEMS 2 3 8 16)
    add_test(NAME native_metal_scale_${scale} COMMAND test_metal_presentation)
    set_tests_properties(native_metal_scale_${scale} PROPERTIES TIMEOUT 60 ENVIRONMENT "HEARTGOLD_RENDER_SCALE=${scale}")
endforeach()
# Optional dependency is installed explicitly, never fetched by the native build.
if(EXISTS "${PROJECT_BINARY_DIR}/tinygrad-env/lib/python3.12/site-packages/tinygrad/__init__.py")
    add_test(NAME native_tinygrad_resolve_oracle COMMAND test_g3_resolve)
    set_tests_properties(native_tinygrad_resolve_oracle PROPERTIES TIMEOUT 90
        ENVIRONMENT "HEARTGOLD_GRAPHICS_BACKEND=tinygrad")
    foreach(scale IN ITEMS 8 16)
        add_test(NAME native_tinygrad_scale_${scale} COMMAND test_metal_presentation)
        set_tests_properties(native_tinygrad_scale_${scale} PROPERTIES TIMEOUT 90
            ENVIRONMENT "HEARTGOLD_GRAPHICS_BACKEND=tinygrad;HEARTGOLD_RENDER_SCALE=${scale}")
    endforeach()
endif()




# Native fixtures launch Clang directly; inherit the build's SDK without
# replacing test-specific environments. Guest32 subdirectory tests stay separate.
if(APPLE)
    set(hg_test_sdk "${CMAKE_OSX_SYSROOT}")
    if(NOT hg_test_sdk)
        set(hg_test_sdk "${CMAKE_C_COMPILER_APPLE_SYSROOT}")
    endif()
    if(NOT IS_DIRECTORY "${hg_test_sdk}")
        if(NOT hg_test_sdk)
            set(hg_test_sdk macosx)
        endif()
        execute_process(COMMAND xcrun --sdk "${hg_test_sdk}" --show-sdk-path
            OUTPUT_VARIABLE hg_test_sdk OUTPUT_STRIP_TRAILING_WHITESPACE
            COMMAND_ERROR_IS_FATAL ANY)
    endif()
    if(NOT IS_DIRECTORY "${hg_test_sdk}")
        message(FATAL_ERROR "Native tests require the configured macOS SDK: ${hg_test_sdk}")
    endif()
    file(REAL_PATH "${hg_test_sdk}" hg_test_sdk)
    set(hg_state_tests native_adaptations shared_provider_native dwc_common_native
        native_abi dwc_backup_native dwc_ac_contract dwc_native_extents spin_trade_native_data
        coordinated_sources vs_recorder_data native_image_graph multiboot_native
        semantic_pointer_slots guest32_varargs_execution guest32_provider_catalog guest32_call_results
        native_follow_data main_menu_storage system_card_native dwc_socket_storage
        native_link_evidence native_provider_registry native_dynamic_closure lobby_tree_native
        native_sprite_registration native_data_ir guest32_general_rules
        guest32_shared_execution guest32_dwc_rule_integration guest32_provider_experiments)
    file(GLOB hg_state_scripts CONFIGURE_DEPENDS
        "${PROJECT_SOURCE_DIR}/tests/*.py" "${PROJECT_SOURCE_DIR}/cmake/*.py"
        "${PROJECT_SOURCE_DIR}/tests/*.c" "${PROJECT_SOURCE_DIR}/tests/*.cpp"
        "${PROJECT_SOURCE_DIR}/tests/*.h" "${PROJECT_SOURCE_DIR}/tests/*.mm"
        "${PROJECT_SOURCE_DIR}/cmake/data/*.json" "${PROJECT_SOURCE_DIR}/cmake/data/*.json.gz"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/*.py")
    file(GLOB_RECURSE hg_state_cases CONFIGURE_DEPENDS LIST_DIRECTORIES FALSE
        "${PROJECT_SOURCE_DIR}/tests/fixtures/*")
    get_property(hg_state_prerequisites GLOBAL PROPERTY HG_TEST_FIXTURE_TARGETS)
    add_custom_command(OUTPUT "${PROJECT_BINARY_DIR}/test-state/ready.json"
        COMMAND "${CMAKE_COMMAND}" -E env "SDKROOT=${hg_test_sdk}"
            "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/tests/prepare_test_state.py"
            --build "${PROJECT_BINARY_DIR}"
        DEPENDS heartgold ${hg_state_prerequisites} ${hg_state_scripts} ${hg_state_cases}
            "${PROJECT_BINARY_DIR}/compile_commands.json"
        DEPFILE "${PROJECT_BINARY_DIR}/test-state/state.d"
        COMMENT "Preparing shared native test state" VERBATIM)
    add_custom_target(heartgold_test_state DEPENDS "${PROJECT_BINARY_DIR}/test-state/ready.json")
    heartgold_test_fixture(shared_native_state heartgold_test_state)
    set_property(TEST ${hg_state_tests} APPEND PROPERTY FIXTURES_REQUIRED shared_native_state)
    set_property(TEST ${hg_state_tests} APPEND PROPERTY ENVIRONMENT "HEARTGOLD_TEST_STATE=consume")
    # Only fixture setup invokes the production build. The dependent checks
    # read its outputs and write to separate test directories; they may overlap.
    get_property(hg_fixture_names GLOBAL PROPERTY HG_TEST_FIXTURE_NAMES)
    get_property(hg_fixture_targets GLOBAL PROPERTY HG_TEST_FIXTURE_TARGETS)
    list(REMOVE_DUPLICATES hg_fixture_names)
    list(REMOVE_DUPLICATES hg_fixture_targets)
    if(hg_fixture_targets)
        # Build test fixtures in the main Ninja graph, concurrently with the
        # application. CTest's fixture setup becomes an up-to-date check,
        # rather than a second, serialized compilation phase.
        add_custom_target(heartgold_test_fixtures ALL DEPENDS ${hg_fixture_targets})
        # Keep first-load assessment parallel with shared fixture preparation.
        add_dependencies(heartgold_test_fixtures heartgold_startup_ready)
        add_test(NAME native_test_fixtures_build COMMAND "${CMAKE_COMMAND}" --build
            "${PROJECT_BINARY_DIR}" --target heartgold_test_fixtures -j8)
        set_tests_properties(native_test_fixtures_build PROPERTIES
            FIXTURES_SETUP "${hg_fixture_names}" RESOURCE_LOCK production_binary_tree)
    endif()
    get_property(hg_native_tests DIRECTORY PROPERTY TESTS)
    set_property(TEST ${hg_native_tests} APPEND PROPERTY ENVIRONMENT "SDKROOT=${hg_test_sdk}")
    set_property(TEST ${hg_native_tests} APPEND PROPERTY ENVIRONMENT
        "HEARTGOLD_INPUT_SNAPSHOT=${PROJECT_BINARY_DIR}/test-state/inputs.json")
endif()


# Original Nintendo DS overlay records are 32 bytes, independently of
# the native ARM64 SDK structure layout.
add_executable(test_overlay_disk_format
    "${gen4_tests}/test_overlay_disk_format.c")
target_compile_features(test_overlay_disk_format PRIVATE c_std_11)
add_test(NAME overlay_disk_format
    COMMAND test_overlay_disk_format)


hg_python_test(source_cartridge_overlays test_source_cartridge_overlays.py)

hg_python_test(native_pc_storage_resources test_pc_box_native.py)
set_tests_properties(native_pc_storage_resources PROPERTIES TIMEOUT 60
    ENVIRONMENT "HEARTGOLD_TEST_BINARY_DIR=${PROJECT_BINARY_DIR};SDKROOT=${CMAKE_OSX_SYSROOT}")

add_test(NAME native_transition_timing
    COMMAND "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tests/test_transition_timing.py")
set_tests_properties(native_transition_timing PROPERTIES TIMEOUT 60
    ENVIRONMENT "SDKROOT=${CMAKE_OSX_SYSROOT}")
