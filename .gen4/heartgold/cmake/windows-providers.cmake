# Original resident providers from heartgold.cmake and native_overlays.cmake.
set(runtime "${hg_host_source}/hardware_drivers/os")
add_library(heartgold_windows_runtime_data OBJECT
    "${runtime}/msl_assert_data.S"
    "${runtime}/middleware_version.S"
    "${hg_host_source}/hardware_drivers/audio/vct_native_bss.S")
add_library(heartgold_windows_runtime STATIC
    "${gen4_shared}/sdk/svc_crc16.c"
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
    "${hg_host_source}/hardware_drivers/graphics/native_spl_data.c"
    "${gen4_shared}/g2d/resource_native.c"
    "${gen4_shared}/g2d/nanr_decode.c")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${image_graph}" --task catalogue
    OUTPUT_VARIABLE hg_source_catalogue_json COMMAND_ERROR_IS_FATAL ANY)
string(JSON hg_cell_view GET "${hg_source_catalogue_json}" cell_view_template)
file(GENERATE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/native-sdk/cell_view.inc" CONTENT "${hg_cell_view}")
target_include_directories(heartgold_main PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/native-sdk")
set(character_map "${native_root}/text/hg_unicode_map.inc")
add_custom_command(OUTPUT "${character_map}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_host_source}/tools/unicode_map.py"
        --charmap "${game_source}/charmap.txt" --output "${character_map}"
    DEPENDS "${hg_host_source}/tools/unicode_map.py" "${game_source}/charmap.txt" VERBATIM)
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
