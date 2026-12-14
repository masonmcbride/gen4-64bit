set(wireless_rules "${PROJECT_SOURCE_DIR}/wireless/sources.json")
set(wm_include "${game_compile_dir}/providers/include")
set(wm_header "${wm_include}/nitro/wm/wm_internal.h")
set(wireless_tool "${PROJECT_SOURCE_DIR}/wireless/wireless.py")
set(wireless_hashes "${game_source}/platinum.us/sbins_shared.sha1")
gen4_middleware_source(lib/include/nitro/wm/wm_internal.h "${wm_header}")
if(NOT WIN32)
    gen4_sdk_providers("${game_compile_dir}/providers")
endif()
ntr_library(platinum_shared_runtime
    ${native_hash1} ${native_mi_clear} "${wm_header}"
    "${gen4_middleware_root}/lib/NitroWiFi/src/stubsmd5.c"
    "${gen4_common}/runtime/svc_crc16.c")
gen4_wireless(platinum_shared_runtime)
target_include_directories(platinum_shared_runtime PRIVATE "${wm_include}")
target_compile_definitions(platinum_shared_runtime PRIVATE HG_USE_ORIGINAL_WM)
target_compile_options(platinum_shared_runtime PRIVATE
    "-idirafter${gen4_middleware_root}/include/library"
    "-idirafter${gen4_middleware_root}/lib/NitroSDK/include")
add_dependencies(platinum_arm9 platinum_shared_runtime)

add_library(platinum_boot OBJECT EXCLUDE_FROM_ALL "${gen4_entry}")
target_link_libraries(platinum_boot PRIVATE nitro_config)
add_dependencies(platinum_arm9 platinum_boot)

set(dwc_sources "${gen4_middleware_root}/lib/NitroDWC/src")
set(dwc_storage "${game_compile_dir}/providers/dwc_backup_storage.c")
set(dwc_wifi_id "${game_compile_dir}/providers/dwc_auth_wifi_id.c")
gen4_generate_source("${wireless_rules}" dwc-wifi-id "${dwc_sources}/dwc_auth_wifi_id.c" "${dwc_wifi_id}")
add_custom_command(OUTPUT "${dwc_storage}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" backup
        --input "${PLATINUM_DS_BUILD}/main.sbin" --game "${game_source}" --output "${dwc_storage}"
    DEPENDS "${wireless_tool}" "${gen4_common}/compiler/source_rules.py"
        "${PLATINUM_DS_BUILD}/main.sbin" "${game_source}/platinum.us/sbins_shared.sha1" VERBATIM)
ntr_library(platinum_dwc_backup
    "${dwc_storage}"
    "${dwc_sources}/dwc_bm.c"
    "${dwc_sources}/dwc_bm_init.c"
    "${dwc_wifi_id}"
    "${gen4_common}/firmware/dwc_nvram.c")
target_include_directories(platinum_dwc_backup PRIVATE "${gen4_common}/firmware")
target_compile_options(platinum_dwc_backup PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
add_dependencies(platinum_arm9 platinum_dwc_backup)

include("${game_compile_dir}/sources.cmake")
enable_language(ASM)

set(dwc_auth_codec "${game_compile_dir}/providers/dwc_auth_codec.c")
gen4_generate_source("${wireless_rules}" dwc-auth-codec "${dwc_sources}/net_common.c" "${dwc_auth_codec}")
get_target_property(nas_sdk_includes platinum_libdwcbase INCLUDE_DIRECTORIES)
platinum_middleware(dwc_auth_codec IMAGES nintendo_wfc INCLUDES ${nas_sdk_includes}
    SOURCES "${dwc_auth_codec}")

set(nd_host "${PROJECT_SOURCE_DIR}/wireless/download")

set(wfc_ssl_priority "${game_compile_dir}/providers/ssl_priority.c")
set(wfc_nas_time "${game_compile_dir}/providers/nas_time.c")
gen4_generate_source("${wireless_rules}" wfc-ssl-priority
    "${gen4_middleware_root}/lib/libCPS/src/cps_ssl_util.c" "${wfc_ssl_priority}")
gen4_generate_source("${wireless_rules}" wfc-nas-time "${dwc_sources}/auth_netcheck.c" "${wfc_nas_time}")
platinum_middleware(wfc_state IMAGES nintendo_wfc INCLUDES ${platinum_compile_includes}
    SOURCES "${wfc_ssl_priority}" "${wfc_nas_time}")

set(nas_dir "${game_compile_dir}/providers/nas")
set(nas_include "${nas_dir}/include")
set(nas_header "${nas_include}/dwc/auth_internal.h")
gen4_generate_source("${wireless_rules}" wfc-auth-internal
    "${gen4_middleware_root}/lib/include/dwc/auth_internal.h" "${nas_header}")
function(wfc_generate_members group directory overlay data assembly)
    set(sources)
    set(mode)
    foreach(member IN LISTS ARGN)
        string(REPLACE "_" "-" patch "${member}")
        set(output "${directory}/${member}.c")
        gen4_generate_source("${wireless_rules}" "${group}-${patch}" "${dwc_sources}/${member}.c" "${output}")
        list(APPEND sources "${output}")
    endforeach()
    if(group STREQUAL "nd")
        set(mode --download)
    endif()
    add_custom_command(OUTPUT "${data}"
        COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" auth ${mode}
            --assembly "${gen4_middleware_root}/lib/NitroDWC/asm/${assembly}"
            --checksums "${wireless_hashes}"
            --overlay "${overlay}" --output "${data}" --source ${sources}
        DEPENDS "${wireless_tool}" "${wireless_hashes}" "${overlay}" ${sources}
            "${gen4_common}/compiler/source_rules.py" "${gen4_assembly_script}"
            "${gen4_middleware_root}/lib/NitroDWC/asm/${assembly}" VERBATIM)
    set(${group}_members ${sources} "${data}" PARENT_SCOPE)
endfunction()

set(nas_overlay "${PLATINUM_DS_BUILD}/nintendo_wfc.sbin")
wfc_generate_members(wfc "${nas_dir}" "${nas_overlay}" "${nas_dir}/strings.c" dwc_lib_data.s
    auth_client auth_http auth_request auth_netcheck)
set(wfc_host "${PROJECT_SOURCE_DIR}/wireless")
platinum_middleware(libdwcauth IMAGES nintendo_wfc INCLUDES "${wfc_host}" "${nas_include}"
    "${gen4_common}" ${nas_sdk_includes}
        "${game_source}/lib/crypto/include"
    DEFINITIONS LINK_PPWLOBBY SDK_FINALROM DWCi_Base64Encode=DWC_Auth_Base64Encode
        DWCi_Base64Decode=DWC_Auth_Base64Decode
    SOURCES "${nas_header}" ${wfc_members} "${wfc_host}/access.c")
target_compile_options(platinum_libdwcauth PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
target_link_libraries(platinum_libdwcauth PRIVATE platinum_libdwcbase platinum_libsoc
    platinum_wfc_state platinum_dwc_backup platinum_dwc_auth_codec platinum_libcrypto_static platinum_shared_runtime)

set(wds_data "${game_compile_dir}/providers/wds_key.c")
add_custom_command(OUTPUT "${wds_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" auth --wds
        --checksums "${wireless_hashes}"
        --overlay "${nas_overlay}" --output "${wds_data}"
    DEPENDS "${wireless_tool}" "${gen4_common}/compiler/source_rules.py"
        "${wireless_hashes}" "${nas_overlay}" VERBATIM)
target_sources(platinum_libdwcauth PRIVATE "${wds_data}")

set(nd_dir "${game_compile_dir}/providers/download")
set(nd_include "${nd_dir}/include")
set(nd_header "${nd_include}/dwc/http_socket_internal.h")
gen4_generate_source("${wireless_rules}" nd-http-socket-internal
    "${gen4_middleware_root}/lib/include/dwc/http_socket_internal.h" "${nd_header}")
wfc_generate_members(nd "${nd_dir}" "${PLATINUM_DS_BUILD}/http.sbin" "${nd_dir}/data.c" http_data.s
    http_engine_init http_engine_request http_socket_queue http_socket_request http_socket_worker)
platinum_middleware(libdwcnd IMAGES http INCLUDES "${nd_host}" "${gen4_common}/runtime" "${nd_include}" "${gen4_common}/wireless"
    "${wfc_host}" ${nas_sdk_includes}
    SOURCES "${nd_header}" ${nd_members} "${nd_host}/platinum_nd.c")
target_compile_options(platinum_libdwcnd PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
target_link_libraries(platinum_libdwcnd PRIVATE platinum_libsoc platinum_dwc_backup platinum_wfc_state)


# The matching Platinum map identifies the SDK members owned by wfc_settings.
set(mb_sdk "${platinum_ds_nitro_sdk}/libraries/mb")
set(mb_output "${game_compile_dir}/providers/mb")
set(mb_map "${PLATINUM_DS_BUILD}/main.nef.xMAP")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${mb_map}")
file(STRINGS "${mb_map}" mb_map_lines REGEX "\\(libmb\\.a src_mb_[a-z_]+")
string(REGEX MATCHALL "src_mb_[a-z_]+" mb_members "${mb_map_lines}")
list(REMOVE_DUPLICATES mb_members)
set(mb_sources)
foreach(member IN LISTS mb_members)
    string(REGEX REPLACE "^src_" "" name "${member}")
    set(input "${mb_sdk}/src/${name}.c")
    if(name MATCHES "^mb_(fileinfo|gameinfo|parent|wm_base)$")
        string(REPLACE "_" "-" patch "${name}")
        set(output "${mb_output}/${name}.c")
        gen4_generate_source("${wireless_rules}" "${patch}" "${input}" "${output}")
        list(APPEND mb_sources "${output}")
    else()
        list(APPEND mb_sources "${input}")
    endif()
endforeach()
foreach(name IN ITEMS mb_task mb_rom_header)
    string(REPLACE "_" "-" patch "${name}")
    set(output "${mb_output}/include/${name}.h")
    gen4_generate_source("${wireless_rules}" "${patch}" "${mb_sdk}/include/${name}.h" "${output}")
    list(APPEND mb_sources "${output}")
endforeach()
# Redirect private SDK include lookups beside their original declarations.
set(mb_vfs "${mb_output}/includes.json")
file(GENERATE OUTPUT "${mb_vfs}" CONTENT
    "{\"version\":0,\"use-external-names\":false,\"roots\":[{\"type\":\"file\",\"name\":\"${mb_sdk}/include/mb_task.h\",\"external-contents\":\"${mb_output}/include/mb_task.h\"},{\"type\":\"file\",\"name\":\"${mb_sdk}/include/mb_rom_header.h\",\"external-contents\":\"${mb_output}/include/mb_rom_header.h\"}]}")
platinum_middleware(libmb IMAGES wfc_settings INCLUDES "${mb_sdk}/include" SOURCES ${mb_sources})
target_compile_options(platinum_libmb PRIVATE -ivfsoverlay "${mb_vfs}"
    "-idirafter${platinum_ds_nitro_sdk}/include")
if(NOT WIN32)
    target_link_libraries(platinum_libmb PRIVATE platinum_shared_runtime nitro_sdk)
else()
    target_compile_definitions(platinum_libmb PRIVATE PLATINUM_WFC_PARENT_ONLY)
endif()

set(wfc_setup_host "${PROJECT_SOURCE_DIR}/wireless/setup")
set(wfc_setup_data "${game_compile_dir}/providers/wfc_setup/data.s")
set(wfc_setup_overlay "${PLATINUM_DS_BUILD}/wfc_settings.sbin")
set(wfc_setup_elf "${PLATINUM_DS_BUILD}/main.nef")
file(GLOB wfc_setup_data_inputs CONFIGURE_DEPENDS "${gen4_middleware_root}/lib/NitroDWC/asm/wifi_setup*.s")
if(WIN32)
    set(wfc_data_format --object-format coff)
endif()
add_custom_command(OUTPUT "${wfc_setup_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" setup
        --root "${gen4_middleware_root}" --checksums "${wireless_hashes}"
        --overlay "${wfc_setup_overlay}" --elf "${wfc_setup_elf}"
        --readelf "${game_llvm_tools}/llvm-readelf" --output "${wfc_setup_data}" ${wfc_data_format}
    DEPENDS "${wireless_tool}" "${wireless_hashes}" "${wfc_setup_overlay}" "${wfc_setup_elf}"
        "${gen4_common}/compiler/source_rules.py"
        "${gen4_assembly_script}"
        "${gen4_middleware_root}/asm/wifi_setup_data.s" ${wfc_setup_data_inputs} VERBATIM)
platinum_middleware(wfc_setup_archive IMAGES wfc_settings
    SOURCES "${wfc_setup_host}/settings.c" "${wfc_setup_data}")
if(NOT WIN32)
    target_link_libraries(platinum_wfc_setup_archive PRIVATE nitro_sdk)
endif()

set(wfc_setup_source_dir "${game_compile_dir}/providers/wfc_setup")
set(wfc_setup_manifest "${gen4_middleware_root}/main.lsf")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${wfc_setup_manifest}")
file(READ "${wfc_setup_manifest}" wfc_setup_manifest_text)
string(REGEX MATCH "Overlay OVY_13[ \t\r\n]+\\{[^}]+\\}" wfc_setup_manifest_text "${wfc_setup_manifest_text}")
string(REGEX MATCHALL "Object src/wifi_setup/[A-Za-z0-9_]+\\.o" wfc_setup_members "${wfc_setup_manifest_text}")
if(NOT wfc_setup_members)
    message(FATAL_ERROR "No Wi-Fi settings C members found in the pinned HeartGold overlay 13")
endif()

function(wfc_windows_format relative input output)
    set(adapter "${gen4_root}/gen4/build/windows.py")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --relative "${relative}"
            --input "${input}" --output "${output}"
        DEPENDS "${adapter}" "${input}" VERBATIM)
endfunction()

function(wfc_setup_adapt relative)
    set(source "${gen4_middleware_root}/${relative}")
    set(output "${wfc_setup_source_dir}/${relative}")
    set(compile_source "${output}")
    set(windows_format "^src/wifi_setup/wifi_setup_(screens|settings|error_screen)\\.c$")
    if(WIN32 AND relative MATCHES "${windows_format}")
        set(output "${wfc_setup_source_dir}/reference/${relative}")
    endif()
    if(ARGC GREATER 1)
        gen4_generate_source("${wireless_rules}" "${ARGV1}" "${source}" "${output}")
    else()
        gen4_middleware_source("${relative}" "${output}")
    endif()
    if(NOT compile_source STREQUAL output)
        wfc_windows_format("${relative}" "${output}" "${compile_source}")
    endif()
    set(wfc_setup_sources ${wfc_setup_sources} "${compile_source}" PARENT_SCOPE)
endfunction()

set(wfc_setup_sources)
set(wfc_setup_adapted_members wifi_setup_app wifi_setup_address_entry wifi_setup_connection_menu
    wifi_setup_connect wifi_setup_link wifi_setup_local_wireless wifi_setup_platform wifi_setup_protocol
    wifi_setup_screens wifi_setup_session wifi_setup_settings wifi_setup_share wifi_setup_state
    wifi_setup_ui_parts wifi_setup_ui_system)
foreach(member IN LISTS wfc_setup_members)
    string(REGEX REPLACE "^Object src/wifi_setup/(.*)\\.o$" "\\1" name "${member}")
    set(relative "src/wifi_setup/${name}.c")
    if(name STREQUAL "wifi_setup")
        wfc_setup_adapt("${relative}" wifi-setup-aoss)
    elseif(name IN_LIST wfc_setup_adapted_members)
        string(REPLACE "_" "-" patch "${name}")
        wfc_setup_adapt("${relative}" "${patch}")
    elseif(WIN32 AND name STREQUAL "wifi_setup_error_screen")
        set(output "${wfc_setup_source_dir}/${relative}")
        wfc_windows_format("${relative}" "${gen4_middleware_root}/${relative}" "${output}")
        list(APPEND wfc_setup_sources "${output}")
    else()
        list(APPEND wfc_setup_sources "${gen4_middleware_root}/${relative}")
    endif()
endforeach()
wfc_setup_adapt(include/wifi_setup/wifi_setup_ui.h wifi-setup-ui-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup.h wifi-setup-state-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup_share.h wifi-setup-session-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup_internal.h wifi-setup-internal-header)
foreach(relative IN ITEMS include/wifi_setup/wifi_setup_connection_screens.h lib/include/nnsys/snd_internal.h
        lib/include/nnsys/snd_arc_internal.h lib/include/nnsys/snd_arc_strm_internal.h
        lib/include/nnsys/g2d/g2d_CellTransferManager.h)
    wfc_setup_adapt("${relative}")
endforeach()

# Keep the settings utility in its original overlay's provider chain.
set(settings_storage "${wfc_setup_source_dir}/include/settings_storage.inc")
gen4_dwc_storage("${gen4_middleware_root}" settings "${settings_storage}")
add_library(platinum_wfc_setup_sources STATIC EXCLUDE_FROM_ALL
    ${wfc_setup_sources} "${wm_header}" "${wfc_setup_host}/settings.c" "${settings_storage}")
if(WIN32)
    target_link_libraries(platinum_wfc_setup_sources PRIVATE nitro_config)
    target_compile_options(platinum_wfc_setup_sources PRIVATE -include "${pe_sections}")
else()
    target_link_libraries(platinum_wfc_setup_sources PRIVATE nitro_sdk platinum_wfc_setup_archive
        platinum_libmb platinum_libdwcauth)
    target_link_libraries(platinum_wfc_settings PRIVATE platinum_wfc_setup_sources)
endif()
target_compile_definitions(platinum_wfc_setup_sources PRIVATE HEARTGOLD ENGLISH HG_USE_ORIGINAL_WM
    OS_IE_HBLANK=OS_IE_H_BLANK OS_IE_VBLANK=OS_IE_V_BLANK)
target_include_directories(platinum_wfc_setup_sources PRIVATE
    "${ntr_source}/include" "${PROJECT_BINARY_DIR}/include" "${wm_include}" "${wfc_setup_host}"
    "${wfc_setup_source_dir}/include" "${wfc_setup_source_dir}/lib/include"
    "${gen4_common}" "${gen4_middleware_root}/include"
    "${gen4_middleware_root}/lib/include" "${gen4_middleware_root}/lib/NitroSDK/include"
    "${gen4_middleware_root}/include/library")
target_compile_options(platinum_wfc_setup_sources PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types)
set_target_properties(platinum_wfc_setup_sources PROPERTIES
    ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/middleware")
add_dependencies(platinum_arm9 platinum_wfc_setup_sources)


if(WIN32)
    target_include_directories(platinum_libsoc PRIVATE "${gen4_common}/runtime")
    return()
endif()

gen4_network(platinum_libsoc platinum)
target_include_directories(platinum_libsoc PRIVATE "${nd_host}" "${gen4_common}/runtime")

set(arm7_dir "${game_compile_dir}/arm7-wireless")
set(arm7_inputs "${PROJECT_SOURCE_DIR}/wireless/wireless.py"
    "${gen4_common}/compiler/source_rules.py" "${PLATINUM_DS_BUILD}/compile_commands.json"
    "${PLATINUM_DS_BUILD}/meson-info/meson-info.json"
    "${game_source}/platinum.us/sbins_arm7.sha1")
file(STRINGS "${game_source}/platinum.us/sbins_arm7.sha1" arm7_checksum)
string(REGEX REPLACE "^[0-9a-f]+ \\*" "" arm7_image "${arm7_checksum}")
add_custom_command(OUTPUT "${arm7_dir}/inventory.json" "${arm7_dir}/wmsp_system.ll"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" arm7
        --game "${game_source}" --build "${PLATINUM_DS_BUILD}" --out "${arm7_dir}"
        --compiler "${game_llvm_tools}/clang"
    DEPENDS ${arm7_inputs} "${PLATINUM_DS_BUILD}/${arm7_image}" VERBATIM)
add_custom_command(OUTPUT "${arm7_dir}/channel.o"
    COMMAND guest32-lower "${arm7_dir}/wmsp_system.ll" "${arm7_dir}/channel.ll"
        --entry WMSP_GetAllowedChannel --prefix platinum_arm7_
    COMMAND "${game_llvm_tools}/clang" --target=arm64-apple-macosx14.0.0 -O2 -fPIC
        -c "${arm7_dir}/channel.ll" -o "${arm7_dir}/channel.o"
    DEPENDS guest32-lower "${arm7_dir}/wmsp_system.ll"
    BYPRODUCTS "${arm7_dir}/channel.ll" VERBATIM)
add_custom_target(platinum_arm7_wireless_ir DEPENDS "${arm7_dir}/inventory.json" "${arm7_dir}/channel.o")
add_dependencies(platinum_arm9 platinum_arm7_wireless_ir)

string(REGEX REPLACE "\\.sbin$" ".nef" arm7_nef "${arm7_image}")
set(wm_ack_tool "${PROJECT_SOURCE_DIR}/wireless/wireless.py")
set(wm_ack_abi "${arm7_dir}/wm_ack_abi.json")
set(wm_ack_native "${arm7_dir}/wm_ack_native.ll")
add_custom_command(OUTPUT "${wm_ack_abi}" "${wm_ack_native}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wm_ack_tool}" ack
        --readelf "${game_llvm_tools}/llvm-readelf" --nef "${PLATINUM_DS_BUILD}/${arm7_nef}"
        --image "${PLATINUM_DS_BUILD}/${arm7_image}" --abi "${wm_ack_abi}" --native "${wm_ack_native}"
    DEPENDS "${wm_ack_tool}" "${gen4_common}/compiler/source_rules.py"
        "${PLATINUM_DS_BUILD}/${arm7_nef}" "${PLATINUM_DS_BUILD}/${arm7_image}" VERBATIM)
set(wm_ack_object "${arm7_dir}/wm_ack.o")
add_custom_command(OUTPUT "${wm_ack_object}"
    COMMAND guest32-lower "${arm7_dir}/wmsp_system.ll" "${arm7_dir}/wm_ack.ll"
        --guest-externals --prefix platinum_arm7_ --abi "${wm_ack_abi}" --native-ir "${wm_ack_native}"
        --entry WMSP_GetBuffer4Callback2Wm9 --entry WMSP_ReturnResult2Wm9
    COMMAND "${game_llvm_tools}/clang" --target=arm64-apple-macosx14.0.0 -O2 -fPIC
        -c "${arm7_dir}/wm_ack.ll" -o "${wm_ack_object}"
    DEPENDS guest32-lower "${arm7_dir}/wmsp_system.ll" "${wm_ack_abi}" "${wm_ack_native}"
    BYPRODUCTS "${arm7_dir}/wm_ack.ll" VERBATIM)
