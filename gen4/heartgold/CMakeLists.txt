cmake_minimum_required(VERSION 3.30)
project(gen4_heartgold LANGUAGES C CXX)

function(hg_unicode_text target directory)
    set(generator "${PROJECT_SOURCE_DIR}/assets/asset_manifest.py")
    set(charmap "${game_source}/charmap.txt")
    set(header "${directory}/hg_unicode_map.inc")
    add_custom_command(OUTPUT "${header}"
        COMMAND "${Python3_EXECUTABLE}" -B "${generator}" --task unicode_map
            --input "${charmap}" --output "${header}"
        DEPENDS "${generator}" "${charmap}" ${gen4_source_tools} VERBATIM)
    add_custom_target(hg_unicode_map DEPENDS "${header}")
    add_dependencies(${target} hg_unicode_map)
    target_sources(${target} PRIVATE "${PROJECT_SOURCE_DIR}/os/unicode_text.cpp")
    target_include_directories(${target} PRIVATE "${directory}")
endfunction()

set(hg_compiler_dir "${PROJECT_SOURCE_DIR}/compiler")
include("${PROJECT_SOURCE_DIR}/../common/compiler/native_sources.cmake")
file(REAL_PATH "${gen4_upstream}/pokeheartgold" game_source)
if(WIN32)
    include("${PROJECT_SOURCE_DIR}/../build/cmake/CMakeLists.txt")
    target_include_directories(nitro_config INTERFACE "${PROJECT_SOURCE_DIR}")
else()
    set(hg_source_catalogue "${hg_compiler_dir}/data/catalogue.json")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_source_catalogue}")
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    include_directories("${PROJECT_BINARY_DIR}/native-sdk")
    if(CMAKE_C_COMPILER_ID STREQUAL "Clang")
        add_compile_options($<$<COMPILE_LANGUAGE:C>:-Wno-error=incompatible-pointer-types>)
    endif()
    if(DEFINED HEARTGOLD_TRACE_BUILD AND NOT DEFINED GEN4_TRACE_BUILD)
        set(GEN4_TRACE_BUILD "${HEARTGOLD_TRACE_BUILD}")
    endif()

    set(hg_tests "${gen4_tests}/heartgold")
    include("${gen4_tests}/checks.cmake")
    gen4_macos_sdk(heartgold HeartGold OVERLAY_MODE fs-overlay-resident
        SOURCE_AUDIT "${PROJECT_SOURCE_DIR}/compiler/native_sources.py")
    target_compile_definitions(gen_fx_consts PRIVATE HG_GAME_REVISION="${HEARTGOLD_COMMIT}")
    target_include_directories(nitro_config INTERFACE "${PROJECT_SOURCE_DIR}")
    target_compile_definitions(hg_desktop PRIVATE GEN4_INPUT_HOOKS)
    gen4_network(native_host heartgold)
    target_sources(native_host PRIVATE wireless/local_plaza_join.cpp
        "${game_source}/tools/nitrogfx/cJSON.c")
    set_source_files_properties(wireless/local_plaza_join.cpp PROPERTIES
        COMPILE_OPTIONS "-iquote${game_source}/tools/nitrogfx")
    find_library(HG_CORETEXT_FRAMEWORK CoreText REQUIRED)
    hg_unicode_text(native_host "${PROJECT_BINARY_DIR}/native-sdk")
    set_source_files_properties(os/unicode_text.cpp PROPERTIES LANGUAGE OBJCXX COMPILE_OPTIONS "-fobjc-arc")
    target_link_libraries(native_host PUBLIC "${APPKIT}" "${HG_CORETEXT_FRAMEWORK}")
    target_sources(hg_desktop PRIVATE os/trainer_input.mm)

    # Original ARM7 loader and native hardware transport.
    set(wvr_arm7_source "${PROJECT_BINARY_DIR}/native/wvr-arm7/wvr_arm7.c")
    add_custom_command(OUTPUT "${wvr_arm7_source}"
        BYPRODUCTS "${PROJECT_BINARY_DIR}/native/wvr-arm7/wmsp_internal.h"
            "${PROJECT_BINARY_DIR}/native/wvr-arm7/wl_init_layout.h"
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/wireless/wl_arm7_guest32.py" --task native_wvr_arm7
            "${game_source}/sub/lib/src/wvr_driver.c" "${wvr_arm7_source}"
        DEPENDS "${PROJECT_SOURCE_DIR}/wireless/wl_arm7_guest32.py" "${gen4_nitro_wireless}"
            ${gen4_source_tools}
            "${game_source}/sub/lib/src/wvr_driver.c"
            "${game_source}/sub/include/wmsp_internal.h"
            "${game_source}/sub/include/wl_internal.h"
        VERBATIM)
    target_sources(ntr_sim_state PRIVATE "${wvr_arm7_source}")

    set_source_files_properties("${wvr_arm7_source}" PROPERTIES
        INCLUDE_DIRECTORIES "${gen4_common}/runtime")
    option(HEARTGOLD_BUILD_GAME "Build original HeartGold and its assets" ON)
    option(HEARTGOLD_NATIVE_OVERLAYS "Build the original native overlay integration" ON)
    if(NOT HEARTGOLD_BUILD_GAME)
        gen4_heartgold_checks()
        return()
    endif()
    if(NOT CMAKE_GENERATOR STREQUAL "Ninja")
        message(FATAL_ERROR "The production game requires Ninja. Use a fresh Ninja build directory.")
    endif()
    if(NOT HEARTGOLD_NATIVE_OVERLAYS)
        message(FATAL_ERROR "heartgold requires the complete native image graph; HEARTGOLD_NATIVE_OVERLAYS must be ON")
    endif()
endif()

include("${hg_compiler_dir}/native_generation.cmake")

# Main and the independent archives must see the same SDK declarations.
function(hg_compile_member target)
    if(WIN32)
        target_link_libraries(${target} PRIVATE heartgold_engine_config)
    else()
        target_compile_definitions(${target} PRIVATE "$<TARGET_PROPERTY:heartgold_main,COMPILE_DEFINITIONS>")
        target_include_directories(${target} PRIVATE "$<TARGET_PROPERTY:heartgold_main,INCLUDE_DIRECTORIES>")
        target_compile_options(${target} PRIVATE
            "$<$<COMPILE_LANGUAGE:C,CXX>:$<TARGET_PROPERTY:heartgold_main,COMPILE_OPTIONS>>")
        target_link_libraries(${target} PRIVATE nitro_config)
        add_dependencies(${target} fx_constants ${ARGN})
    endif()
    add_dependencies(${target} heartgold_native_headers)
endfunction()

# GF_ASSERT expressions include required resource-registration calls.
set(game_definitions ENGLISH PM_KEEP_ASSERTS HG_USE_ORIGINAL_WM
    HG_GAME_REVISION="${HEARTGOLD_COMMIT}" OS_IE_VBLANK=OS_IE_V_BLANK OS_IE_HBLANK=OS_IE_H_BLANK)
if(GEN4_GAME STREQUAL "soulsilver")
    list(APPEND game_definitions SOULSILVER)
else()
    list(APPEND game_definitions HEARTGOLD)
endif()
set(host_includes "${PROJECT_SOURCE_DIR}" "${PROJECT_SOURCE_DIR}/os")
set(game_includes "${native_root}/include" "${native_root}/lib/include" "${native_root}/src"
    "${game_source}/src" "${game_source}/include" "${game_source}/include/library" "${game_source}/files")
set(sdk_includes "-idirafter${game_source}/lib/include" "-idirafter${game_source}/lib/NitroSDK/include")
set(graphics "${PROJECT_SOURCE_DIR}/graphics/callbacks.c" "${gen4_common}/graphics/g2d/resource_native.c")

add_library(heartgold_main STATIC ${game_sources})
if(WIN32)
    add_library(heartgold_engine_config INTERFACE)
    target_link_libraries(heartgold_engine_config INTERFACE nitro_config)
    # The original player names the SDK volume table by its DS address.
    target_compile_definitions(heartgold_engine_config INTERFACE ${game_definitions} _0210D750=SNDi_DecibelTable)
    target_include_directories(heartgold_engine_config INTERFACE ${host_includes} "${PROJECT_SOURCE_DIR}/wireless"
        ${game_includes} "${native_binary}/files" "${gen4_common}/runtime")
    target_compile_options(heartgold_engine_config INTERFACE ${sdk_includes}
        "-include${hg_native_overlay_header}" "-ivfsoverlay${hg_pokemon_vfs}"
        -fsigned-char -Wno-error=incompatible-pointer-types)

    add_library(heartgold_main_data OBJECT ${hg_main_data_sources})
    target_sources(heartgold_main PRIVATE $<TARGET_OBJECTS:heartgold_main_data>)
    hg_compile_member(heartgold_main)
    add_library(heartgold_windows_runtime STATIC "${game_source}/lib/NitroWiFi/src/stubsmd5.c")
    hg_resident_runtime(heartgold_windows_runtime)
    target_link_libraries(heartgold_windows_runtime PRIVATE heartgold_engine_config)
    set(nnsys_data "${native_root}/lib/asm/nnsys_tables.c")
    gen4_source_job(sdk "" g3-coff-tables "${game_source}/lib/asm/nnsys_data.s" "${nnsys_data}")
    target_sources(heartgold_windows_runtime PRIVATE "${nnsys_data}")
    target_compile_definitions(heartgold_windows_runtime PRIVATE HG_NATIVE_NNSYS_DATA)
    gen4_sound_storage(heartgold_windows_runtime "${native_root}" coff-storage)
    target_sources(heartgold_main PRIVATE ${graphics})
    target_include_directories(heartgold_main PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/native-sdk")
    hg_unicode_text(heartgold_main "${native_root}/text")

    target_sources(heartgold_main PRIVATE ${hg_voice_chat})
    include("${PROJECT_SOURCE_DIR}/overlays/overlays.cmake")
    return()
endif()

add_library(heartgold_runtime STATIC "${game_source}/lib/NitroWiFi/src/stubsmd5.c")
hg_resident_runtime(heartgold_runtime)
target_include_directories(heartgold_runtime PRIVATE "${game_source}/include/library")
target_compile_options(heartgold_runtime PRIVATE "-iquote${game_source}/include")
target_link_libraries(heartgold_runtime PUBLIC nitro_config PRIVATE ntr_dgt ntr_math)
target_include_directories(heartgold_runtime PUBLIC "${PROJECT_SOURCE_DIR}/os")

add_custom_target(heartgold_runtime_sources DEPENDS ${msl_runtime})
add_dependencies(heartgold_runtime heartgold_runtime_sources heartgold_overlay_native_sources)

target_sources(heartgold_main PRIVATE ${hg_voice_chat} ${graphics})
target_include_directories(heartgold_runtime BEFORE PRIVATE "${native_root}/lib/include")
# main.lsf:677 assigns the complete original WM request member to resident.
# Audit the complete member without admitting widened ARM7 wire records into
# the resident link. A guest32 WM boundary is required before admission.
add_library(heartgold_wm_requests_audit OBJECT EXCLUDE_FROM_ALL "${native_root}/${hg_wm_requests}")
hg_compile_member(heartgold_wm_requests_audit heartgold_overlay_native_sources)
target_link_libraries(heartgold_main PUBLIC heartgold_runtime)
target_link_libraries(heartgold_main PRIVATE nitro_sdk)

target_compile_definitions(heartgold_main PRIVATE ${game_definitions})
target_include_directories(heartgold_main PRIVATE ${host_includes} ${game_includes} "${native_binary}/generated/files")
target_compile_options(heartgold_main PRIVATE
    "$<$<COMPILE_LANGUAGE:C,CXX>:-include${hg_native_overlay_header}>"
    "$<$<COMPILE_LANGUAGE:C,CXX>:-ivfsoverlay${hg_pokemon_vfs}>"
    ${sdk_includes})
add_dependencies(heartgold_main fx_constants heartgold_native_headers)
foreach(source src/field_transition_tasks.c src/wifi_plaza/wifi_plaza_player_info.c)
    set_property(SOURCE "${game_source}/${source}" APPEND PROPERTY COMPILE_OPTIONS
        -include "${native_root}/lib/NitroDWC/src/tree-iterator4.h")
endforeach()
set_property(SOURCE "${game_source}/src/colosseum.c" APPEND PROPERTY COMPILE_OPTIONS
    -include "${game_source}/lib/include/cw/function_target.h")

set(hg_asset_source "${PROJECT_SOURCE_DIR}")
set(hg_asset_build "${PROJECT_BINARY_DIR}")
include("${hg_asset_source}/assets/assets.cmake")

add_dependencies(heartgold_main ${heartgold_compile_asset_targets})
gen4_game(heartgold)
add_library(heartgold_training OBJECT os/ev_input.c)
hg_compile_member(heartgold_training ${heartgold_compile_asset_targets})
target_sources(heartgold PRIVATE $<TARGET_OBJECTS:heartgold_training>)
add_dependencies(heartgold assets)
target_link_libraries(heartgold PRIVATE heartgold_main nitro_sdk)
# Typed native storage for the sound labels owned by the original main image.
add_library(heartgold_sound_storage STATIC)
gen4_sound_storage(heartgold_sound_storage "${native_root}" native-storage)
target_link_libraries(heartgold_sound_storage PRIVATE nitro_sdk)
# Original nitro_link_order.json places the empty alias_d750 section immediately
# before SND_util's snd_decibel section: both names identify the same s16[128].
# Use the already emitted SDK table, preserving one owner and identical addresses.
target_link_options(heartgold_sound_storage INTERFACE
    "LINKER:-alias,_SNDi_DecibelTable,__0210D750")
target_include_directories(heartgold_sound_storage PRIVATE "${native_root}/lib/include")
target_compile_options(heartgold_sound_storage PRIVATE "-idirafter${game_source}/lib/include")
add_dependencies(heartgold_sound_storage heartgold_native_headers fx_constants)
target_link_libraries(heartgold_main PUBLIC heartgold_sound_storage)

gen4_heartgold_checks()
include("${hg_compiler_dir}/guest32.cmake")
include("${PROJECT_SOURCE_DIR}/overlays/overlays.cmake")
add_dependencies(gen4_checks heartgold_cartridge)
gen4_heartgold_game_checks()
gen4_startup_checks(heartgold HeartGold native_game_startup)
