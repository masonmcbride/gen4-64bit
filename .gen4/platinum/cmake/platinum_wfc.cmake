enable_language(ASM)
add_executable(test_platinum_wm_data_sharing tests/test_platinum_wm_data_sharing.c "${hg_wm_header}")
target_include_directories(test_platinum_wm_data_sharing PRIVATE "${hg_wm_include}")
target_compile_definitions(test_platinum_wm_data_sharing PRIVATE HG_USE_ORIGINAL_WM)
target_compile_options(test_platinum_wm_data_sharing PRIVATE -UNDEBUG
    "-idirafter${heartgold_original}/lib/NitroSDK/include")
target_link_libraries(test_platinum_wm_data_sharing PRIVATE platinum_shared_runtime nitro_sdk)
add_test(NAME platinum_wm_data_sharing COMMAND test_platinum_wm_data_sharing)

include(cmake/platinum_wfc_setup.cmake)

add_executable(test_platinum_wfc_archive tests/test_platinum_wfc_archive.c)
target_include_directories(test_platinum_wfc_archive PRIVATE "${wfc_setup_host}")
target_compile_options(test_platinum_wfc_archive PRIVATE -UNDEBUG
    "-idirafter${platinum_ds_nitro_sdk}/include")
target_link_libraries(test_platinum_wfc_archive PRIVATE
    platinum_wfc_setup_sources platinum_libnnsfnd platinum_shared_runtime overlay_native nitro_sdk)
add_test(NAME platinum_wfc_archive COMMAND test_platinum_wfc_archive
    "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds"
    "${PLATINUM_DS_BUILD}/res/prebuilt/dwc/utility.bin")
set_tests_properties(platinum_wfc_archive PROPERTIES TIMEOUT 20)

include(cmake/platinum_wfc_sources.cmake)

find_library(SECURITY Security REQUIRED)
set(nd_transport "${game_compile_dir}/providers/native_http.mm")
ntr_generate(heartgold-nd-native-http "${hg_wireless}/native_http.mm" "${nd_transport}")
target_sources(platinum_libsoc PRIVATE "${nd_transport}" "${hg_wireless}/native_http_trust.mm")
target_include_directories(platinum_libsoc PRIVATE "${nd_host}")
target_compile_options(platinum_libsoc PRIVATE $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>)
target_link_libraries(platinum_libsoc PRIVATE "${FOUNDATION}" "${SECURITY}")

add_executable(test_platinum_wfc_wds tests/test_platinum_wfc_wds.c)
target_include_directories(test_platinum_wfc_wds PRIVATE "${wds_host}" ${nas_sdk_includes}
    "${game_source}/lib/crypto/include")
target_compile_options(test_platinum_wfc_wds PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_wfc_wds PRIVATE platinum_libdwcac_wds nitro_sdk)
add_test(NAME platinum_wfc_wds COMMAND test_platinum_wfc_wds)

add_executable(test_platinum_wfc_download tests/test_platinum_wfc_download.c)
target_include_directories(test_platinum_wfc_download PRIVATE ${nas_sdk_includes})
target_compile_options(test_platinum_wfc_download PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_wfc_download PRIVATE platinum_libdwcnd nitro_sdk)
add_test(NAME platinum_wfc_download COMMAND test_platinum_wfc_download)
set_tests_properties(platinum_wfc_download PROPERTIES TIMEOUT 20)

add_executable(test_platinum_wfc_auth tests/test_platinum_wfc_auth.c)
target_include_directories(test_platinum_wfc_auth PRIVATE "${hg_wireless}" "${nas_include}" ${nas_sdk_includes})
target_compile_options(test_platinum_wfc_auth PRIVATE -UNDEBUG "-idirafter${heartgold_original}/lib/include")
target_link_libraries(test_platinum_wfc_auth PRIVATE platinum_libdwcauth nitro_sdk)
add_test(NAME platinum_wfc_auth COMMAND test_platinum_wfc_auth)
set_tests_properties(platinum_wfc_auth PROPERTIES TIMEOUT 20)

set(wfc_http_test "${game_compile_dir}/providers/test_native_http.c")
ntr_generate(heartgold-wfc-http-test "${heartgold_reference}/tests/test_native_http.c" "${wfc_http_test}")
add_executable(test_platinum_wfc_http "${wfc_http_test}")
target_include_directories(test_platinum_wfc_http PRIVATE "${hg_wireless}" "${heartgold_reference}/tests")
target_compile_options(test_platinum_wfc_http PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_wfc_http PRIVATE platinum_libsoc)
add_test(NAME platinum_wfc_http COMMAND test_platinum_wfc_http)
set_tests_properties(platinum_wfc_http PROPERTIES TIMEOUT 20)

add_executable(test_platinum_wfc_state tests/test_platinum_wfc_state.c)
target_include_directories(test_platinum_wfc_state PRIVATE ${platinum_compile_includes})
target_compile_options(test_platinum_wfc_state PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_wfc_state PRIVATE platinum_wfc_state nitro_sdk)
add_test(NAME platinum_wfc_state COMMAND test_platinum_wfc_state)

set(arm7_dir "${game_compile_dir}/arm7-wireless")
set(arm7_inputs "${PROJECT_SOURCE_DIR}/cmake/prepare_arm7_wireless.py"
    "${gen4_shared}/cmake/native_sources.py" "${PLATINUM_DS_BUILD}/compile_commands.json"
    "${PLATINUM_DS_BUILD}/meson-info/meson-info.json"
    "${game_source}/platinum.us/sbins_arm7.sha1")
file(STRINGS "${game_source}/platinum.us/sbins_arm7.sha1" arm7_checksum)
string(REGEX REPLACE "^[0-9a-f]+ \\*" "" arm7_image "${arm7_checksum}")
add_custom_command(OUTPUT "${arm7_dir}/inventory.json" "${arm7_dir}/wmsp_system.ll"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/prepare_arm7_wireless.py"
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

add_library(platinum_arm7_wm_ack STATIC hardware_drivers/wireless/arm7/wm_ack.c)
target_link_libraries(platinum_arm7_wm_ack PUBLIC guest32)
target_link_libraries(platinum_shared_runtime PRIVATE platinum_arm7_wm_ack)
set_target_properties(platinum_arm7_wm_ack PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${PROJECT_BINARY_DIR}/libntr")

string(REGEX REPLACE "\\.sbin$" ".nef" arm7_nef "${arm7_image}")
set(wm_ack_tool "${PROJECT_SOURCE_DIR}/cmake/prepare_arm7_wm_ack.py")
set(wm_ack_abi "${arm7_dir}/wm_ack_abi.json")
set(wm_ack_native "${arm7_dir}/wm_ack_native.ll")
add_custom_command(OUTPUT "${wm_ack_abi}" "${wm_ack_native}"
    COMMAND "${Python3_EXECUTABLE}" -B "${wm_ack_tool}"
        --readelf "${game_llvm_tools}/llvm-readelf" --nef "${PLATINUM_DS_BUILD}/${arm7_nef}"
        --image "${PLATINUM_DS_BUILD}/${arm7_image}" --abi "${wm_ack_abi}" --native "${wm_ack_native}"
    DEPENDS "${wm_ack_tool}" "${gen4_shared}/cmake/native_sources.py"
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

add_executable(test_platinum_arm7_wm_ack tests/test_platinum_arm7_wm_ack.c "${wm_ack_object}")
target_compile_options(test_platinum_arm7_wm_ack PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_arm7_wm_ack PRIVATE platinum_arm7_wm_ack)
add_test(NAME platinum_arm7_wm_ack COMMAND test_platinum_arm7_wm_ack)
