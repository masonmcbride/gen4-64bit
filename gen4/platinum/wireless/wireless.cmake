set(wireless_rules "${PROJECT_SOURCE_DIR}/wireless/sources.json")
set(wm_include "${game_compile_dir}/providers/include")
set(wm_header "${wm_include}/nitro/wm/wm_internal.h")
set(wireless_tool "${PROJECT_SOURCE_DIR}/wireless/wireless.py")
set(wireless_inputs "${wireless_tool}" "${PROJECT_SOURCE_DIR}/assets/cartridge.py" "${gen4_nitrofs}"
    ${gen4_source_tools} "${gen4_assembly_script}" "${gen4_guest_link}" "${gen4_nitro_wireless}")
set(wireless_hashes "${game_source}/platinum.us/sbins_shared.sha1")
gen4_middleware_source(lib/include/nitro/wm/wm_internal.h "${wm_header}")
ntr_library(platinum_shared_runtime "${wm_header}" "${gen4_middleware_root}/lib/NitroWiFi/src/stubsmd5.c")
target_link_libraries(platinum_shared_runtime PRIVATE ntr_dgt ntr_mi)
gen4_wireless(platinum_shared_runtime)
target_include_directories(platinum_shared_runtime PRIVATE "${wm_include}")
target_compile_definitions(platinum_shared_runtime PRIVATE HG_USE_ORIGINAL_WM)
target_compile_options(platinum_shared_runtime PRIVATE
    "-idirafter${gen4_middleware_root}/include/library"
    "-idirafter${gen4_middleware_root}/lib/NitroSDK/include")
add_dependencies(platinum_arm9 platinum_shared_runtime)

add_library(platinum_boot OBJECT EXCLUDE_FROM_ALL "${gen4_entry}")
target_compile_features(platinum_boot PRIVATE cxx_std_17)
target_link_libraries(platinum_boot PRIVATE nitro_config)
add_dependencies(platinum_arm9 platinum_boot)

set(dwc_sources "${gen4_middleware_root}/lib/NitroDWC/src")
set(dwc_tables "${gen4_middleware_root}/lib/NitroDWC/asm/dwc_bm_data.s")
set(dwc_storage "${game_compile_dir}/providers/dwc_backup_storage.c")
set(dwc_wifi_id "${game_compile_dir}/providers/dwc_auth_wifi_id.c")
gen4_generate_source("${wireless_rules}" dwc-wifi-id "${dwc_sources}/dwc_auth_wifi_id.c" "${dwc_wifi_id}")
add_custom_command(OUTPUT "${dwc_storage}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" backup
        --assembly "${dwc_tables}" --input "${PLATINUM_DS_BUILD}/main.sbin"
        --game "${game_source}" --output "${dwc_storage}"
    DEPENDS ${wireless_inputs} "${dwc_tables}" "${wireless_hashes}"
        "${PLATINUM_DS_BUILD}/main.sbin" "${PLATINUM_DS_BUILD}/main.nef.xMAP" VERBATIM)
ntr_library(platinum_dwc_backup
    "${dwc_storage}"
    "${dwc_sources}/dwc_bm.c"
    "${dwc_sources}/dwc_bm_init.c"
    "${dwc_wifi_id}")
gen4_dwc_nvram(platinum_dwc_backup)
target_include_directories(platinum_dwc_backup PRIVATE "${gen4_common}/firmware")
target_compile_options(platinum_dwc_backup PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
add_dependencies(platinum_arm9 platinum_dwc_backup)

include("${game_plan}/sources.cmake")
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
ntr_generate(wfc-auth-internal
    "${gen4_middleware_root}/lib/include/dwc/auth_internal.h" "${nas_header}")
function(wfc_generate_members group overlay data assembly state)
    get_filename_component(directory "${data}" DIRECTORY)
    set(inputs)
    set(outputs)
    foreach(member IN LISTS ARGN)
        list(APPEND inputs "${dwc_sources}/${member}.c")
        list(APPEND outputs "${directory}/${member}.c")
    endforeach()
    set(mode)
    if(group STREQUAL "nd")
        set(mode --download)
    endif()
    set(asm_dir "${gen4_middleware_root}/lib/NitroDWC/asm")
    add_custom_command(OUTPUT "${data}" ${outputs}
        COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" auth ${mode}
            --assembly "${asm_dir}/${assembly}" --state "${asm_dir}/${state}"
            --checksums "${wireless_hashes}" --overlay "${overlay}" --output "${data}" --source ${inputs}
        DEPENDS ${wireless_inputs} "${wireless_hashes}" "${wireless_rules}" "${overlay}" ${inputs}
            ${gen4_middleware_tools}
            "${asm_dir}/${assembly}" "${asm_dir}/${state}" VERBATIM)
    set(${group}_members ${outputs} "${data}" PARENT_SCOPE)
endfunction()

set(nas_overlay "${PLATINUM_DS_BUILD}/nintendo_wfc.sbin")
wfc_generate_members(wfc "${nas_overlay}" "${nas_dir}/strings.c" dwc_lib_data.s dwc_lib_rodata.s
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
    DEPENDS ${wireless_inputs}
        "${wireless_hashes}" "${nas_overlay}" VERBATIM)
target_sources(platinum_libdwcauth PRIVATE "${wds_data}")

set(nd_dir "${game_compile_dir}/providers/download")
set(nd_include "${nd_dir}/include")
set(nd_header "${nd_include}/dwc/http_socket_internal.h")
ntr_generate(nd-http-socket-internal
    "${gen4_middleware_root}/lib/include/dwc/http_socket_internal.h" "${nd_header}")
wfc_generate_members(nd "${PLATINUM_DS_BUILD}/http.sbin" "${nd_dir}/data.c" http_data.s http_socket_bss.s
    http_engine_init http_engine_request http_socket_queue http_socket_request http_socket_worker)
platinum_middleware(libdwcnd IMAGES http INCLUDES "${nd_host}" "${gen4_common}/runtime" "${nd_include}" "${gen4_common}/wireless"
    "${wfc_host}" ${nas_sdk_includes}
    SOURCES "${nd_header}" ${nd_members} "${nd_host}/platinum_nd.c")
target_compile_options(platinum_libdwcnd PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
target_link_libraries(platinum_libdwcnd PRIVATE platinum_libsoc platinum_dwc_backup platinum_wfc_state)


# Use each archive's original members in link order. The catalogue identifies
# precisely which sources and private headers require ABI changes.
function(platinum_wireless_members group root)
    set(directory "${game_compile_dir}/providers/${group}")
    set(sources)
    foreach(relative IN LISTS ${group}_members)
        set(input "${root}/${relative}")
        set(output "${directory}/${relative}")
        set(rule "")
        set(catalogue "")
        if("${group}/${relative}" IN_LIST wireless_adaptations)
            set(rule "${group}/${relative}")
            set(catalogue "${wireless_rules}")
        endif()
        if(WIN32 AND relative IN_LIST windows_wifi)
            set(rule "windows-wifi:${rule}")
        endif()
        if(rule)
            gen4_source_job(sdk "${catalogue}" "${rule}" "${input}" "${output}")
        elseif(relative MATCHES "[.]h$")
            gen4_middleware_source("${relative}" "${output}")
        else()
            set(output "${input}")
        endif()
        list(APPEND sources "${output}")
    endforeach()
    set(${group}_sources ${sources} PARENT_SCOPE)
endfunction()

set_property(DIRECTORY APPEND PROPERTY GEN4_SDK_INPUTS "${platinum_ds_nitro_sdk}")
set(mb_sdk "${platinum_ds_nitro_sdk}/libraries/mb")
set(mb_output "${game_compile_dir}/providers/mb")
platinum_wireless_members(mb "${mb_sdk}")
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
set(wfc_data_command "${Python3_EXECUTABLE}" -B "${wireless_tool}" setup
    --root "${gen4_middleware_root}" --checksums "${wireless_hashes}"
    --overlay "${wfc_setup_overlay}" --elf "${wfc_setup_elf}"
    --readelf "${game_llvm_tools}/llvm-readelf" --output "${wfc_setup_data}")
if(WIN32)
    list(APPEND wfc_data_command --object-format coff)
endif()
add_custom_command(OUTPUT "${wfc_setup_data}"
    COMMAND ${wfc_data_command}
    DEPENDS ${wireless_inputs} "${wireless_hashes}" "${wfc_setup_overlay}" "${wfc_setup_elf}"
        "${gen4_middleware_root}/asm/wifi_setup_data.s" ${wfc_setup_data_inputs} VERBATIM)
platinum_middleware(wfc_setup_archive IMAGES wfc_settings
    SOURCES "${wfc_setup_host}/settings.c" "${wfc_setup_data}")
if(NOT WIN32)
    target_link_libraries(platinum_wfc_setup_archive PRIVATE nitro_sdk)
    set_property(SOURCE "${wfc_setup_data}" APPEND PROPERTY OBJECT_DEPENDS "${gen4_overlay_tool}")
    add_custom_command(TARGET platinum_wfc_setup_archive POST_BUILD
        COMMAND ${wfc_data_command} --validate "$<FILTER:$<TARGET_OBJECTS:platinum_wfc_setup_archive>,INCLUDE,/data[.]s[.]o$>"
        VERBATIM)
endif()

set(wfc_setup_source_dir "${game_compile_dir}/providers/wfc_setup")
list(APPEND wfc_setup_members include/wifi_setup/wifi_setup_connection_screens.h
    lib/include/nnsys/snd_internal.h lib/include/nnsys/snd_arc_internal.h
    lib/include/nnsys/snd_arc_strm_internal.h lib/include/nnsys/g2d/g2d_CellTransferManager.h)
platinum_wireless_members(wfc_setup "${gen4_middleware_root}")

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
set(arm7_layouts "${arm7_dir}/arm32-layouts.json")
gen4_arm7_wireless("${arm7_dir}" inventory.json arm7.d
    DRIVER "${wireless_tool}" TASK arm7 BUILD "${PLATINUM_DS_BUILD}" MEMBERS ${arm7_members}
    OPTIONS --compiler "${game_llvm_tools}/clang"
    OUTPUTS wmsp_system.ll arm32-layouts.json
    BYPRODUCTS layout-commands.json
    INPUTS "${PROJECT_SOURCE_DIR}/assets/cartridge.py" "${gen4_nitrofs}" "${game_source}/platinum.us/sbins_arm7.sha1"
        "${PLATINUM_DS_BUILD}/compile_commands.json" "${PLATINUM_DS_BUILD}/meson-info/meson-info.json"
        "${PLATINUM_DS_BUILD}/${arm7_image}")
gen4_lower_guest("${arm7_dir}/wmsp_system.ll" "${arm7_dir}/channel.ll"
    PREFIX platinum_arm7_ OBJECT "${arm7_dir}/channel.o" PIC ENTRIES WMSP_GetAllowedChannel)
add_custom_target(platinum_arm7_wireless_ir DEPENDS "${arm7_dir}/inventory.json" "${arm7_dir}/channel.o")
add_dependencies(platinum_arm9 platinum_arm7_wireless_ir)

string(REGEX REPLACE "\\.sbin$" ".nef" arm7_nef "${arm7_image}")
set(wm_ack_abi "${arm7_dir}/wm_ack_abi.json")
set(wm_ack_native "${arm7_dir}/wm_ack_native.ll")
add_custom_command(OUTPUT "${wm_ack_abi}" "${wm_ack_native}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wireless_tool}" ack --layouts "${arm7_layouts}"
        --readelf "${game_llvm_tools}/llvm-readelf" --nef "${PLATINUM_DS_BUILD}/${arm7_nef}"
        --image "${PLATINUM_DS_BUILD}/${arm7_image}" --abi "${wm_ack_abi}" --native "${wm_ack_native}"
    DEPENDS ${wireless_inputs} "${gen4_nitro_wireless}" "${arm7_layouts}" "${game_llvm_tools}/llvm-readelf"
        "${PLATINUM_DS_BUILD}/${arm7_nef}" "${PLATINUM_DS_BUILD}/${arm7_image}" VERBATIM)
set(wm_ack_object "${arm7_dir}/wm_ack.o")
gen4_lower_guest("${arm7_dir}/wmsp_system.ll" "${arm7_dir}/wm_ack.ll"
    PREFIX platinum_arm7_ OBJECT "${wm_ack_object}" PIC EXTERNALS
    ABI "${wm_ack_abi}" NATIVE "${wm_ack_native}"
    ENTRIES WMSP_GetBuffer4Callback2Wm9 WMSP_ReturnResult2Wm9)
