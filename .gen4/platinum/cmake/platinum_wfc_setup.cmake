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
        ntr_generate("platinum-${patch}" "${input}" "${output}")
        list(APPEND mb_sources "${output}")
    else()
        list(APPEND mb_sources "${input}")
    endif()
endforeach()
foreach(name IN ITEMS mb_task mb_rom_header)
    string(REPLACE "_" "-" patch "${name}")
    set(output "${mb_output}/include/${name}.h")
    ntr_generate("platinum-${patch}" "${mb_sdk}/include/${name}.h" "${output}")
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

set(wfc_setup_host "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/setup")
set(wfc_setup_data_tool "${PROJECT_SOURCE_DIR}/cmake/prepare_wfc_setup_data.py")
set(wfc_setup_data "${game_compile_dir}/providers/wfc_setup/data.s")
set(wfc_setup_overlay "${PLATINUM_DS_BUILD}/wfc_settings.sbin")
set(wfc_setup_elf "${PLATINUM_DS_BUILD}/main.nef")
set(wfc_checksums "${game_source}/platinum.us/sbins_shared.sha1")
file(GLOB wfc_setup_data_inputs CONFIGURE_DEPENDS "${heartgold_original}/lib/NitroDWC/asm/wifi_setup*.s")
if(WIN32)
    set(wfc_data_format --object-format coff)
endif()
add_custom_command(OUTPUT "${wfc_setup_data}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wfc_setup_data_tool}"
        --reference "${heartgold_reference}" --checksums "${wfc_checksums}"
        --overlay "${wfc_setup_overlay}" --elf "${wfc_setup_elf}"
        --readelf "${game_llvm_tools}/llvm-readelf" --output "${wfc_setup_data}" ${wfc_data_format}
    DEPENDS "${wfc_setup_data_tool}" "${wfc_checksums}" "${wfc_setup_overlay}" "${wfc_setup_elf}"
        "${gen4_shared}/cmake/native_sources.py"
        "${heartgold_reference}/cmake/native_data_ir.py"
        "${heartgold_original}/asm/wifi_setup_data.s" ${wfc_setup_data_inputs} VERBATIM)
platinum_middleware(wfc_setup_archive IMAGES wfc_settings
    SOURCES "${wfc_setup_host}/archive.c" "${wfc_setup_data}")
if(NOT WIN32)
    target_link_libraries(platinum_wfc_setup_archive PRIVATE nitro_sdk)
endif()

set(wfc_setup_source_dir "${game_compile_dir}/providers/wfc_setup")
set(wfc_setup_manifest "${heartgold_original}/main.lsf")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${wfc_setup_manifest}")
file(READ "${wfc_setup_manifest}" wfc_setup_manifest_text)
string(REGEX MATCH "Overlay OVY_13[ \t\r\n]+\\{[^}]+\\}" wfc_setup_manifest_text "${wfc_setup_manifest_text}")
string(REGEX MATCHALL "Object src/wifi_setup/[A-Za-z0-9_]+\\.o" wfc_setup_members "${wfc_setup_manifest_text}")
if(NOT wfc_setup_members)
    message(FATAL_ERROR "No Wi-Fi settings C members found in the pinned HeartGold overlay 13")
endif()

function(wfc_setup_adapt relative)
    set(source "${heartgold_original}/${relative}")
    set(output "${wfc_setup_source_dir}/${relative}")
    set(compile_source "${output}")
    set(windows_format "^src/wifi_setup/wifi_setup_(screens|settings|error_screen)\\.c$")
    if(WIN32 AND relative MATCHES "${windows_format}")
        set(output "${wfc_setup_source_dir}/reference/${relative}")
    endif()
    if(ARGC GREATER 1)
        ntr_generate("${ARGV1}" "${source}" "${output}")
    else()
        add_custom_command(OUTPUT "${output}"
            COMMAND "${Python3_EXECUTABLE}" -B "${hg_adapter}" --kind native
                --root "${heartgold_original}" --input "${source}" --output "${output}"
            DEPENDS "${source}" "${hg_adapter}" "${heartgold_reference}/cmake/data/catalogue.json.gz"
            VERBATIM)
    endif()
    if(NOT compile_source STREQUAL output)
        set(adapter "${heartgold_reference}/cmake/windows_compat.py")
        add_custom_command(OUTPUT "${compile_source}"
            COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --relative "${relative}"
                --input "${output}" --output "${compile_source}"
            DEPENDS "${adapter}" "${output}" VERBATIM)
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
        wfc_setup_adapt("${relative}" platinum-wifi-setup-aoss)
    elseif(name IN_LIST wfc_setup_adapted_members)
        string(REPLACE "_" "-" patch "${name}")
        wfc_setup_adapt("${relative}" "platinum-${patch}")
    elseif(WIN32 AND name STREQUAL "wifi_setup_error_screen")
        set(output "${wfc_setup_source_dir}/${relative}")
        set(adapter "${heartgold_reference}/cmake/windows_compat.py")
        add_custom_command(OUTPUT "${output}"
            COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --relative "${relative}"
                --input "${heartgold_original}/${relative}" --output "${output}"
            DEPENDS "${adapter}" "${heartgold_original}/${relative}" VERBATIM)
        list(APPEND wfc_setup_sources "${output}")
    else()
        list(APPEND wfc_setup_sources "${heartgold_original}/${relative}")
    endif()
endforeach()
wfc_setup_adapt(include/wifi_setup/wifi_setup_ui.h platinum-wifi-setup-ui-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup.h platinum-wifi-setup-state-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup_share.h platinum-wifi-setup-session-header)
wfc_setup_adapt(include/wifi_setup/wifi_setup_internal.h platinum-wifi-setup-internal-header)
foreach(relative IN ITEMS include/wifi_setup/wifi_setup_connection_screens.h lib/include/nnsys/snd_internal.h
        lib/include/nnsys/snd_arc_internal.h lib/include/nnsys/snd_arc_strm_internal.h
        lib/include/nnsys/g2d/g2d_CellTransferManager.h)
    wfc_setup_adapt("${relative}")
endforeach()

# Keep the settings utility in its original overlay's provider chain.
add_library(platinum_wfc_setup_sources STATIC EXCLUDE_FROM_ALL
    ${wfc_setup_sources} "${hg_wm_header}" "${wfc_setup_host}/entry.c"
    "${wfc_setup_host}/download_play.c" "${wfc_setup_host}/storage.c")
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
    "${ntr_source}/include" "${PROJECT_BINARY_DIR}/include" "${hg_wm_include}" "${wfc_setup_host}"
    "${wfc_setup_source_dir}/include" "${wfc_setup_source_dir}/lib/include"
    "${heartgold_reference}/hardware_drivers" "${heartgold_original}/include"
    "${heartgold_original}/lib/include" "${heartgold_original}/lib/NitroSDK/include"
    "${heartgold_original}/include/library")
target_compile_options(platinum_wfc_setup_sources PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types)
set_target_properties(platinum_wfc_setup_sources PROPERTIES
    ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/middleware")
add_dependencies(platinum_arm9 platinum_wfc_setup_sources)

