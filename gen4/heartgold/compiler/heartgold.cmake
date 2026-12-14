set(hg_compiler_dir "${CMAKE_CURRENT_LIST_DIR}")

macro(hg_platform)
# Original ARM7 loader and native hardware transport.
set(wvr_arm7_source "${PROJECT_BINARY_DIR}/native/wvr-arm7/wvr_arm7.c")
add_custom_command(OUTPUT "${wvr_arm7_source}"
    BYPRODUCTS "${PROJECT_BINARY_DIR}/native/wvr-arm7/wmsp_internal.h"
        "${PROJECT_BINARY_DIR}/native/wvr-arm7/wl_init_layout.h"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/native_data_ir.py" --task native_wvr_arm7
        "${game_source}/sub/lib/src/wvr_driver.c" "${wvr_arm7_source}"
    DEPENDS "${PROJECT_SOURCE_DIR}/compiler/native_data_ir.py" "${gen4_assembly_script}"
        "${game_source}/sub/lib/src/wvr_driver.c"
        "${game_source}/sub/include/wmsp_internal.h"
        "${game_source}/sub/include/wl_internal.h"
    VERBATIM)
target_sources(ntr_sim_state PRIVATE "${wvr_arm7_source}")
target_sources(ntr_sim_state PRIVATE
    "${PROJECT_SOURCE_DIR}/wireless/radio/virtual_radio.c"
    "${PROJECT_SOURCE_DIR}/wireless/radio/distribution_station.c"
    "${PROJECT_SOURCE_DIR}/wireless/radio/wifi_mac.c"
    "${PROJECT_SOURCE_DIR}/wireless/radio/wifi_guest32.c")

set_source_files_properties("${wvr_arm7_source}" PROPERTIES
    INCLUDE_DIRECTORIES "${PROJECT_SOURCE_DIR}/wireless")
add_executable(test_native_network "${hg_tests}/test_native_network.c")
target_link_libraries(test_native_network PRIVATE native_host)
target_compile_options(test_native_network PRIVATE -UNDEBUG)
gen4_check(network native_network COMMAND test_native_network)
set_tests_properties(native_network PROPERTIES TIMEOUT 15)
add_executable(test_native_wireless "${hg_tests}/test_native_wireless.c"
    "${gen4_common}/wireless/wvr.c")
target_include_directories(test_native_wireless PRIVATE "${PROJECT_SOURCE_DIR}/wireless")
target_link_libraries(test_native_wireless PRIVATE nitro_sdk)
target_compile_options(test_native_wireless PRIVATE -UNDEBUG)
gen4_check(network native_wireless COMMAND test_native_wireless)
set_tests_properties(native_wireless PROPERTIES TIMEOUT 15)
add_executable(test_native_http "${gen4_tests}/test_native_http.c")
target_link_libraries(test_native_http PRIVATE native_host)
target_compile_options(test_native_http PRIVATE -UNDEBUG)
gen4_check(network native_http COMMAND test_native_http)
add_executable(local_plaza_join_probe "${hg_tests}/local_plaza_join_probe.c")
target_link_libraries(local_plaza_join_probe PRIVATE native_host)
target_include_directories(local_plaza_join_probe PRIVATE "${PROJECT_SOURCE_DIR}/wireless")
gen4_check(network local_plaza_casesignal COMMAND local_plaza_join_probe --casesignal)
set_tests_properties(local_plaza_casesignal PROPERTIES
    ENVIRONMENT "HEARTGOLD_WFC_BACKEND=local;HEARTGOLD_NO_BROWSER=1")
set_tests_properties(native_http PROPERTIES TIMEOUT 20)

# Durable receive-side regressions. These do not establish live WM readiness.
foreach(radio_test IN ITEMS virtual_radio distribution_station wifi_mac)
    add_executable(test_${radio_test} "${hg_tests}/test_${radio_test}.c"
        wireless/radio/virtual_radio.c
        wireless/radio/distribution_station.c
        wireless/radio/wifi_mac.c
        wireless/radio/wifi_guest32.c)
    target_compile_options(test_${radio_test} PRIVATE -UNDEBUG
        -fsanitize=address,undefined -fno-sanitize-recover=all)
    target_link_options(test_${radio_test} PRIVATE -fsanitize=address,undefined)
    if(radio_test STREQUAL "virtual_radio")
        gen4_check(network ${radio_test} COMMAND test_${radio_test})
    else()
        set_property(TARGET test_${radio_test} PROPERTY EXCLUDE_FROM_ALL TRUE)
        add_dependencies(gen4_checks test_${radio_test})
        gen4_archive_check(${radio_test} beacons "$<TARGET_FILE:test_${radio_test}>"
            "${hg_distribution_fixtures}/beacons")
    endif()
    set_tests_properties(${radio_test} PROPERTIES
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 30)
endforeach()
gen4_archive_check(radio_distributions cards "${Python3_EXECUTABLE}" -B
    "${hg_tests}/test_radio_distribution.py" "${PROJECT_BINARY_DIR}")

endmacro()

if(NOT HG_GAME_SOURCES)
    return()
endif()
# main.lsf owns ARM9 source/image membership. SDK code is supplied by libntr;
# overlays and ARM assembly are inventoried, never silently merged into main.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${game_source}/main.lsf"
    "${game_source}/global.inc" "${game_source}/heartgold.us/main.sha1"
    "${game_source}/soulsilver.us/main.sha1")
set(hg_image_graph_script "${hg_compiler_dir}/native_image_graph.py")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_image_graph_script}"
    "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${hg_image_graph_script}"
    --game "${game_source}" --out "${PROJECT_BINARY_DIR}/native-graph"
    COMMAND_ERROR_IS_FATAL ANY)
include("${PROJECT_BINARY_DIR}/native-graph/sources.cmake")

set(native_binary "${PROJECT_BINARY_DIR}")
set(native_root "${native_binary}/native")
set(hg_host_source "${PROJECT_SOURCE_DIR}")
include("${hg_compiler_dir}/native_generation.cmake")

execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${native_script}" --list-main-sources
    OUTPUT_VARIABLE native_sources OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
foreach(relative IN LISTS native_sources)
    set(output "${native_root}/${relative}")
    list(FIND game_sources "${game_source}/${relative}" index)
    if(index EQUAL -1)
        message(FATAL_ERROR "Adapted source missing from main.lsf: ${relative}")
    endif()
    native_generate(native "${game_source}/${relative}" "${output}")
    list(REMOVE_AT game_sources ${index})
    list(APPEND game_sources "${output}")
endforeach()

include("${hg_compiler_dir}/native_headers.cmake")

# Exercise the same approved heap-common storage/layout adaptation as the game.
# The allocator remains original; build the registered CTest executable normally.
set_property(TARGET test_heap PROPERTY SOURCES
    "${hg_tests}/test_heap.c"
    "${native_root}/lib/NitroSystem/src/fnd_expheap.c"
    "${native_root}/lib/NitroSystem/src/fnd_heapcommon.c"
    "${game_source}/lib/NitroSystem/src/fnd_list.c")

set(hg_native_overlay_header "${PROJECT_BINARY_DIR}/native/heartgold_overlay_ids.h")
include("${PROJECT_SOURCE_DIR}/overlays/overlay_ids.cmake")

set(msl_runtime)
foreach(relative IN ITEMS lib/MSL_C/src/msl_strtoul.c lib/MSL_C/src/msl_strtoul_core.c
        lib/MSL_C/src/msl_scanf_string_read.c lib/MSL_C/src/msl_qsort.c
        lib/MSL_C/asm/MSL_Common_ctype.s)
    string(REGEX REPLACE "\\.s$" ".c" native_relative "${relative}")
    set(output "${native_root}/${native_relative}")
    native_generate(coordinated-msl "${game_source}/${relative}" "${output}")
    list(APPEND msl_runtime "${output}")
endforeach()
set(native_hash1 "${native_root}/lib/NitroSDK/src/dgt_hash1.c")
gen4_middleware_source(lib/NitroSDK/src/dgt_hash.c "${native_hash1}")
native_generate(native "${game_source}/lib/src/nitrocrypto_rc4_fast.c"
    "${native_root}/lib/src/nitrocrypto_rc4_fast.c")
add_library(heartgold_runtime STATIC ${msl_runtime}
    "${native_hash1}"
    "${game_source}/lib/NitroWiFi/src/stubsmd5.c"
    "${native_root}/lib/src/nitrocrypto_rc4_fast.c"
    "${game_source}/lib/src/nitrocrypto_rc4_init.c"
    "${game_source}/lib/MSL_C/src/msl_string_extras.c")
target_include_directories(heartgold_runtime PRIVATE "${game_source}/include/library")
add_executable(test_rc4_native "${hg_tests}/test_rc4_native.c"
    "${native_root}/lib/src/nitrocrypto_rc4_fast.c"
    "${game_source}/lib/src/nitrocrypto_rc4_init.c")
target_include_directories(test_rc4_native PRIVATE "${game_source}/include/library")
target_link_libraries(test_rc4_native PRIVATE nitro_config)
target_compile_options(test_rc4_native PRIVATE -UNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_rc4_native PRIVATE -fsanitize=address,undefined)
gen4_check(sdk rc4_native COMMAND test_rc4_native)
target_compile_options(heartgold_runtime PRIVATE "-iquote${game_source}/include")
target_link_libraries(heartgold_runtime PUBLIC nitro_config PRIVATE ntr_dgt)
target_sources(heartgold_runtime PRIVATE "${gen4_common}/runtime/svc_crc16.c")
target_link_libraries(heartgold_runtime PRIVATE ntr_math)
add_executable(test_svc_crc16 "${hg_tests}/test_svc_crc16.c"
    "${gen4_common}/runtime/svc_crc16.c"
    "${ntr_source}/libraries/math/src/crc.c")
target_link_libraries(test_svc_crc16 PRIVATE nitro_config)
target_compile_options(test_svc_crc16 PRIVATE -UNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_svc_crc16 PRIVATE -fsanitize=address,undefined)
gen4_check(sdk svc_crc16 COMMAND test_svc_crc16)
# Original resident MSL assertion and middleware version providers.
target_sources(heartgold_runtime PRIVATE
    "${game_source}/lib/MSL_C/src/msl_assert.c"
    "${PROJECT_SOURCE_DIR}/os/msl_assert_data.S"
    "${PROJECT_SOURCE_DIR}/os/middleware_version.S")

target_include_directories(heartgold_runtime PUBLIC "${PROJECT_SOURCE_DIR}/os")

# Overlay sources are prepared without merging overlay code into the main image.
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${native_script}" --list-overlay-sources
    OUTPUT_VARIABLE overlay_native_sources OUTPUT_STRIP_TRAILING_WHITESPACE
    COMMAND_ERROR_IS_FATAL ANY)
set(overlay_native_outputs)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${native_script}" "${hg_compiler_dir}/data/catalogue.json.gz")
foreach(relative IN LISTS overlay_native_sources)
    set(output "${native_root}/${relative}")
    list(FIND native_sources "${relative}" native_source_index)
    if(native_source_index EQUAL -1)
        set(extra)
        if(relative STREQUAL "src/application/pokewalker/pokewalker_ir_requests.c")
            list(APPEND extra "${game_source}/include/application/pokewalker/pokewalker_ir_internal.h"
                "${game_source}/src/application/pokewalker/pokewalker_ir_requests.alias-map.json")
        endif()
        native_generate(native "${game_source}/${relative}" "${output}" ${extra})
    endif()
    get_filename_component(original_directory "${game_source}/${relative}" DIRECTORY)
    set_property(SOURCE "${output}" APPEND PROPERTY COMPILE_OPTIONS
        "-iquote${original_directory}")
    list(FIND game_sources "${game_source}/${relative}" index)
    if(NOT index EQUAL -1)
        list(REMOVE_AT game_sources ${index})
        list(APPEND game_sources "${output}")
    endif()
    list(APPEND overlay_native_outputs "${output}")
endforeach()
add_custom_target(heartgold_overlay_native_sources ALL DEPENDS ${overlay_native_outputs})
add_custom_target(heartgold_runtime_sources DEPENDS ${msl_runtime})
add_dependencies(heartgold_runtime heartgold_runtime_sources heartgold_overlay_native_sources)

add_executable(test_coordinated "${hg_tests}/test_coordinated.c"
    "${hg_tests}/test_coordinated_cpp.cpp"
    ${msl_runtime}
    "${ntr_source}/libraries/dgt/src/hash2.c"
    "${ntr_source}/libraries/os/src/os_alloc.c"
    "${ntr_source}/libraries/gx/src/g2.c"
    "${native_root}/lib/src/nitrocrypto_rc4.c"
    "${game_source}/lib/src/nitrocrypto_rc4_init.c")
target_include_directories(test_coordinated PRIVATE "${game_source}/include/library")
target_compile_options(test_coordinated PRIVATE "-iquote${native_root}/include" "-iquote${game_source}/include" "-idirafter${game_source}/lib/include")
target_link_libraries(test_coordinated PRIVATE nitro_sdk heartgold_runtime)
target_compile_options(test_coordinated PRIVATE -UNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_coordinated PRIVATE -fsanitize=address,undefined)
add_dependencies(test_coordinated fx_constants heartgold_native_headers heartgold_runtime_sources heartgold_overlay_native_sources)
gen4_check(game coordinated_native COMMAND test_coordinated)
add_executable(test_native_vblank_loading
    "${hg_tests}/test_native_vblank_loading.cpp"
    "${native_root}/src/sys_task_api.c"
    "${game_source}/src/sys_task.c")
target_link_libraries(test_native_vblank_loading PRIVATE nitro_sdk)
target_compile_definitions(test_native_vblank_loading PRIVATE PM_KEEP_ASSERTS)
target_include_directories(test_native_vblank_loading PRIVATE "${native_root}/lib/include")
add_dependencies(test_native_vblank_loading heartgold_native_headers)
target_compile_options(test_native_vblank_loading PRIVATE -UNDEBUG
    "-iquote${game_source}/include"
    "-idirafter${game_source}/lib/include"
    -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_native_vblank_loading PRIVATE -fsanitize=address,undefined)
gen4_check(game native_vblank_loading COMMAND test_native_vblank_loading)

# HG_NATIVE_POKE_OVERLAY_UNLOAD_BEGIN
# Preserve the original game source and use the existing guarded
# native-source batch to adapt only its unload lookup.
set(hg_poke_overlay_original "${game_source}/src/poke_overlay.c")
set(hg_poke_overlay_native "${native_root}/src/poke_overlay.c")

list(FIND game_sources "${hg_poke_overlay_original}" hg_poke_overlay_index)
list(FIND game_sources "${hg_poke_overlay_native}" hg_poke_overlay_native_index)

if(hg_poke_overlay_index EQUAL -1 OR
   NOT hg_poke_overlay_native_index EQUAL -1)
    message(FATAL_ERROR
        "Expected exactly one original poke_overlay.c source in heartgold_main")
endif()

native_generate(native
    "${hg_poke_overlay_original}"
    "${hg_poke_overlay_native}")

list(REMOVE_AT game_sources ${hg_poke_overlay_index})
list(INSERT game_sources ${hg_poke_overlay_index}
    "${hg_poke_overlay_native}")

# Quoted includes continue resolving relative to the original directory.
set_property(SOURCE "${hg_poke_overlay_native}" APPEND PROPERTY
    COMPILE_OPTIONS "-iquote${game_source}/src")
# HG_NATIVE_POKE_OVERLAY_UNLOAD_END

add_library(heartgold_main STATIC ${game_sources})
# Resident Wi-Fi storage; original cartridge state is owned by OVY_74.
target_sources(heartgold_main PRIVATE
    "${PROJECT_SOURCE_DIR}/wireless/gba_wifi_state.s")

# wifi_constants.cmake
# main.lsf:384 owns wifi_data.o in resident. Only the explicitly verified
# pointer-free records are admitted; this is not a complete-member conversion.
enable_language(ASM)
set(hg_wifi_constants_dir "${PROJECT_BINARY_DIR}/wifi-constants")
set(hg_wifi_constants_script "${hg_compiler_dir}/native_data_ir.py")
set(hg_wifi_constants_source "${hg_wifi_constants_dir}/wifi_constants.S")
add_custom_command(OUTPUT "${hg_wifi_constants_source}" "${hg_wifi_constants_dir}/source.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_wifi_constants_script}" --task native_wifi_constants
        --game "${game_source}" --output "${hg_wifi_constants_source}"
        --report "${hg_wifi_constants_dir}/source.json"
    DEPENDS "${game_source}/lib/asm/wifi_data.s" "${hg_wifi_constants_script}" "${gen4_assembly_script}"
    VERBATIM)
add_library(heartgold_wifi_constants OBJECT "${hg_wifi_constants_source}")
add_custom_command(OUTPUT "${hg_wifi_constants_dir}/object.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_wifi_constants_script}" --task native_wifi_constants
        --game "${game_source}" --validate "$<TARGET_OBJECTS:heartgold_wifi_constants>"
        --report "${hg_wifi_constants_dir}/object.json"
    DEPENDS heartgold_wifi_constants $<TARGET_OBJECTS:heartgold_wifi_constants>
        "${hg_wifi_constants_script}" "${gen4_assembly_script}" "${game_source}/lib/asm/wifi_data.s"
    VERBATIM)
add_custom_target(heartgold_wifi_constants_verified DEPENDS "${hg_wifi_constants_dir}/object.json")
# Real original resident archive: ordinary game consumers pull these definitions.
target_sources(heartgold_main PRIVATE $<TARGET_OBJECTS:heartgold_wifi_constants>)
add_dependencies(heartgold_main heartgold_wifi_constants_verified)

# wifi_bss_safe.cmake

enable_language(ASM)

set(hg_wifi_bss_dir "${PROJECT_BINARY_DIR}/wifi-bss")
set(hg_wifi_bss_source "${hg_wifi_bss_dir}/safe.S")
set(hg_wifi_bss_driver "${hg_compiler_dir}/native_data_ir.py")

add_custom_command(
    OUTPUT "${hg_wifi_bss_source}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_wifi_bss_driver}" --task native_wifi_bss_safe
        --game "${game_source}"
        --output "${hg_wifi_bss_source}"
        --report "${hg_wifi_bss_dir}/source.json"
    DEPENDS
        "${game_source}/lib/asm/wifi_bss.s"
        "${hg_wifi_bss_driver}" "${gen4_assembly_script}"
        "${hg_compiler_dir}/native_data_ir.py" "${gen4_assembly_script}"
    VERBATIM)

add_library(heartgold_wifi_bss_safe OBJECT
    "${hg_wifi_bss_source}")

add_custom_command(
    OUTPUT "${hg_wifi_bss_dir}/object.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_wifi_bss_driver}" --task native_wifi_bss_safe
        --game "${game_source}"
        --output "${hg_wifi_bss_source}"
        --report "${hg_wifi_bss_dir}/object.json"
        --validate "$<TARGET_OBJECTS:heartgold_wifi_bss_safe>"
    DEPENDS
        heartgold_wifi_bss_safe
        $<TARGET_OBJECTS:heartgold_wifi_bss_safe>
        "${hg_wifi_bss_driver}" "${gen4_assembly_script}"
    VERBATIM)

add_custom_target(heartgold_wifi_bss_safe_verified
    DEPENDS "${hg_wifi_bss_dir}/object.json")

target_sources(heartgold_main PRIVATE
    $<TARGET_OBJECTS:heartgold_wifi_bss_safe>)

add_dependencies(heartgold_main
    heartgold_wifi_bss_safe_verified)

# Native implementation of the original main-owned VCT packet allocator.
# The generated C retains the original free-list algorithm with ARM64 slot geometry.
# Fail closed if the original or adapted member has already entered game_sources.
list(FIND game_sources
    "${game_source}/lib/libVCT/src/vct_packet_buffer.c" hg_vct_original_index)
list(FIND game_sources
    "${native_root}/lib/libVCT/src/vct_packet_buffer.c" hg_vct_native_index)
if(NOT hg_vct_original_index EQUAL -1 OR NOT hg_vct_native_index EQUAL -1)
    message(FATAL_ERROR "VCT packet allocator already owned by heartgold_main")
endif()
target_sources(heartgold_main PRIVATE
    "${native_root}/lib/libVCT/src/vct_packet_buffer.c")
# Permanent native storage for the two original main-owned VCT BSS members.
# ARM64 structure widths require expanded storage and preserved SSP aliases.
# The Nintendo assembly sources remain unchanged.
target_sources(heartgold_main PRIVATE
    "${PROJECT_SOURCE_DIR}/audio/vct_native_bss.S")

# HG_VCT_COMPLETE_NATIVE_C
# Original main-owned VCT C members.
# The packet allocator is registered separately.
# Audio send uses the existing native-source generation rule.
set(hg_vct_other_members
    "lib/libVCT/src/vct_adpcm.c"
    "lib/libVCT/src/vct_audio.c"
    "lib/libVCT/src/vct_audio_queue.c"
    "lib/libVCT/src/vct_audio_send.c"
    "lib/libVCT/src/vct_codec.c"
    "lib/libVCT/src/vct_decoder.c"
    "lib/libVCT/src/vct_fir.c"
    "lib/libVCT/src/vct_main.c"
    "lib/libVCT/src/vct_mix.c"
    "lib/libVCT/src/vct_ssp.c"
    "lib/libVCT/src/vct_vad.c"
)
foreach(hg_vct_member IN LISTS hg_vct_other_members)
    list(FIND game_sources "${game_source}/${hg_vct_member}" hg_vct_original)
    list(FIND game_sources "${native_root}/${hg_vct_member}" hg_vct_native)
    if(NOT hg_vct_original EQUAL -1 OR NOT hg_vct_native EQUAL -1)
        message(FATAL_ERROR "Duplicate main VCT member: ${hg_vct_member}")
    endif()
    if(hg_vct_member STREQUAL "lib/libVCT/src/vct_audio_send.c" OR hg_vct_member STREQUAL "lib/libVCT/src/vct_audio.c" OR hg_vct_member STREQUAL "lib/libVCT/src/vct_fir.c" OR hg_vct_member STREQUAL "lib/libVCT/src/vct_vad.c")
        target_sources(heartgold_main PRIVATE "${native_root}/${hg_vct_member}")
    else()
        target_sources(heartgold_main PRIVATE "${game_source}/${hg_vct_member}")
    endif()
endforeach()

# Native storage for the original main-owned SPL members selected by the graph.
target_sources(heartgold_main PRIVATE
    "${PROJECT_SOURCE_DIR}/graphics/native_spl_data.c")

# The SDK_PORT MI manifest has no native MIi_CpuClearFast definition. Translate
# only the original game's ARM routine; never substitute byte-pattern memset.
set(native_mi_clear "${native_root}/lib/NitroSDK/src/mi/mi_clear_fast.c")
gen4_middleware_source(lib/NitroSDK/src/mi/mi_memory.c "${native_mi_clear}")
target_sources(heartgold_runtime PRIVATE "${native_mi_clear}"
    "${PROJECT_SOURCE_DIR}/os/msl_arithmetic.c"
    "${PROJECT_SOURCE_DIR}/os/card_spi_host.c")
set(msl_fp_original "${game_source}/lib/MSL_C/src/msl_fp_runtime.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${msl_fp_original}")
file(SHA256 "${msl_fp_original}" msl_fp_digest)
if(NOT msl_fp_digest STREQUAL "4772579d74e6406a595ce01ebbbcc45b1f64bf7b7b79833b16b509f591c1dcaa")
    message(FATAL_ERROR "Original MSL arithmetic runtime changed; revalidate native ABI bridges")
endif()
# Original CARD protocol, with native pointer storage and an explicit physical
# cartridge register boundary. No successful hardware response is synthesized.
foreach(member card_spi_wait card_spi_wait_cycles card_spi_wait_init)
    set(output "${native_root}/lib/NitroSDK/src/card/${member}.c")
    native_generate(native "${game_source}/lib/NitroSDK/src/card/${member}.c" "${output}")
    target_sources(heartgold_runtime PRIVATE "${output}")
endforeach()
set(card_storage "${native_root}/lib/asm/card_spi_storage.c")
native_generate(native-card-spi-storage "${game_source}/lib/asm/nitro_sdk_data.s" "${card_storage}")
target_sources(heartgold_runtime PRIVATE "${card_storage}")
target_include_directories(heartgold_runtime BEFORE PRIVATE "${native_root}/lib/include")
add_dependencies(heartgold_runtime heartgold_native_headers)
# main.lsf:677 assigns the complete original WM request member to resident.
# Audit the complete member without admitting widened ARM7 wire records into
# the resident link. A guest32 WM boundary is required before admission.
set(native_wm_requests "${native_root}/lib/NitroSDK/src/wm_requests.c")
# The coordinated source list above already declares its single output.
add_library(heartgold_wm_requests_audit OBJECT EXCLUDE_FROM_ALL "${native_wm_requests}")
target_compile_definitions(heartgold_wm_requests_audit PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,COMPILE_DEFINITIONS>")
target_include_directories(heartgold_wm_requests_audit PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,INCLUDE_DIRECTORIES>")
target_compile_options(heartgold_wm_requests_audit PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,COMPILE_OPTIONS>")
target_link_libraries(heartgold_wm_requests_audit PRIVATE nitro_config)
add_dependencies(heartgold_wm_requests_audit
    heartgold_overlay_native_sources heartgold_native_headers fx_constants)
target_link_libraries(heartgold_main PUBLIC heartgold_runtime)
target_sources(heartgold_main PRIVATE "${gen4_common}/graphics/g2d/resource_native.c"
    "${gen4_common}/graphics/g2d/nanr_decode.c")
target_link_libraries(heartgold_main PRIVATE nitro_sdk)

# Original ARM9 overlay 60 (intro_title).
# Compile original sources separately; native loading is implemented later.
add_library(heartgold_intro_title STATIC ${hg_original_image_intro_title_sources})

# Reuse the original main-image compiler environment at generation time.
# Empty properties expand to empty lists rather than NOTFOUND paths.
target_compile_definitions(heartgold_intro_title PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,COMPILE_DEFINITIONS>")
target_include_directories(heartgold_intro_title PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,INCLUDE_DIRECTORIES>")
target_compile_options(heartgold_intro_title PRIVATE
    "$<TARGET_PROPERTY:heartgold_main,COMPILE_OPTIONS>")
target_link_libraries(heartgold_intro_title PRIVATE nitro_sdk)

add_dependencies(heartgold_intro_title
    heartgold_native_headers
    fx_constants
)

target_compile_options(heartgold_main PRIVATE "$<$<COMPILE_LANGUAGE:C,CXX>:-include${hg_native_overlay_header}>")

include("${hg_compiler_dir}/native_abi_headers.cmake")

target_compile_options(heartgold_main PRIVATE
    "$<$<COMPILE_LANGUAGE:C,CXX>:-ivfsoverlay${hg_pokemon_vfs}>"
)

# Match config.mk: GF_ASSERT expressions include required resource-registration
# calls, so compiling them out changes the original game behavior.
target_compile_definitions(heartgold_main PRIVATE HEARTGOLD ENGLISH PM_KEEP_ASSERTS
    HG_GAME_REVISION="${HEARTGOLD_COMMIT}" HG_USE_ORIGINAL_WM
    OS_IE_VBLANK=OS_IE_V_BLANK OS_IE_HBLANK=OS_IE_H_BLANK)
target_include_directories(heartgold_main PRIVATE
    "${PROJECT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/os"
    "${native_root}/include" "${native_root}/lib/include" "${native_root}/src"
    "${game_source}/src" "${game_source}/include" "${game_source}/include/library"
    "${game_source}/files" "${PROJECT_BINARY_DIR}/generated/files")
target_compile_options(heartgold_main PRIVATE
    "-idirafter${game_source}/lib/include"
    "-idirafter${game_source}/lib/NitroSDK/include")
add_dependencies(heartgold_main fx_constants heartgold_native_headers)
foreach(source src/field_transition_tasks.c src/wifi_plaza/wifi_plaza_player_info.c)
    set_property(SOURCE "${game_source}/${source}" APPEND PROPERTY COMPILE_OPTIONS
        -include "${native_root}/lib/NitroDWC/src/tree-iterator4.h")
endforeach()
set_property(SOURCE "${game_source}/src/colosseum.c" APPEND PROPERTY COMPILE_OPTIONS
    -include "${game_source}/lib/include/cw/function_target.h")

set(hg_asset_source "${PROJECT_SOURCE_DIR}")
set(hg_asset_build "${PROJECT_BINARY_DIR}")
include("${hg_asset_source}/assets/assets.cmake")

add_dependencies(heartgold_main ${heartgold_compile_asset_targets})
add_dependencies(heartgold_intro_title ${heartgold_compile_asset_targets})
add_executable(heartgold "${gen4_common}/runtime/start_game.c"
    "${gen4_common}/runtime/profile.cpp")
target_compile_features(heartgold PRIVATE cxx_std_17)
# Validate the actual executable and its resident bindings during the build's
# tests. macOS assesses newly linked images here, before the interactive launch.
gen4_check(startup native_game_startup COMMAND heartgold --check-startup)
set_tests_properties(native_game_startup PROPERTIES TIMEOUT 30
    ENVIRONMENT "HEARTGOLD_CARTRIDGE=not-a-runtime-input;HEARTGOLD_SAVE=not-a-runtime-input;HEARTGOLD_FIRMWARE=not-a-runtime-input"
    PASS_REGULAR_EXPRESSION "Native startup check: resident images and every binding verified"
    FAIL_REGULAR_EXPRESSION "HeartGold save:;HeartGold desktop ready:;HeartGold graphics:")
set(hg_startup_stamp "${PROJECT_BINARY_DIR}/native-overlays/startup-ready.stamp")
add_custom_command(OUTPUT "${hg_startup_stamp}"
    COMMAND "${CMAKE_COMMAND}" -E time "$<TARGET_FILE:heartgold>" --check-startup
    COMMAND "${CMAKE_COMMAND}" -E touch "${hg_startup_stamp}"
    DEPENDS heartgold
    COMMENT "Validating first launch without opening runtime inputs or a window" VERBATIM)
add_custom_target(heartgold_startup_ready ALL DEPENDS "${hg_startup_stamp}")
# Payload completion remains required for the complete executable build, but
# independent compiler work no longer waits for script/event payload bytes.
add_dependencies(heartgold assets)
target_link_libraries(heartgold PRIVATE heartgold_main nitro_sdk)
gen4_python_check(storage source_cartridge test_source_cartridge.py)
gen4_python_check(build asset_scheduling test_asset_scheduling.py --build "${PROJECT_BINARY_DIR}")
add_executable(test_native_g3_dictionary "${hg_tests}/test_native_g3_dictionary.c"
    "${native_root}/lib/NitroSystem/src/g3d_model.c"
    "${native_root}/lib/NitroSystem/src/g3d_res_struct_accessor.c")
target_link_libraries(test_native_g3_dictionary PRIVATE nitro_sdk)
target_include_directories(test_native_g3_dictionary PRIVATE "${native_root}/lib/include")
target_compile_options(test_native_g3_dictionary PRIVATE -UNDEBUG "-idirafter${game_source}/lib/include")
add_dependencies(test_native_g3_dictionary heartgold_native_headers)
gen4_check(graphics native_g3_dictionary COMMAND test_native_g3_dictionary
    "${game_source}/files/demo/opening/gs_opening/gs_opening_00000103.NSBMD"
    "${game_source}/files/demo/opening/gs_opening/gs_opening_00000100.NSBMD"
    "${game_source}/files/demo/opening/gs_opening/gs_opening_00000097.NSBMD")
add_executable(test_sound "${hg_tests}/test_sound.c"
    "${native_root}/lib/NitroSystem/src/snd_arc.c")
target_compile_options(test_sound PRIVATE -UNDEBUG)
target_link_libraries(test_sound PRIVATE nitro_sdk)
target_include_directories(test_sound PRIVATE "${native_root}/lib/include")
target_compile_options(test_sound PRIVATE
    "-idirafter${game_source}/lib/include"
    -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_sound PRIVATE -fsanitize=address,undefined)
add_dependencies(test_sound heartgold_native_headers)
gen4_check(audio sound_data COMMAND test_sound "${game_source}/files/data/sound/gs_sound_data.sdat")
set_tests_properties(sound_data PROPERTIES ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0")

# Typed native storage for the sound labels owned by the original main image.
set(sound_storage_sources)
foreach(object nnsys_g3d_snd_bss nnsys_snd_arc_strm_bss nnsys_g2d_bss)
    set(output "${native_root}/lib/asm/${object}.c")
    native_generate(native-storage "${game_source}/lib/asm/${object}.s" "${output}"
        "${game_source}/lib/include/nnsys/snd_internal.h"
        "${game_source}/lib/include/nnsys/snd_arc_internal.h"
        "${game_source}/lib/include/nnsys/snd_arc_strm_internal.h"
        "${game_source}/lib/include/nnsys/g2d_internal.h"
        "${game_source}/lib/include/nnsys/g2d_renderer_internal.h"
        "${game_source}/lib/include/nnsys/g3d_render_internal.h"
        "${game_source}/lib/include/nnsys/g3d_util_internal.h"
        "${game_source}/lib/include/nnsys/g3d_anm_mat_internal.h"
        "${game_source}/main.lsf")
    list(APPEND sound_storage_sources "${output}")
endforeach()
add_library(heartgold_sound_storage STATIC ${sound_storage_sources})
target_link_libraries(heartgold_sound_storage PRIVATE nitro_sdk)
# Original nitro_link_order.json places the empty alias_d750 section immediately
# before SND_util's snd_decibel section: both names identify the same s16[128].
# Use the already emitted SDK table, preserving one owner and identical addresses.
target_link_options(heartgold_sound_storage INTERFACE
    "LINKER:-alias,_SNDi_DecibelTable,__0210D750")
target_include_directories(heartgold_sound_storage PRIVATE "${native_root}/lib/include")
target_compile_options(heartgold_sound_storage PRIVATE "-idirafter${game_source}/lib/include")
add_dependencies(heartgold_sound_storage heartgold_native_headers fx_constants)
target_link_libraries(test_sound PRIVATE heartgold_sound_storage)
target_link_libraries(heartgold_main PUBLIC heartgold_sound_storage)
add_executable(test_sound_storage "${hg_tests}/test_sound_storage.c")
target_link_libraries(test_sound_storage PRIVATE heartgold_sound_storage nitro_sdk)
target_include_directories(test_sound_storage PRIVATE "${native_root}/lib/include")
target_compile_options(test_sound_storage PRIVATE "-idirafter${game_source}/lib/include" -O2)
add_dependencies(test_sound_storage heartgold_native_headers)
gen4_check(audio sound_storage COMMAND test_sound_storage)

# HG_WM_39_PRODUCTION_ADMISSION
# Preserve original source bodies; no synthetic WM/WVR implementations.
foreach(_wm_member wm_core wm_settings wvr)
    set(_wm_source "${native_root}/lib/NitroSDK/src/${_wm_member}.c")
    if(EXISTS "${_wm_source}")
        target_sources(heartgold_main PRIVATE "${_wm_source}")
        message(STATUS "HG WM production source: ${_wm_source}")
    endif()
endforeach()

# Exercise the public resource ABI with original, immutable cartridge bytes.
set(resource_fixtures "${PROJECT_BINARY_DIR}/resource-abi-fixtures")
add_custom_command(OUTPUT "${resource_fixtures}/manifest.json" "${resource_fixtures}/wild_vblank.inc"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/assets/audit_nitro_resources.py" --output "${resource_fixtures}"
    DEPENDS "${PROJECT_SOURCE_DIR}/assets/audit_nitro_resources.py"
        "${game_source}/src/field/encounter_effect_wild.c" VERBATIM)
add_custom_target(resource_abi_fixtures DEPENDS "${resource_fixtures}/manifest.json" "${resource_fixtures}/wild_vblank.inc")
add_executable(test_resource_abi "${hg_tests}/test_resource_abi.c"
    "${gen4_common}/graphics/g2d/resource_native.c"
    "${gen4_common}/graphics/g2d/nanr_decode.c"
    "${native_root}/lib/NitroSystem/src/g2d_load.c"
    "${native_root}/lib/NitroSystem/src/g2d_font_load.c"
    "${native_root}/lib/NitroSystem/src/g3d_res_struct_accessor.c")
target_link_libraries(test_resource_abi PRIVATE nitro_sdk)
target_include_directories(test_resource_abi PRIVATE "${native_root}/lib/include" "${game_source}/include" "${PROJECT_SOURCE_DIR}" "${resource_fixtures}")
target_compile_options(test_resource_abi PRIVATE -UNDEBUG "-idirafter${game_source}/lib/include" -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_resource_abi PRIVATE -fsanitize=address,undefined)
add_dependencies(test_resource_abi heartgold_native_headers resource_abi_fixtures)
gen4_check(game resource_abi COMMAND test_resource_abi "${resource_fixtures}")
