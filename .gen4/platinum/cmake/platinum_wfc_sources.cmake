set(nd_host "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/download")

set(wfc_ssl_priority "${game_compile_dir}/providers/ssl_priority.c")
set(wfc_nas_time "${game_compile_dir}/providers/nas_time.c")
ntr_generate(heartgold-wfc-ssl-priority
    "${heartgold_original}/lib/libCPS/src/cps_ssl_util.c" "${wfc_ssl_priority}")
ntr_generate(heartgold-wfc-nas-time "${hg_dwc_sources}/auth_netcheck.c" "${wfc_nas_time}")
platinum_middleware(wfc_state IMAGES nintendo_wfc INCLUDES ${platinum_compile_includes}
    SOURCES "${wfc_ssl_priority}" "${wfc_nas_time}"
        "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/native_ap_info.c")

set(nas_dir "${game_compile_dir}/providers/nas")
set(nas_include "${nas_dir}/include")
set(nas_header "${nas_include}/dwc/auth_internal.h")
ntr_generate(heartgold-wfc-auth-internal
    "${heartgold_original}/lib/include/dwc/auth_internal.h" "${nas_header}")
set(nas_sources)
foreach(member IN ITEMS auth_client auth_http auth_request auth_netcheck)
    string(REPLACE "_" "-" patch "${member}")
    set(output "${nas_dir}/${member}.c")
    ntr_generate("heartgold-wfc-${patch}" "${hg_dwc_sources}/${member}.c" "${output}")
    list(APPEND nas_sources "${output}")
endforeach()
set(nas_data "${nas_dir}/strings.c")
set(nas_data_tool "${PROJECT_SOURCE_DIR}/cmake/prepare_dwc_auth_data.py")
set(nas_checksums "${game_source}/platinum.us/sbins_shared.sha1")
set(nas_overlay "${PLATINUM_DS_BUILD}/nintendo_wfc.sbin")
add_custom_command(OUTPUT "${nas_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${nas_data_tool}"
        --reference "${heartgold_reference}" --checksums "${nas_checksums}"
        --overlay "${nas_overlay}" --output "${nas_data}" --source ${nas_sources}
    DEPENDS "${nas_data_tool}" "${nas_checksums}" "${nas_overlay}" ${nas_sources}
        "${gen4_shared}/cmake/native_sources.py"
        "${heartgold_reference}/cmake/native_data_ir.py"
        "${heartgold_original}/lib/NitroDWC/asm/dwc_lib_data.s" VERBATIM)

set(nas_host "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/nas")
get_target_property(nas_sdk_includes platinum_libdwcbase INCLUDE_DIRECTORIES)
platinum_middleware(libdwcauth IMAGES nintendo_wfc INCLUDES "${nas_host}" "${nas_include}"
    "${gen4_shared}" ${nas_sdk_includes}
    DEFINITIONS LINK_PPWLOBBY SDK_FINALROM
    SOURCES "${nas_header}" ${nas_sources} "${nas_data}"
        "${nas_host}/platinum_auth.c" "${nas_host}/platinum_access.c")
target_compile_options(platinum_libdwcauth PRIVATE "-idirafter${heartgold_original}/lib/include")
target_link_libraries(platinum_libdwcauth PRIVATE platinum_libdwcbase platinum_libsoc
    platinum_wfc_state platinum_dwc_backup platinum_dwc_auth_codec)

set(wds_host "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/wds")
set(wds_data "${game_compile_dir}/providers/wds_key.c")
add_custom_command(OUTPUT "${wds_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${nas_data_tool}" --wds
        --reference "${heartgold_reference}" --checksums "${nas_checksums}"
        --overlay "${nas_overlay}" --output "${wds_data}"
    DEPENDS "${nas_data_tool}" "${gen4_shared}/cmake/native_sources.py"
        "${nas_checksums}" "${nas_overlay}" VERBATIM)
platinum_middleware(libdwcac_wds IMAGES nintendo_wfc INCLUDES ${nas_sdk_includes}
    "${game_source}/lib/crypto/include"
    SOURCES "${wds_data}" "${wds_host}/platinum_wds.c" "${wds_host}/beacon.c")
target_link_libraries(platinum_libdwcac_wds PRIVATE platinum_libdwcbase
    platinum_libcrypto_static platinum_shared_runtime)

set(nd_dir "${game_compile_dir}/providers/download")
set(nd_include "${nd_dir}/include")
set(nd_header "${nd_include}/dwc/http_socket_internal.h")
ntr_generate(heartgold-nd-http-socket-internal
    "${heartgold_original}/lib/include/dwc/http_socket_internal.h" "${nd_header}")
set(nd_sources)
foreach(member IN ITEMS http_engine_init http_engine_request http_socket_queue http_socket_request http_socket_worker)
    string(REPLACE "_" "-" patch "${member}")
    set(output "${nd_dir}/${member}.c")
    ntr_generate("heartgold-nd-${patch}" "${hg_dwc_sources}/${member}.c" "${output}")
    list(APPEND nd_sources "${output}")
endforeach()
set(nd_data "${nd_dir}/data.c")
set(nd_overlay "${PLATINUM_DS_BUILD}/http.sbin")
add_custom_command(OUTPUT "${nd_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${nas_data_tool}" --download
        --reference "${heartgold_reference}" --checksums "${nas_checksums}"
        --overlay "${nd_overlay}" --output "${nd_data}" --source ${nd_sources}
    DEPENDS "${nas_data_tool}" "${nas_checksums}" "${nd_overlay}" ${nd_sources}
        "${gen4_shared}/cmake/native_sources.py"
        "${heartgold_reference}/cmake/native_data_ir.py"
        "${heartgold_original}/lib/NitroDWC/asm/http_data.s" VERBATIM)
platinum_middleware(libdwcnd IMAGES http INCLUDES "${nd_host}" "${nd_include}" "${hg_wireless}"
    "${nas_host}" ${nas_sdk_includes}
    SOURCES "${nd_header}" "${nd_data}" ${nd_sources} "${nd_host}/platinum_nd.c" "${nd_host}/nd_worker.c")
target_compile_options(platinum_libdwcnd PRIVATE "-idirafter${heartgold_original}/lib/include")
target_link_libraries(platinum_libdwcnd PRIVATE platinum_libsoc platinum_dwc_backup platinum_wfc_state)

