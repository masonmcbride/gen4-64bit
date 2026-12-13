# Compile the reference native main image and keep original overlays separate.
set(hg_host_source "${PROJECT_SOURCE_DIR}")
set(hg_cmake_dir "${CMAKE_CURRENT_LIST_DIR}")
set(game_source "${GEN4_ROOT}/upstream/pokeheartgold")
set(native_binary "${GEN4_GENERATED}")
set(native_root "${native_binary}/native")
set(image_graph "${hg_cmake_dir}/native_image_graph.py")
set(graph_dir "${native_binary}/engine")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${game_source}/main.lsf" "${game_source}/global.inc" "${image_graph}"
    "${hg_cmake_dir}/data/catalogue.json.gz"
    "${hg_host_source}/compiler/guest32/catalogue.json")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${image_graph}"
    --game "${game_source}" --out "${graph_dir}" --object-format coff COMMAND_ERROR_IS_FATAL ANY)
include("${graph_dir}/sources.cmake")
enable_language(ASM)
include("${graph_dir}/main-data.cmake")
include("${graph_dir}/overlay-data.cmake")
set(hg_native_overlay_header "${graph_dir}/heartgold_overlay_ids.h")
include("${hg_cmake_dir}/overlay_ids.cmake")
include("${hg_cmake_dir}/native_generation.cmake")
include("${hg_cmake_dir}/native_abi_headers.cmake")

execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/windows_compat.py" --list
    OUTPUT_VARIABLE windows_adaptations OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_cmake_dir}/windows_compat.py")
include("${hg_cmake_dir}/native_headers.cmake")

execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${native_script}" --list-main-sources
    OUTPUT_VARIABLE adapted_sources OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${native_script}" --list-overlay-sources
    OUTPUT_VARIABLE overlay_adaptations OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
foreach(relative IN LISTS overlay_adaptations windows_adaptations)
    if("${game_source}/${relative}" IN_LIST game_sources)
        list(APPEND adapted_sources "${relative}")
    endif()
endforeach()
list(APPEND adapted_sources src/poke_overlay.c)
list(REMOVE_DUPLICATES adapted_sources)
foreach(relative IN LISTS adapted_sources)
    set(source "${game_source}/${relative}")
    if(NOT source IN_LIST game_sources)
        message(FATAL_ERROR "The pinned HeartGold main image no longer owns ${relative}")
    endif()
    set(output "${native_root}/${relative}")
    set(kind native)
    if(relative IN_LIST windows_adaptations)
        set(kind windows-native)
    endif()
    native_generate(${kind} "${source}" "${output}")
    get_filename_component(original_dir "${source}" DIRECTORY)
    set_property(SOURCE "${output}" APPEND PROPERTY COMPILE_OPTIONS "-iquote${original_dir}")
    list(REMOVE_ITEM game_sources "${source}")
    list(APPEND game_sources "${output}")
endforeach()

add_library(heartgold_engine_config INTERFACE)
target_link_libraries(heartgold_engine_config INTERFACE nitro_config)
target_compile_definitions(heartgold_engine_config INTERFACE ENGLISH PM_KEEP_ASSERTS HG_USE_ORIGINAL_WM
    HG_GAME_REVISION="${HEARTGOLD_COMMIT}" OS_IE_VBLANK=OS_IE_V_BLANK OS_IE_HBLANK=OS_IE_H_BLANK)
if(GEN4_GAME STREQUAL "soulsilver")
    target_compile_definitions(heartgold_engine_config INTERFACE SOULSILVER)
else()
    target_compile_definitions(heartgold_engine_config INTERFACE HEARTGOLD)
endif()
target_include_directories(heartgold_engine_config INTERFACE
    "${hg_host_source}/hardware_drivers" "${hg_host_source}/hardware_drivers/os"
    "${hg_host_source}/hardware_drivers/wireless"
    "${native_root}/include" "${native_root}/lib/include" "${native_root}/src"
    "${game_source}/src" "${game_source}/include" "${game_source}/include/library"
    "${game_source}/files" "${native_binary}/files" "${ntr_source}/platform/common")
target_compile_options(heartgold_engine_config INTERFACE
    "-idirafter${game_source}/lib/include" "-idirafter${game_source}/lib/NitroSDK/include"
    "-include${hg_native_overlay_header}" "-ivfsoverlay${hg_pokemon_vfs}"
    -mno-ms-bitfields -fsigned-char -Wno-error=incompatible-pointer-types)

add_library(heartgold_main_data OBJECT ${hg_main_data_sources})
add_library(heartgold_main STATIC ${game_sources} $<TARGET_OBJECTS:heartgold_main_data>)
set(msl_ctype "${native_root}/msl_ctype.c")
set(msl_extras "${native_root}/msl_string_extras.c")
native_generate(coordinated-msl "${game_source}/lib/MSL_C/asm/MSL_Common_ctype.s" "${msl_ctype}")
native_generate(windows-native "${game_source}/lib/MSL_C/src/msl_string_extras.c" "${msl_extras}")
target_sources(heartgold_main PRIVATE "${msl_ctype}" "${msl_extras}")
target_link_libraries(heartgold_main PRIVATE heartgold_engine_config)
add_dependencies(heartgold_main heartgold_native_headers)

include("${hg_cmake_dir}/windows-providers.cmake")
include("${hg_cmake_dir}/windows-wireless.cmake")

set(hg_middleware "${game_source}/lib/NitroSDK/src")
set(hg_radio "${hg_host_source}/hardware_drivers/wireless")
add_library(heartgold_windows_wm STATIC
    "${ntr_source}/libraries/wm/src/wm_core_compat.c"
    "${hg_middleware}/wm_requests.c" "${hg_middleware}/wm_data_sharing.c" "${hg_middleware}/wm_settings.c"
    "${gen4_shared}/wireless/wm_original_scalar_storage.c" "${gen4_shared}/wireless/wm_native_work_storage.c"
    "${gen4_shared}/wireless/wvr_native_adapted.c" "${gen4_shared}/wireless/wvr_native_state.c")
target_link_libraries(heartgold_windows_wm PRIVATE heartgold_engine_config)
add_dependencies(heartgold_windows_wm heartgold_native_headers)
target_sources(heartgold_main PRIVATE "${hg_host_source}/hardware_drivers/graphics/nsbta_callback.c")

# Keep original overlay source membership in independent archives. Native
# data and overlay loading are integrated independently of C compilation.
add_custom_target(heartgold_arm9 DEPENDS heartgold_main)
set(native_images)
set(id 0)
foreach(name IN LISTS hg_overlay_names)
    set(sources ${hg_original_image_${name}_sources})
    set(data ${hg_overlay_${name}_data})
    if(name STREQUAL "ds_protect")
        list(APPEND sources "${hg_host_source}/hardware_drivers/os/dsprot_main_encrypted.c")
    endif()
    if(NOT sources AND NOT data)
        math(EXPR id "${id}+1")
        continue()
    endif()
    set(image_sources)
    foreach(source IN LISTS sources)
        cmake_path(IS_PREFIX native_root "${source}" NORMALIZE adapted)
        if(adapted)
            file(RELATIVE_PATH relative "${native_root}" "${source}")
        else()
            file(RELATIVE_PATH relative "${game_source}" "${source}")
        endif()
        if(relative IN_LIST windows_adaptations)
            set(source "${native_root}/${relative}")
            native_generate(windows-native "${game_source}/${relative}" "${source}")
        elseif(adapted OR relative IN_LIST overlay_adaptations)
            set(source "${native_root}/${relative}")
            native_generate(native "${game_source}/${relative}" "${source}")
        endif()
        list(APPEND image_sources "${source}")
    endforeach()
    set(image heartgold_image_${name})
    if(data)
        add_library(${image}_data OBJECT EXCLUDE_FROM_ALL ${data})
        list(APPEND image_sources $<TARGET_OBJECTS:${image}_data>)
    endif()
    add_library(${image} STATIC EXCLUDE_FROM_ALL ${image_sources})
    target_link_libraries(${image} PRIVATE heartgold_engine_config)
    target_compile_options(${image} PRIVATE "-include${ntr_source}/platform/windows/overlay_sections.h")
    if(name STREQUAL "OVY_45")
        target_compile_options(heartgold_image_${name} PRIVATE "-include${native_root}/lib/NitroDWC/src/tree-iterator4.h")
        target_sources(${image} PRIVATE "${hg_host_source}/hardware_drivers/overlays/OVY_45/lobby_abi.cpp")
    endif()
    add_dependencies(heartgold_image_${name} heartgold_native_headers)
    add_dependencies(heartgold_arm9 heartgold_image_${name})
    if(name STREQUAL "OVY_0")
        list(APPEND native_images "${id}=heartgold_windows_wifi")
    elseif(NOT name STREQUAL "OVY_13")
        # The Silicon build reserves OVY_13 for the original, incomplete WFC
        # settings image. The real source archive remains in heartgold_arm9.
        list(APPEND native_images "${id}=${image}")
    endif()
    math(EXPR id "${id}+1")
endforeach()

target_compile_definitions(gen4_launcher_objects PRIVATE HG_NATIVE_OVERLAYS)
# These original modules have one DS SINIT each.
set(hg_initializers "${graph_dir}/overlay-initializers.json")
file(GENERATE OUTPUT "${hg_initializers}" CONTENT "{\"12\": 1, \"57\": 1}\n")
gen4_link_windows_overlays(${GEN4_GAME} RESIDENT heartgold_main heartgold_windows_wm heartgold_windows_runtime ${sdk_resident}
    IMAGES ${native_images} UNREGISTERED 0 INITIALIZERS "${hg_initializers}")
