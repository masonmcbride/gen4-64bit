# Compile the reference native main image and keep original overlays separate.
set(hg_host_source "${PROJECT_SOURCE_DIR}")
set(hg_compiler_dir "${CMAKE_CURRENT_LIST_DIR}")
set(game_source "${GEN4_ROOT}/upstream/pokeheartgold")
set(native_binary "${GEN4_GENERATED}")
set(native_root "${native_binary}/native")
set(image_graph "${hg_compiler_dir}/native_image_graph.py")
set(graph_dir "${native_binary}/engine")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${game_source}/main.lsf" "${game_source}/global.inc" "${image_graph}"
    "${hg_compiler_dir}/data/catalogue.json.gz" "${gen4_assembly_script}"
    "${hg_host_source}/compiler/guest32/catalogue.json")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${image_graph}"
    --game "${game_source}" --out "${graph_dir}" --object-format coff COMMAND_ERROR_IS_FATAL ANY)
include("${graph_dir}/sources.cmake")
enable_language(ASM)
include("${graph_dir}/main-data.cmake")
include("${graph_dir}/overlay-data.cmake")
set(hg_native_overlay_header "${graph_dir}/heartgold_overlay_ids.h")
include("${PROJECT_SOURCE_DIR}/overlays/overlay_ids.cmake")
include("${hg_compiler_dir}/native_generation.cmake")
include("${hg_compiler_dir}/native_abi_headers.cmake")

execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${GEN4_ROOT}/gen4/build/windows.py" --list
    OUTPUT_VARIABLE windows_adaptations OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${GEN4_ROOT}/gen4/build/windows.py")
include("${hg_compiler_dir}/native_headers.cmake")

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
# The original NitroSystem player names the SDK volume table by its DS address.
target_compile_definitions(heartgold_engine_config INTERFACE _0210D750=SNDi_DecibelTable
    ENGLISH PM_KEEP_ASSERTS HG_USE_ORIGINAL_WM
    HG_GAME_REVISION="${HEARTGOLD_COMMIT}" OS_IE_VBLANK=OS_IE_V_BLANK OS_IE_HBLANK=OS_IE_H_BLANK)
if(GEN4_GAME STREQUAL "soulsilver")
    target_compile_definitions(heartgold_engine_config INTERFACE SOULSILVER)
else()
    target_compile_definitions(heartgold_engine_config INTERFACE HEARTGOLD)
endif()
target_include_directories(heartgold_engine_config INTERFACE
    "${hg_host_source}" "${hg_host_source}/os"
    "${hg_host_source}/wireless"
    "${native_root}/include" "${native_root}/lib/include" "${native_root}/src"
    "${game_source}/src" "${game_source}/include" "${game_source}/include/library"
    "${game_source}/files" "${native_binary}/files" "${gen4_common}/runtime")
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

# Original resident providers from heartgold.cmake and native_overlays.cmake.
set(runtime "${hg_host_source}/os")
add_library(heartgold_windows_runtime_data OBJECT
    "${runtime}/msl_assert_data.S"
    "${runtime}/middleware_version.S"
    "${hg_host_source}/audio/vct_native_bss.S")
add_library(heartgold_windows_runtime STATIC
    "${gen4_common}/runtime/svc_crc16.c"
    "${runtime}/msl_arithmetic.c"
    "${runtime}/card_spi_host.c"
    "${game_source}/lib/MSL_C/src/msl_assert.c"
    "${game_source}/lib/src/nitrocrypto_rc4_init.c"
    $<TARGET_OBJECTS:heartgold_windows_runtime_data>)
target_link_libraries(heartgold_windows_runtime PRIVATE heartgold_engine_config)
add_dependencies(heartgold_windows_runtime heartgold_native_headers)
foreach(member lib/src/nitrocrypto_rc4_fast
        lib/NitroSDK/src/card/card_spi_wait lib/NitroSDK/src/card/card_spi_wait_cycles
        lib/NitroSDK/src/card/card_spi_wait_init)
    set(source "${native_root}/${member}.c")
    native_generate(native "${game_source}/${member}.c" "${source}")
    target_sources(heartgold_windows_runtime PRIVATE "${source}")
endforeach()
foreach(member msl_strtoul msl_strtoul_core msl_scanf_string_read msl_qsort)
    set(source "${native_root}/lib/MSL_C/src/${member}.c")
    native_generate(coordinated-msl "${game_source}/lib/MSL_C/src/${member}.c" "${source}")
    target_sources(heartgold_windows_runtime PRIVATE "${source}")
endforeach()
set(card_storage "${native_root}/lib/asm/card_spi_storage.c")
native_generate(coff-card-spi-storage "${game_source}/lib/asm/nitro_sdk_data.s" "${card_storage}")
set(nnsys_data "${native_root}/lib/asm/nnsys_tables.c")
native_generate(g3-coff-tables "${game_source}/lib/asm/nnsys_data.s" "${nnsys_data}")
target_sources(heartgold_windows_runtime PRIVATE "${card_storage}" "${nnsys_data}")
target_compile_definitions(heartgold_windows_runtime PRIVATE HG_NATIVE_NNSYS_DATA)
foreach(member nnsys_g3d_snd_bss nnsys_snd_arc_strm_bss nnsys_g2d_bss)
    set(source "${native_root}/lib/asm/${member}.c")
    native_generate(coff-storage "${game_source}/lib/asm/${member}.s" "${source}")
    target_sources(heartgold_windows_runtime PRIVATE "${source}")
endforeach()
target_sources(heartgold_main PRIVATE
    "${hg_host_source}/graphics/native_spl_data.c"
    "${gen4_common}/graphics/g2d/resource_native.c"
    "${gen4_common}/graphics/g2d/nanr_decode.c")
target_include_directories(heartgold_main PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/native-sdk")
set(character_map "${native_root}/text/hg_unicode_map.inc")
add_custom_command(OUTPUT "${character_map}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_host_source}/assets/unicode_map.py"
        --charmap "${game_source}/charmap.txt" --output "${character_map}"
    DEPENDS "${hg_host_source}/assets/unicode_map.py" "${game_source}/charmap.txt" VERBATIM)
target_sources(heartgold_main PRIVATE "${runtime}/unicode_text_windows.cpp" "${character_map}")
target_include_directories(heartgold_main PRIVATE "${native_root}/text")
target_link_libraries(${GEN4_GAME} PRIVATE ntr_windows_text)

set(vct_root lib/libVCT/src)
foreach(member vct_packet_buffer vct_audio vct_audio_send vct_fir vct_vad)
    set(source "${native_root}/${vct_root}/${member}.c")
    native_generate(native "${game_source}/${vct_root}/${member}.c" "${source}")
    target_sources(heartgold_main PRIVATE "${source}")
endforeach()
foreach(member vct_adpcm vct_audio_queue vct_codec vct_decoder vct_main vct_mix vct_ssp)
    target_sources(heartgold_main PRIVATE "${game_source}/${vct_root}/${member}.c")
endforeach()

# The reference's OVY_0 Wi-Fi and DWC providers close independently of its
# unfinished complete Nintendo DWC image. Keep their original provider owner.
set(dwc_root lib/NitroDWC/src)
set(dwc_members dwc_main ap_connect_control ap_connect auth_client auth_netcheck
    auth_http auth_request friend_manager match_setup transport gs_platform gp_api
    available_check_poll dwc_login friend_callback friend_list gp_buffer gp_connect
    gp_main gp_operation gp_peer gp_search gp_utility gt_buffer gt_connection gt_socket
    match_browse match_command match_connect match_join match_sync nat_negotiate
    query_report_init sb_query_engine sb_server sb_serverlist server_report persist_data net_common)
set(wifi_state "${native_root}/wifi/dwc_storage.c")
gen4_dwc_storage("${game_source}" control "${wifi_state}")
add_library(heartgold_windows_wifi STATIC
    "${hg_host_source}/wireless/native_access.c"
    "${hg_host_source}/wireless/dwc_common_state.c"
    "${hg_host_source}/wireless/dwc_match_keys.c"
    "${wifi_state}")
target_link_libraries(heartgold_windows_wifi PRIVATE heartgold_engine_config)
target_compile_options(heartgold_windows_wifi PRIVATE
    "$<$<COMPILE_LANGUAGE:C,CXX>:-include${gen4_common}/overlays/windows/overlay_sections.h>")
add_dependencies(heartgold_windows_wifi heartgold_native_headers)
foreach(member IN LISTS dwc_members)
    list(APPEND wifi_sources "${dwc_root}/${member}.c")
endforeach()
list(APPEND wifi_sources src/wifi_connection.c src/voice_chat.c src/voice_chat_conference.c
    lib/NitroDWC/asm/dwc_lib_data.s)
foreach(relative IN LISTS wifi_sources)
    set(kind native)
    if(relative IN_LIST windows_adaptations)
        set(kind windows-native)
    endif()
    set(source "${native_root}/wifi/${relative}")
    if(relative MATCHES "[.]s$")
        string(REGEX REPLACE "[.]s$" ".S" source "${source}")
    else()
        target_sources(heartgold_windows_wifi PRIVATE "${source}")
    endif()
    native_generate(${kind} "${game_source}/${relative}" "${source}")
endforeach()

set(data_driver "${hg_compiler_dir}/native_data_ir.py")
set(data_dir "${native_root}/dwc-data")
set(dwc_data "${game_source}/lib/NitroDWC/asm")
set(abi "${data_dir}/abi.c")
add_custom_command(OUTPUT "${abi}"
    COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task dwc_native_data
        --game "${game_source}" --out "${data_dir}" --coff
    DEPENDS "${data_driver}" "${gen4_assembly_script}" "${hg_compiler_dir}/data/catalogue.json.gz" VERBATIM)
add_library(heartgold_windows_dwc_abi OBJECT "${abi}")
target_link_libraries(heartgold_windows_dwc_abi PRIVATE heartgold_engine_config)
add_dependencies(heartgold_windows_dwc_abi heartgold_native_headers)
file(GLOB dwc_original_data CONFIGURE_DEPENDS "${dwc_data}/*.s")
set(dwc_selected "${data_dir}/main.S" "${data_dir}/OVY_0_qr.S"
    "${data_dir}/OVY_0_bulk.S" "${data_dir}/OVY_0_frontier.S" "${data_dir}/OVY_0_ssid.S")
add_custom_command(OUTPUT ${dwc_selected}
    BYPRODUCTS "${data_dir}/OVY_0.S" "${data_dir}/manifest.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task dwc_native_data
        --game "${game_source}" --out "${data_dir}" --abi-object "$<TARGET_OBJECTS:heartgold_windows_dwc_abi>" --coff
    DEPENDS heartgold_windows_dwc_abi $<TARGET_OBJECTS:heartgold_windows_dwc_abi>
        "${data_driver}" "${gen4_assembly_script}" "${hg_compiler_dir}/data/catalogue.json.gz" ${dwc_original_data} VERBATIM)
set(download "${data_dir}/dwc_download_strings.S" "${data_dir}/dwc_nd_pointers.S")
add_custom_command(OUTPUT ${download}
    COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task native_dwc_download_data
        --game "${game_source}" --out "${data_dir}" --coff
    DEPENDS "${data_driver}" "${gen4_assembly_script}" "${dwc_data}/dwc_lib_data.s" "${dwc_data}/dwc_lib_rodata.s"
        "${game_source}/${dwc_root}/net_common.c" VERBATIM)
list(REMOVE_ITEM dwc_selected "${data_dir}/main.S")
add_library(heartgold_windows_wifi_data OBJECT ${dwc_selected} ${download}
    "${native_root}/wifi/lib/NitroDWC/asm/dwc_lib_data.S")
target_sources(heartgold_windows_wifi PRIVATE $<TARGET_OBJECTS:heartgold_windows_wifi_data>)
foreach(kind wifi_constants wifi_bss_safe)
    set(input wifi_data.s)
    if(kind STREQUAL "wifi_bss_safe")
        set(input wifi_bss.s)
    endif()
    set(output "${data_dir}/${kind}.S")
    add_custom_command(OUTPUT "${output}" "${data_dir}/${kind}.json"
        COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task native_${kind}
            --game "${game_source}" --output "${output}" --report "${data_dir}/${kind}.json" --coff
        DEPENDS "${data_driver}" "${gen4_assembly_script}" "${game_source}/lib/asm/${input}" VERBATIM)
    list(APPEND wifi_resident_data "${output}")
endforeach()
add_library(heartgold_windows_wifi_resident_data OBJECT "${data_dir}/main.S" ${wifi_resident_data})
target_sources(heartgold_windows_runtime PRIVATE $<TARGET_OBJECTS:heartgold_windows_wifi_resident_data>)
target_sources(heartgold_main PRIVATE "${game_source}/${dwc_root}/dwc_auth_wifi_id.c"
    "${gen4_common}/firmware/dwc_nvram.c"
    "${hg_host_source}/wireless/dwc_original_typed_storage.c"
    "${hg_host_source}/wireless/local_plaza_join_windows.cpp"
    "${hg_host_source}/os/wifi_setup_dispatch.c"
    "${game_source}/tools/nitrogfx/cJSON.c")
set_property(SOURCE "${hg_host_source}/wireless/local_plaza_join_windows.cpp"
    APPEND PROPERTY COMPILE_OPTIONS "-iquote${game_source}/tools/nitrogfx")
target_compile_features(heartgold_main PRIVATE cxx_std_17)
target_compile_definitions(heartgold_main PRIVATE HG_WIFI_SETUP_DLL=L"${GEN4_GAME}-ov13.dll")

add_library(heartgold_windows_wm STATIC)
gen4_wireless(heartgold_windows_wm)
target_link_libraries(heartgold_windows_wm PRIVATE heartgold_engine_config)
add_dependencies(heartgold_windows_wm heartgold_native_headers)
target_sources(heartgold_main PRIVATE "${hg_host_source}/graphics/nsbta_callback.c")

# Keep original overlay source membership in independent archives. Native
# data and overlay loading are integrated independently of C compilation.
add_custom_target(heartgold_arm9 DEPENDS heartgold_main)
set(native_images)
set(id 0)
foreach(name IN LISTS hg_overlay_names)
    set(sources ${hg_original_image_${name}_sources})
    set(data ${hg_overlay_${name}_data})
    if(name STREQUAL "ds_protect")
        list(APPEND sources "${hg_host_source}/os/dsprot_main_encrypted.c")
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
    target_compile_options(${image} PRIVATE "-include${gen4_common}/overlays/windows/overlay_sections.h")
    if(name STREQUAL "OVY_45")
        target_compile_options(heartgold_image_${name} PRIVATE "-include${native_root}/lib/NitroDWC/src/tree-iterator4.h")
        target_sources(${image} PRIVATE "${hg_host_source}/overlays/OVY_45/lobby_abi.cpp")
    endif()
    add_dependencies(heartgold_image_${name} heartgold_native_headers)
    add_dependencies(heartgold_arm9 heartgold_image_${name})
    if(name STREQUAL "OVY_0")
        list(APPEND native_images "${id}=heartgold_windows_wifi")
    elseif(NOT name STREQUAL "OVY_13")
        # HeartGold reserves OVY_13 for the original, incomplete WFC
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
