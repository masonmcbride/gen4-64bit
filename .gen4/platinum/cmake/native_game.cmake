set(PLATINUM_DS_BUILD "${game_source}/build" CACHE PATH
    "Matching US Revision 1 Nintendo DS build for original generated headers")
if(NOT EXISTS "${PLATINUM_DS_BUILD}/compile_commands.json")
    message(FATAL_ERROR "Use the matching US Revision 1 Nintendo DS build as PLATINUM_DS_BUILD")
endif()

set(game_compile_dir "${PROJECT_BINARY_DIR}/native-game")
get_target_property(game_llvm_tools guest32-lower HG_LLVM_TOOLS_DIR)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${PROJECT_SOURCE_DIR}/cmake/prepare_game.py"
    "${gen4_shared}/cmake/native_sources.py"
    "${PROJECT_SOURCE_DIR}/cmake/native_image_graph.py"
    "${PROJECT_SOURCE_DIR}/cmake/data/game_patches.json"
    "${game_source}/platinum.us/main.lsf.in"
    "${game_source}/platinum.us/sbins_shared.sha1"
    "${game_source}/platinum.us/sbins_rev1.sha1"
    "${PLATINUM_DS_BUILD}/compile_commands.json"
    "${PLATINUM_DS_BUILD}/main.nef"
    "${PLATINUM_DS_BUILD}/trainer_ai_script.o"
    "${PLATINUM_DS_BUILD}/trainer_ai.sbin"
    "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds")
file(GLOB matching_overlay_binaries CONFIGURE_DEPENDS "${PLATINUM_DS_BUILD}/*.sbin")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${matching_overlay_binaries})
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/prepare_game.py"
    --game "${game_source}" --libntr "${ntr_source}"
    --ds-build "${PLATINUM_DS_BUILD}" --output "${game_compile_dir}"
    --readelf "${game_llvm_tools}/llvm-readelf"
    COMMAND_ERROR_IS_FATAL ANY)

add_custom_target(platinum_arm9)
include(cmake/heartgold_middleware.cmake)

function(platinum_middleware name)
    cmake_parse_arguments(middleware "" "" "IMAGES;INCLUDES;DEFINITIONS;SOURCES" ${ARGN})
    set(target "platinum_${name}")
    add_library(${target} STATIC EXCLUDE_FROM_ALL ${middleware_SOURCES})
    set_property(SOURCE ${middleware_SOURCES} APPEND PROPERTY OBJECT_DEPENDS
        "${PROJECT_SOURCE_DIR}/cmake/data/game_patches.json")
    target_link_libraries(${target} PRIVATE nitro_config)
    set_target_properties(${target} PROPERTIES CXX_STANDARD 14 CXX_STANDARD_REQUIRED YES)
    target_compile_definitions(${target} PRIVATE ${middleware_DEFINITIONS})
    target_include_directories(${target} PRIVATE
        "${ntr_source}/include" "${PROJECT_BINARY_DIR}/include" ${middleware_INCLUDES})
    target_compile_options(${target} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        -ivfsoverlay "${game_compile_dir}/vfs.json")
    set_target_properties(${target} PROPERTIES
        ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/middleware" PLATINUM_IMAGES "${middleware_IMAGES}")
    set_property(GLOBAL APPEND PROPERTY PLATINUM_MIDDLEWARE_TARGETS ${target})
    add_dependencies(platinum_arm9 ${target})
endfunction()

function(platinum_image name)
    set(target "platinum_${name}")
    add_library(${target} STATIC EXCLUDE_FROM_ALL ${ARGN})
    target_link_libraries(${target} PRIVATE nitro_sdk)
    target_compile_definitions(${target} PRIVATE ${platinum_compile_definitions})
    # Keep the fork's SDK headers ahead of original game and generated includes.
    target_include_directories(${target} PRIVATE
        "${ntr_source}/include" "${PROJECT_BINARY_DIR}/include" ${platinum_compile_includes})
    target_compile_options(${target} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        -ivfsoverlay "${game_compile_dir}/vfs.json")
    if(name STREQUAL "main")
        target_precompile_headers(${target} PRIVATE
            "${game_source}/include/pch/global_pch.h" "${game_compile_dir}/overlay_ids.h")
    else()
        target_precompile_headers(${target} REUSE_FROM platinum_main)
    endif()
    set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/images")
    set_property(GLOBAL APPEND PROPERTY PLATINUM_GAME_IMAGE_TARGETS ${target})
    add_dependencies(platinum_arm9 ${target})
endfunction()

include("${game_compile_dir}/sources.cmake")
set(native_network "${game_compile_dir}/providers/native_network.c")
ntr_generate(heartgold-native-network "${hg_wireless}/native_network.c" "${native_network}")
target_sources(platinum_libsoc PRIVATE "${native_network}")
target_include_directories(platinum_libsoc PRIVATE "${hg_wireless}")

add_executable(test_platinum_native_soc tests/test_platinum_native_soc.c)
target_include_directories(test_platinum_native_soc PRIVATE ${platinum_compile_includes})
target_compile_options(test_platinum_native_soc PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_native_soc PRIVATE platinum_libsoc nitro_sdk)
add_test(NAME platinum_native_soc COMMAND test_platinum_native_soc)
set_tests_properties(platinum_native_soc PROPERTIES TIMEOUT 15)

include(cmake/platinum_wfc.cmake)

set(dwc_auth_codec "${game_compile_dir}/providers/dwc_auth_codec.c")
ntr_generate(heartgold-dwc-auth-codec "${hg_dwc_sources}/net_common.c" "${dwc_auth_codec}")
get_target_property(dwc_base_includes platinum_libdwcbase INCLUDE_DIRECTORIES)
platinum_middleware(dwc_auth_codec IMAGES nintendo_wfc INCLUDES ${dwc_base_includes}
    SOURCES "${dwc_auth_codec}")

set(hg_g2d_source "${gen4_shared}/g2d")
set(platinum_resource_view "${game_compile_dir}/providers/resource_native.c")
set(platinum_cell_view "${game_compile_dir}/providers/cell_view.inc")
ntr_generate(heartgold-resource-view "${hg_g2d_source}/resource_native.c" "${platinum_resource_view}")
ntr_generate(heartgold-cell-view "${heartgold_reference}/cmake/data/catalogue.json.gz" "${platinum_cell_view}")
target_sources(platinum_libnnsg2d PRIVATE "${platinum_resource_view}" "${platinum_cell_view}"
    "${hg_g2d_source}/nanr_decode.c")
target_include_directories(platinum_libnnsg2d PRIVATE "${hg_g2d_source}"
    "${game_compile_dir}/providers" "${game_source}/include" "${PLATINUM_DS_BUILD}")
target_include_directories(platinum_main PRIVATE "${hg_g2d_source}")

add_test(NAME platinum_matching_cartridge COMMAND test_native_cartridge_storage
    "${PROJECT_BINARY_DIR}" "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds")

# Overlay 97's RC4 entry is ARM assembly in the matching DS build.
target_sources(platinum_libcrypto_ov97 PRIVATE hardware_drivers/boot/rc4.c)
# The wireless setup provider uses the original main-image fast RC4 ABI.
target_sources(platinum_libcrypto_static PRIVATE hardware_drivers/boot/rc4_fast.c)

# Check that the compiled providers close every reachable native reference.
# This diagnostic does not register the game overlays or install a launcher.
get_property(platinum_image_targets GLOBAL PROPERTY PLATINUM_GAME_IMAGE_TARGETS)
get_property(platinum_middleware_targets GLOBAL PROPERTY PLATINUM_MIDDLEWARE_TARGETS)
add_executable(platinum_link_check EXCLUDE_FROM_ALL $<TARGET_OBJECTS:platinum_boot>)
set_target_properties(platinum_link_check PROPERTIES LINKER_LANGUAGE CXX)
target_link_libraries(platinum_link_check PRIVATE ${platinum_image_targets}
    ${platinum_middleware_targets} platinum_shared_runtime platinum_dwc_backup overlay_native nitro_sdk)

include(cmake/platinum_launcher.cmake)

add_executable(test_platinum_nitrosystem_heap tests/test_platinum_nitrosystem_heap.c)
target_include_directories(test_platinum_nitrosystem_heap PRIVATE ${platinum_compile_includes})
target_compile_options(test_platinum_nitrosystem_heap PRIVATE -UNDEBUG
    -ivfsoverlay "${game_compile_dir}/vfs.json")
target_link_libraries(test_platinum_nitrosystem_heap PRIVATE platinum_libnnsfnd nitro_sdk)
add_test(NAME platinum_nitrosystem_heap COMMAND test_platinum_nitrosystem_heap)

# Exercise native game memory contracts with the actual game and SDK heaps.
foreach(regression game_heap character_sprite)
    set(test_target "test_platinum_${regression}")
    add_executable(${test_target} "tests/test_platinum_${regression}.c" "${game_source}/src/heap.c")
    target_compile_definitions(${test_target} PRIVATE ${platinum_compile_definitions})
    target_include_directories(${test_target} PRIVATE "${ntr_source}/include"
        "${PROJECT_BINARY_DIR}/include" ${platinum_compile_includes} "${hg_g2d_source}")
    target_precompile_headers(${test_target} PRIVATE "${game_source}/include/pch/global_pch.h")
    target_compile_options(${test_target} PRIVATE -UNDEBUG
        -ivfsoverlay "${game_compile_dir}/vfs.json")
    target_link_libraries(${test_target} PRIVATE platinum_libnnsg2d platinum_libnnsfnd nitro_sdk)
    add_test(NAME "platinum_${regression}" COMMAND ${test_target})
endforeach()
target_sources(test_platinum_character_sprite PRIVATE "${game_source}/src/character_sprite.c")
