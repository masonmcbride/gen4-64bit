# The reference's OVY_0 Wi-Fi and DWC providers close independently of its
# unfinished complete Nintendo DWC image. Keep their original provider owner.
set(dwc_root lib/NitroDWC/src)
set(dwc_members dwc_main ap_connect_control ap_connect auth_client auth_netcheck
    auth_http auth_request friend_manager match_setup transport gs_platform gp_api
    available_check_poll dwc_login friend_callback friend_list gp_buffer gp_connect
    gp_main gp_operation gp_peer gp_search gp_utility gt_buffer gt_connection gt_socket
    match_browse match_command match_connect match_join match_sync nat_negotiate
    query_report_init sb_query_engine sb_server sb_serverlist server_report persist_data net_common)
add_library(heartgold_windows_wifi STATIC
    "${hg_host_source}/hardware_drivers/wireless/native_access.c"
    "${hg_host_source}/hardware_drivers/wireless/dwc_common_state.c"
    "${hg_host_source}/hardware_drivers/wireless/dwc_match_keys.c"
    "${hg_host_source}/hardware_drivers/wireless/windows_dwc_storage.c")
target_link_libraries(heartgold_windows_wifi PRIVATE heartgold_engine_config)
target_compile_options(heartgold_windows_wifi PRIVATE
    "$<$<COMPILE_LANGUAGE:C,CXX>:-include${ntr_source}/platform/windows/overlay_sections.h>")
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

set(data_driver "${hg_cmake_dir}/native_data_ir.py")
set(data_dir "${native_root}/dwc-data")
set(dwc_data "${game_source}/lib/NitroDWC/asm")
set(abi "${data_dir}/abi.c")
add_custom_command(OUTPUT "${abi}"
    COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task dwc_native_data
        --game "${game_source}" --out "${data_dir}" --coff
    DEPENDS "${data_driver}" "${hg_cmake_dir}/data/catalogue.json.gz" VERBATIM)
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
        "${data_driver}" "${hg_cmake_dir}/data/catalogue.json.gz" ${dwc_original_data} VERBATIM)
set(download "${data_dir}/dwc_download_strings.S" "${data_dir}/dwc_nd_pointers.S")
add_custom_command(OUTPUT ${download}
    COMMAND "${Python3_EXECUTABLE}" -B "${data_driver}" --task native_dwc_download_data
        --game "${game_source}" --out "${data_dir}" --coff
    DEPENDS "${data_driver}" "${dwc_data}/dwc_lib_data.s" "${dwc_data}/dwc_lib_rodata.s"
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
        DEPENDS "${data_driver}" "${game_source}/lib/asm/${input}" VERBATIM)
    list(APPEND wifi_resident_data "${output}")
endforeach()
add_library(heartgold_windows_wifi_resident_data OBJECT "${data_dir}/main.S" ${wifi_resident_data})
target_sources(heartgold_windows_runtime PRIVATE $<TARGET_OBJECTS:heartgold_windows_wifi_resident_data>)
target_sources(heartgold_main PRIVATE "${game_source}/${dwc_root}/dwc_auth_wifi_id.c"
    "${gen4_shared}/firmware/dwc_nvram.c"
    "${hg_host_source}/hardware_drivers/wireless/dwc_original_typed_storage.c"
    "${hg_host_source}/hardware_drivers/wireless/local_plaza_join_windows.cpp"
    "${hg_host_source}/hardware_drivers/os/wifi_setup_dispatch.c"
    "${game_source}/tools/nitrogfx/cJSON.c")
set_property(SOURCE "${hg_host_source}/hardware_drivers/wireless/local_plaza_join_windows.cpp"
    APPEND PROPERTY COMPILE_OPTIONS "-iquote${game_source}/tools/nitrogfx")
target_compile_features(heartgold_main PRIVATE cxx_std_17)
target_compile_definitions(heartgold_main PRIVATE HG_WIFI_SETUP_DLL=L"${GEN4_GAME}-ov13.dll")
