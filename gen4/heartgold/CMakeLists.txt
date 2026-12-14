cmake_minimum_required(VERSION 3.30)
project(gen4_heartgold LANGUAGES C CXX)
if(WIN32)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../build/cmake/CMakeLists.txt")
    target_include_directories(nitro_config INTERFACE "${PROJECT_SOURCE_DIR}")
    return()
endif()
set(hg_source_catalogue "${PROJECT_SOURCE_DIR}/compiler/data/catalogue.json.gz")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_source_catalogue}")
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
execute_process(COMMAND "${Python3_EXECUTABLE}" -B
    "${PROJECT_SOURCE_DIR}/compiler/native_image_graph.py" --task catalogue
    OUTPUT_VARIABLE hg_source_catalogue_json COMMAND_ERROR_IS_FATAL ANY)
include_directories("${PROJECT_BINARY_DIR}/native-sdk")
if(CMAKE_C_COMPILER_ID STREQUAL "Clang")
    add_compile_options($<$<COMPILE_LANGUAGE:C>:-Wno-error=incompatible-pointer-types>)
endif()
include("${PROJECT_SOURCE_DIR}/../common/compiler/native_sources.cmake")
set(hg_tests "${gen4_tests}/heartgold")
include("${gen4_tests}/checks.cmake")

# --- 4. Source roots ---------------------------------------------------------
file(REAL_PATH "${gen4_upstream}/pokeheartgold" game_source)
file(REAL_PATH "${gen4_upstream}/libntr" ntr_source)
# Select a native renderer at build time; pinned upstream stays pristine.
set(HEARTGOLD_AUDIO_RENDERER original CACHE STRING "Audio renderer: original or enhanced")
set_property(CACHE HEARTGOLD_AUDIO_RENDERER PROPERTY STRINGS original enhanced)
set(hg_audio_source "${ntr_source}/libraries/sim/src/sim_audio.cpp")
set(hg_enhanced_audio_source "${PROJECT_BINARY_DIR}/native-sdk/sim_audio_enhanced.cpp")
set(hg_sdk_rules "${PROJECT_SOURCE_DIR}/compiler/data/sdk.json")
gen4_generate_source("${hg_sdk_rules}" audio "${hg_audio_source}" "${hg_enhanced_audio_source}")
if(HEARTGOLD_AUDIO_RENDERER STREQUAL "enhanced")
    set(hg_audio_source "${hg_enhanced_audio_source}")
    set_source_files_properties("${hg_audio_source}" PROPERTIES COMPILE_OPTIONS "-O2")
elseif(NOT HEARTGOLD_AUDIO_RENDERER STREQUAL "original")
    message(FATAL_ERROR "HEARTGOLD_AUDIO_RENDERER must be original or enhanced")
endif()
message(STATUS "Audio renderer: ${HEARTGOLD_AUDIO_RENDERER}")
gen4_macos_sdk(heartgold "${hg_audio_source}" OVERLAY_RULES "${hg_sdk_rules}")
target_compile_definitions(gen_fx_consts PRIVATE HG_GAME_REVISION="${HEARTGOLD_COMMIT}")
target_include_directories(nitro_config INTERFACE "${PROJECT_SOURCE_DIR}")
target_include_directories(hg_desktop PRIVATE os)
target_sources(ntr_sim_state PRIVATE wireless/native_wireless.c)
gen4_network(native_host heartgold)
find_library(HG_METAL_FRAMEWORK Metal REQUIRED)
target_sources(native_host PRIVATE wireless/mb_native.c wireless/local_plaza_join.mm)
set_source_files_properties(wireless/local_plaza_join.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
find_library(HG_APPKIT_FRAMEWORK AppKit REQUIRED)
find_library(HG_CORETEXT_FRAMEWORK CoreText REQUIRED)
set(hg_unicode_map "${PROJECT_BINARY_DIR}/native-sdk/hg_unicode_map.inc")
add_custom_command(OUTPUT "${hg_unicode_map}"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/assets/unicode_map.py"
        --charmap "${gen4_upstream}/pokeheartgold/charmap.txt" --output "${hg_unicode_map}"
    DEPENDS assets/unicode_map.py ${game_source}/charmap.txt VERBATIM)
add_custom_target(hg_unicode_map DEPENDS "${hg_unicode_map}")
add_dependencies(native_host hg_unicode_map)
target_sources(native_host PRIVATE os/unicode_text.mm)
set_source_files_properties(os/unicode_text.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
target_compile_features(native_host PRIVATE cxx_std_17)
target_link_libraries(native_host PUBLIC "${HG_APPKIT_FRAMEWORK}" "${HG_CORETEXT_FRAMEWORK}")
add_executable(test_unicode_text "${hg_tests}/test_unicode_text.mm")
set(hg_distribution_fixtures "${PROJECT_SOURCE_DIR}/../../profile/test-fixtures/heartgold/distributions")
set(hg_unicode_fixture "${PROJECT_BINARY_DIR}/native-sdk/unicode_game_fixture.c")
add_custom_command(OUTPUT "${hg_unicode_fixture}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_tests}/unicode_game_fixture.py" "${hg_unicode_fixture}"
    DEPENDS "${hg_tests}/unicode_game_fixture.py" "${hg_tests}/test_radio_distribution.py" "${PROJECT_SOURCE_DIR}/wireless/radio/encode_distribution.py" assets/unicode_map.py
        compiler/native_sources.py compiler/native_image_graph.py compiler/data/catalogue.json.gz
        ${game_source}/src/font_data.c ${game_source}/src/application/main_menu/wonder_card_album.c
        ${game_source}/src/naming_screen.c
        ${game_source}/src/text.c ${game_source}/src/string_control_code.c ${game_source}/charmap.txt VERBATIM)
target_sources(test_unicode_text PRIVATE "${hg_unicode_fixture}")
target_compile_options(test_unicode_text PRIVATE -fobjc-arc -UNDEBUG)
target_compile_features(test_unicode_text PRIVATE cxx_std_17)
target_include_directories(test_unicode_text PRIVATE os)
target_link_libraries(test_unicode_text PRIVATE native_host)
set_property(TARGET test_unicode_text PROPERTY EXCLUDE_FROM_ALL TRUE)
add_dependencies(gen4_checks test_unicode_text)
gen4_archive_check(native_unicode_text unicode "$<TARGET_FILE:test_unicode_text>"
    "${PROJECT_BINARY_DIR}/tests/unicode-glyphs.png" "${hg_distribution_fixtures}")
set_tests_properties(native_unicode_text PROPERTIES TIMEOUT 30)
target_sources(hg_desktop PRIVATE os/trainer_input.mm)
add_executable(test_trainer_input "${hg_tests}/test_trainer_input.mm")
target_compile_options(test_trainer_input PRIVATE -fobjc-arc -UNDEBUG)
target_link_libraries(test_trainer_input PRIVATE hg_desktop)
gen4_check(game native_trainer_input COMMAND test_trainer_input)
set_tests_properties(native_trainer_input PROPERTIES TIMEOUT 20)

# --- 8. SDK correctness tests ------------------------------------------------
gen4_shared_checks(heartgold)
add_executable(test_audio_event_timing "${hg_tests}/test_audio_event_timing.cpp")
set_source_files_properties("${hg_tests}/test_audio_event_timing.cpp" PROPERTIES
    OBJECT_DEPENDS "${hg_enhanced_audio_source}")
target_include_directories(test_audio_event_timing PRIVATE "${PROJECT_BINARY_DIR}/native-sdk"
    "${ntr_source}/libraries/sim/include" "${ntr_source}/libraries/sim7/include")
target_link_libraries(test_audio_event_timing PRIVATE nitro_sdk)
target_compile_options(test_audio_event_timing PRIVATE -O2 -UNDEBUG)
gen4_check(audio audio_event_timing COMMAND test_audio_event_timing)

add_executable(test_native_desktop "${hg_tests}/test_native_desktop.mm")
target_compile_options(test_native_desktop PRIVATE -fobjc-arc -UNDEBUG)
target_link_libraries(test_native_desktop PRIVATE nitro_sdk)
gen4_check(startup native_desktop COMMAND test_native_desktop)
set_tests_properties(native_desktop PROPERTIES TIMEOUT 20)
add_executable(test_native_nvram_compact "${gen4_tests}/test_native_nvram_compact.c" "${gen4_common}/firmware/nvram.c")
target_compile_definitions(test_native_nvram_compact PRIVATE HG_NVRAM_UNIT_TEST)
target_include_directories(test_native_nvram_compact PRIVATE "${gen4_tests}" "${gen4_common}/firmware")
target_compile_options(test_native_nvram_compact PRIVATE -UNDEBUG)
gen4_check(storage native_nvram_compact COMMAND test_native_nvram_compact)

find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
include("${PROJECT_SOURCE_DIR}/compiler/heartgold.cmake")
hg_platform()
option(HEARTGOLD_TRACE_BUILD "Record individual Make rule wall intervals" OFF)
if(HEARTGOLD_TRACE_BUILD)
    foreach(kind COMPILE LINK CUSTOM)
        string(TOLOWER "${kind}" trace_kind)
        set_property(GLOBAL PROPERTY RULE_LAUNCH_${kind}
            "\"${Python3_EXECUTABLE}\" -B \"${gen4_root}/gen4/build/trace_build.py\" ${trace_kind}")
    endforeach()
endif()
add_executable(test_os "${hg_tests}/test_os.c")
target_compile_options(test_os PRIVATE -UNDEBUG)
target_link_libraries(test_os PRIVATE nitro_sdk)
gen4_check(sdk os_init COMMAND test_os)
set_tests_properties(os_init PROPERTIES TIMEOUT 10)
add_executable(test_heap "${hg_tests}/test_heap.c"
    "${game_source}/lib/NitroSystem/src/fnd_expheap.c"
    "${game_source}/lib/NitroSystem/src/fnd_heapcommon.c"
    "${game_source}/lib/NitroSystem/src/fnd_list.c")
target_link_libraries(test_heap PRIVATE nitro_sdk)
target_compile_options(test_heap PRIVATE "-idirafter${game_source}/lib/include"
    -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_heap PRIVATE -fsanitize=address,undefined)
add_dependencies(test_heap fx_constants)
gen4_check(sdk nitrosystem_heap COMMAND test_heap)
# The game build selects the guarded native heap adaptation for this test.
set_tests_properties(nitrosystem_heap PROPERTIES TIMEOUT 30)
add_executable(uncompress_reference "${game_source}/tools/asmdiff/ntruncompbw.c")
set_property(TARGET uncompress_reference PROPERTY EXCLUDE_FROM_ALL TRUE)
add_dependencies(gen4_checks uncompress_reference)
add_executable(test_uncompress "${hg_tests}/test_uncompress.c" "${gen4_common}/runtime/mi.c")
target_link_libraries(test_uncompress PRIVATE nitro_sdk)
target_compile_options(test_uncompress PRIVATE -O2 -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_uncompress PRIVATE -fsanitize=address,undefined)
add_dependencies(test_uncompress fx_constants)
gen4_check(sdk backward_decompression COMMAND test_uncompress $<TARGET_FILE:uncompress_reference>)
set_tests_properties(backward_decompression PROPERTIES TIMEOUT 20 ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0")

# A game build always includes the complete source-owned image graph.
option(HEARTGOLD_NATIVE_OVERLAYS "Build the original native overlay integration" ON)

# --- 9. Original HeartGold (default), with its native build adaptations --------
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
    include("${PROJECT_SOURCE_DIR}/compiler/heartgold.cmake")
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
    include("${CMAKE_CURRENT_LIST_DIR}/compiler/guest32.cmake")
    include("${CMAKE_CURRENT_LIST_DIR}/overlays/overlays.cmake")
    add_dependencies(gen4_checks heartgold_startup_ready heartgold_cartridge)
    gen4_profile_test()
endif()

# Geometry arithmetic is independently sanitizer-tested without the renderer.
add_executable(test_g3_native_math "${hg_tests}/test_g3_native_math.c"
    "${native_sdk}/g3_math.c")
target_include_directories(test_g3_native_math PRIVATE "${ntr_source}/include")
target_compile_options(test_g3_native_math PRIVATE -UNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_g3_native_math PRIVATE -fsanitize=address,undefined)
gen4_check(graphics native_g3_math COMMAND test_g3_native_math)
add_executable(test_g3_raster_rules "${gen4_tests}/test_g3_raster_rules.cpp")
target_link_libraries(test_g3_raster_rules PRIVATE nitro_sdk)
target_compile_options(test_g3_raster_rules PRIVATE -UNDEBUG)
gen4_check(graphics native_g3_raster_rules COMMAND test_g3_raster_rules)
set_tests_properties(native_g3_raster_rules PROPERTIES TIMEOUT 30)
add_executable(test_g3_resolve "${hg_tests}/test_g3_resolve.mm")
target_link_libraries(test_g3_resolve PRIVATE nitro_sdk)
target_include_directories(test_g3_resolve PRIVATE "${PROJECT_BINARY_DIR}/native")
target_compile_features(test_g3_resolve PRIVATE cxx_std_17)
target_compile_options(test_g3_resolve PRIVATE -fobjc-arc -UNDEBUG)
gen4_check(graphics native_g3_tiled_resolve COMMAND test_g3_resolve)
set_tests_properties(native_g3_tiled_resolve PROPERTIES TIMEOUT 30)
add_executable(graphics_replay graphics/graphics_replay.cpp)
target_link_libraries(graphics_replay PRIVATE nitro_sdk)
target_compile_features(graphics_replay PRIVATE cxx_std_17)
add_executable(test_metal_presentation "${hg_tests}/test_metal_presentation.mm")
target_link_libraries(test_metal_presentation PRIVATE nitro_sdk)
target_compile_features(test_metal_presentation PRIVATE cxx_std_17)
target_compile_options(test_metal_presentation PRIVATE -fobjc-arc -UNDEBUG)
gen4_check(graphics native_metal_presentation COMMAND test_metal_presentation)
set_tests_properties(native_metal_presentation PROPERTIES TIMEOUT 30)
add_executable(test_raytraced_lighting "${hg_tests}/test_raytraced_lighting.mm")
target_link_libraries(test_raytraced_lighting PRIVATE nitro_sdk)
target_compile_features(test_raytraced_lighting PRIVATE cxx_std_17)
target_compile_options(test_raytraced_lighting PRIVATE -fobjc-arc -UNDEBUG)
gen4_check(graphics native_raytraced_lighting COMMAND test_raytraced_lighting)
set_tests_properties(native_raytraced_lighting PROPERTIES TIMEOUT 60
    WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}/../.."
    ENVIRONMENT "HEARTGOLD_LIGHTING=raytraced;HEARTGOLD_RENDER_SCALE=2;HEARTGOLD_LIGHTING_SAMPLES=8;HEARTGOLD_SHADOW_SAMPLES=32;HEARTGOLD_SHADOW_ANGLE=3")
gen4_check(graphics native_metal_native_scale COMMAND test_metal_presentation native)
set_tests_properties(native_metal_native_scale PROPERTIES TIMEOUT 30 ENVIRONMENT "HEARTGOLD_RENDER_SCALE=1")

gen4_check(game native_transition_timing
    COMMAND "${Python3_EXECUTABLE}" "${hg_tests}/test_transition_timing.py")
set_tests_properties(native_transition_timing PROPERTIES TIMEOUT 60
    ENVIRONMENT "SDKROOT=${CMAKE_OSX_SYSROOT}")
