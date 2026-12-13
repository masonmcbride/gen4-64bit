# The reference derives Platinum's native compiler environment from a
# checksum-matched DS build. Use the same metadata and guarded adaptations.
set(default_ds_build "$ENV{PLATINUM_DS_BUILD}")
if(NOT default_ds_build AND EXISTS "${GEN4_ROOT}/build/reference-ds/platinum-build/pokeplatinum.us.nds")
    set(default_ds_build "${GEN4_ROOT}/build/reference-ds/platinum-build")
endif()
set(PLATINUM_DS_BUILD "${default_ds_build}" CACHE PATH
    "Existing matching Platinum US Revision 1 DS build directory")
if(NOT PLATINUM_DS_BUILD)
    set(PLATINUM_DS_BUILD "${default_ds_build}")
endif()
if(NOT PLATINUM_DS_BUILD)
    message(STATUS "Set PLATINUM_DS_BUILD to include the matching DS-backed Platinum entry point")
    return()
endif()
get_filename_component(ds_build "${PLATINUM_DS_BUILD}" ABSOLUTE BASE_DIR "${GEN4_ROOT}")
set(game_source "${GEN4_ROOT}/upstream/pokeplatinum")
set(engine_dir "${GEN4_GENERATED}/engine")
set(prepare "${CMAKE_CURRENT_LIST_DIR}/prepare_game.py")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${prepare}" "${gen4_shared}/cmake/native_sources.py"
    "${CMAKE_CURRENT_LIST_DIR}/native_image_graph.py" "${CMAKE_CURRENT_LIST_DIR}/data/game_patches.json"
    "${game_source}/platinum.us/main.lsf.in")
foreach(input IN ITEMS compile_commands.json main.nef pokeplatinum.us.nds
        trainer_ai_script.o trainer_ai.sbin)
    if(NOT EXISTS "${ds_build}/${input}")
        message(FATAL_ERROR "Matching Platinum DS build is missing ${ds_build}/${input}")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${ds_build}/${input}")
endforeach()
file(GLOB overlays CONFIGURE_DEPENDS "${ds_build}/*.sbin")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${overlays})
find_program(llvm_readelf llvm-readelf REQUIRED)
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${prepare}"
    --game "${game_source}" --libntr "${ntr_source}"
    --ds-build "${ds_build}" --output "${engine_dir}" --readelf "${llvm_readelf}"
    COMMAND_ERROR_IS_FATAL ANY)

# Keep the original image boundaries for the PE import contract.
set(pe_sections "${ntr_source}/platform/windows/overlay_sections.h")
function(platinum_middleware name)
    cmake_parse_arguments(middleware "" "" "IMAGES;INCLUDES;DEFINITIONS;SOURCES" ${ARGN})
    add_library(platinum_${name} STATIC EXCLUDE_FROM_ALL ${middleware_SOURCES})
    target_link_libraries(platinum_${name} PRIVATE nitro_config)
    target_compile_definitions(platinum_${name} PRIVATE ${middleware_DEFINITIONS})
    target_include_directories(platinum_${name} PRIVATE
        "${ntr_source}/include" "${GEN4_GENERATED}/include" ${middleware_INCLUDES})
    target_compile_options(platinum_${name} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        -include "${pe_sections}" -ivfsoverlay "${engine_dir}/vfs.json")
    set_property(TARGET platinum_${name} PROPERTY CXX_STANDARD 14)
    set_property(SOURCE ${middleware_SOURCES} APPEND PROPERTY OBJECT_DEPENDS
        "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/data/game_patches.json")
    set_property(GLOBAL APPEND PROPERTY PLATINUM_RESIDENT_LIBRARIES platinum_${name})
    set_property(GLOBAL APPEND PROPERTY PLATINUM_SOURCE_ARCHIVES platinum_${name})
    add_dependencies(platinum_arm9 platinum_${name})
endfunction()
function(platinum_image name)
    set(image platinum_image_${name})
    add_library(${image} STATIC EXCLUDE_FROM_ALL ${ARGN})
    target_link_libraries(${image} PRIVATE nitro_config)
    target_compile_definitions(${image} PRIVATE ${platinum_compile_definitions})
    target_include_directories(${image} PRIVATE
        "${ntr_source}/include" "${GEN4_GENERATED}/include" ${platinum_compile_includes}
        "${gen4_shared}/g2d")
    target_compile_options(${image} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        -include "${pe_sections}" -ivfsoverlay "${engine_dir}/vfs.json")
    # Clang's COFF precompiled-header import resets the writable section pragma.
    target_compile_options(${image} PRIVATE
        "SHELL:-include \"${game_source}/include/pch/global_pch.h\""
        "SHELL:-include \"${engine_dir}/overlay_ids.h\"")
    set_property(GLOBAL APPEND PROPERTY PLATINUM_SOURCE_ARCHIVES ${image})
    add_dependencies(platinum_arm9 ${image})
endfunction()
add_custom_target(platinum_arm9)
set(HEARTGOLD_SILICON_SOURCE "${GEN4_ROOT}/.gen4/heartgold")
set(PLATINUM_DS_BUILD "${ds_build}")
set(game_compile_dir "${engine_dir}")
include("${CMAKE_CURRENT_LIST_DIR}/heartgold_middleware.cmake")
include("${engine_dir}/sources.cmake")

set(hg_g2d_source "${gen4_shared}/g2d")
set(resource_view "${engine_dir}/providers/resource_native.c")
set(cell_view "${engine_dir}/providers/cell_view.inc")
ntr_generate(heartgold-resource-view "${hg_g2d_source}/resource_native.c" "${resource_view}")
ntr_generate(heartgold-cell-view "${GEN4_ROOT}/.gen4/heartgold/cmake/data/catalogue.json.gz" "${cell_view}")
target_sources(platinum_libnnsg2d PRIVATE "${resource_view}" "${cell_view}"
    "${hg_g2d_source}/nanr_decode.c")
target_compile_definitions(platinum_libnnsg2d PRIVATE __alloca=__builtin_alloca)
target_include_directories(platinum_libnnsg2d PRIVATE "${hg_g2d_source}"
    "${engine_dir}/providers" "${game_source}/include" "${ds_build}")
target_include_directories(platinum_libsoc PRIVATE
    "${ntr_source}/platform/common")
target_sources(platinum_libcrypto_ov97 PRIVATE hardware_drivers/boot/rc4.c)
target_sources(platinum_libcrypto_static PRIVATE hardware_drivers/boot/rc4_fast.c)

set(dwc_auth_codec "${engine_dir}/providers/dwc_auth_codec.c")
ntr_generate(heartgold-dwc-auth-codec "${hg_dwc_sources}/net_common.c" "${dwc_auth_codec}")
get_target_property(dwc_base_includes platinum_libdwcbase INCLUDE_DIRECTORIES)
platinum_middleware(dwc_auth_codec IMAGES nintendo_wfc INCLUDES ${dwc_base_includes}
    SOURCES "${dwc_auth_codec}")
include("${CMAKE_CURRENT_LIST_DIR}/platinum_wfc_sources.cmake")
enable_language(ASM)
get_filename_component(game_llvm_tools "${llvm_readelf}" DIRECTORY)
include("${CMAKE_CURRENT_LIST_DIR}/platinum_wfc_setup.cmake")

get_property(resident_libraries GLOBAL PROPERTY PLATINUM_RESIDENT_LIBRARIES)
list(REMOVE_ITEM resident_libraries platinum_wfc_setup_archive platinum_libmb)
set(native_images)
set(id 0)
foreach(name IN LISTS platinum_overlay_names)
    set(member "")
    if(TARGET platinum_image_${name})
        set(member platinum_image_${name})
    endif()
    if(name STREQUAL "wfc_settings")
        string(APPEND member ",platinum_wfc_setup_sources,platinum_wfc_setup_archive,platinum_libmb")
    endif()
    list(APPEND native_images "${id}=${member}")
    math(EXPR id "${id}+1")
endforeach()
set(resident_libraries platinum_image_main ${resident_libraries} platinum_dwc_backup
    platinum_shared_runtime ${sdk_resident})
target_compile_definitions(gen4_launcher_objects PRIVATE PLATINUM_GAME_OVERLAYS)
gen4_link_windows_overlays(platinum RESIDENT ${resident_libraries} IMAGES ${native_images}
    INITIALIZERS "${engine_dir}/overlay-initializers.json")

# The Silicon reference also links the source archives together for diagnostics.
# The actual launcher still uses independently registered overlay modules.
get_property(source_archives GLOBAL PROPERTY PLATINUM_SOURCE_ARCHIVES)
add_executable(platinum_link_check EXCLUDE_FROM_ALL
    hardware_drivers/boot/main.c hardware_drivers/boot/svc_sqrt.c
    "${ntr_source}/platform/windows/cartridge.c")
set_target_properties(platinum_link_check PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_definitions(platinum_link_check PRIVATE HG_CARTRIDGE_PLATINUM)
target_link_libraries(platinum_link_check PRIVATE ${source_archives}
    platinum_wfc_setup_sources platinum_dwc_backup platinum_shared_runtime nitro_sdk ntr_guest32)
target_link_options(platinum_link_check PRIVATE -static LINKER:--error-limit=0)

add_executable(test_platinum_native_soc EXCLUDE_FROM_ALL tests/test_platinum_native_soc.c)
target_include_directories(test_platinum_native_soc PRIVATE ${platinum_compile_includes})
target_compile_options(test_platinum_native_soc PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_native_soc PRIVATE platinum_libsoc nitro_sdk)
target_link_options(test_platinum_native_soc PRIVATE -static)
