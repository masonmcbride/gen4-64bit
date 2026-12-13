# Reuse the shared runtime providers selected by the native reference.
set(HEARTGOLD_SILICON_SOURCE "${PROJECT_SOURCE_DIR}/../heartgold" CACHE PATH
    "Read-only HeartGold Silicon reference checkout")
file(REAL_PATH "${HEARTGOLD_SILICON_SOURCE}" heartgold_reference)
set(heartgold_original "${heartgold_reference}/upstream/pokeheartgold")
# Both games use the root lock; copied HeartGold adaptations are local project sources.
# The workspace dependency check already validates the clean original engine pin.

set(hg_wireless "${gen4_shared}/wireless")
set(hg_nitro_sources "${heartgold_original}/lib/NitroSDK/src")
set(hg_wm_include "${game_compile_dir}/providers/include")
set(hg_wm_header "${hg_wm_include}/nitro/wm/wm_internal.h")
set(hg_wm_original_header "${heartgold_original}/lib/include/nitro/wm/wm_internal.h")
set(hg_adapter "${heartgold_reference}/cmake/native_sources.py")
add_custom_command(OUTPUT "${hg_wm_header}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_adapter}" --kind native
        --root "${heartgold_original}" --input "${hg_wm_original_header}" --output "${hg_wm_header}"
    DEPENDS "${hg_adapter}" "${heartgold_reference}/cmake/data/catalogue.json.gz" "${hg_wm_original_header}"
    VERBATIM)
if(NOT WIN32)
set(native_hash1 "${game_compile_dir}/providers/dgt_hash1.c")
set(hash1_tool "${heartgold_reference}/cmake/native_data_ir.py")
set(hash1_data "${heartgold_original}/lib/asm/nitro_sdk_data.s")
add_custom_command(OUTPUT "${native_hash1}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hash1_tool}" --task native_hash1
        --source "${hg_nitro_sources}/dgt_hash.c" --asm "${hash1_data}" --output "${native_hash1}"
    DEPENDS "${hash1_tool}" "${hg_nitro_sources}/dgt_hash.c" "${hash1_data}" VERBATIM)
set(native_mi_clear "${game_compile_dir}/providers/mi_clear_fast.c")
set(original_mi "${hg_nitro_sources}/mi/mi_memory.c")
add_custom_command(OUTPUT "${native_mi_clear}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_adapter}" --kind native-mi-clear-fast
        --root "${heartgold_original}" --input "${original_mi}" --output "${native_mi_clear}"
    DEPENDS "${hg_adapter}" "${heartgold_reference}/cmake/data/catalogue.json.gz" "${original_mi}"
    VERBATIM)
endif()
ntr_library(platinum_shared_runtime
    ${native_hash1} ${native_mi_clear} "${hg_wm_header}"
    "${heartgold_original}/lib/NitroWiFi/src/stubsmd5.c"
    "${gen4_shared}/sdk/svc_crc16.c"
    "${ntr_source}/libraries/wm/src/wm_core_compat.c"
    "${hg_nitro_sources}/wm_requests.c"
    "${hg_nitro_sources}/wm_data_sharing.c"
    "${hg_nitro_sources}/wm_settings.c"
    "${hg_wireless}/wm_original_scalar_storage.c"
    "${hg_wireless}/wm_native_work_storage.c"
    "${hg_wireless}/wvr_native_adapted.c"
    "${hg_wireless}/wvr_native_state.c")
target_include_directories(platinum_shared_runtime PRIVATE "${hg_wm_include}")
target_compile_definitions(platinum_shared_runtime PRIVATE HG_USE_ORIGINAL_WM)
target_compile_options(platinum_shared_runtime PRIVATE
    "-idirafter${heartgold_original}/include/library"
    "-idirafter${heartgold_original}/lib/NitroSDK/include")
add_dependencies(platinum_arm9 platinum_shared_runtime)

add_library(platinum_boot OBJECT EXCLUDE_FROM_ALL hardware_drivers/boot/main.c hardware_drivers/boot/svc_sqrt.c)
target_link_libraries(platinum_boot PRIVATE nitro_config)
add_dependencies(platinum_arm9 platinum_boot)

set(hg_dwc_sources "${heartgold_original}/lib/NitroDWC/src")
set(dwc_storage "${game_compile_dir}/providers/dwc_backup_storage.c")
set(dwc_wifi_id "${game_compile_dir}/providers/dwc_auth_wifi_id.c")
ntr_generate(heartgold-dwc-wifi-id "${hg_dwc_sources}/dwc_auth_wifi_id.c" "${dwc_wifi_id}")
add_custom_command(OUTPUT "${dwc_storage}"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/prepare_dwc_backup.py"
        --input "${PLATINUM_DS_BUILD}/main.sbin" --game "${game_source}" --output "${dwc_storage}"
    DEPENDS "${PROJECT_SOURCE_DIR}/cmake/prepare_dwc_backup.py" "${gen4_shared}/cmake/native_sources.py"
        "${PLATINUM_DS_BUILD}/main.sbin" "${game_source}/platinum.us/sbins_shared.sha1" VERBATIM)
ntr_library(platinum_dwc_backup
    "${dwc_storage}"
    "${hg_dwc_sources}/dwc_bm.c"
    "${hg_dwc_sources}/dwc_bm_init.c"
    "${dwc_wifi_id}"
    "${gen4_shared}/firmware/dwc_nvram.c")
target_include_directories(platinum_dwc_backup PRIVATE "${gen4_shared}/firmware")
target_compile_options(platinum_dwc_backup PRIVATE "-idirafter${heartgold_original}/lib/include")
add_dependencies(platinum_arm9 platinum_dwc_backup)
