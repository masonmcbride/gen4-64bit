include_guard(GLOBAL)
enable_testing()
add_custom_target(gen4_checks)

function(gen4_check group name)
    add_test(NAME "${name}" ${ARGN})
    set_tests_properties("${name}" PROPERTIES LABELS "${group}" TIMEOUT 30)
endfunction()

function(gen4_sanitize target)
    target_compile_options(${target} PRIVATE -fsanitize=address,undefined -fno-sanitize-recover=all)
    target_link_options(${target} PRIVATE -fsanitize=address,undefined)
endfunction()

function(gen4_test_program target file)
    cmake_parse_arguments(test "SANITIZE" "" "LIBRARIES" ${ARGN})
    add_executable(${target} EXCLUDE_FROM_ALL "${gen4_tests}/${file}" ${test_UNPARSED_ARGUMENTS})
    if(test_LIBRARIES)
        target_link_libraries(${target} PRIVATE ${test_LIBRARIES})
    endif()
    if(test_SANITIZE)
        gen4_sanitize(${target})
    endif()
    add_dependencies(gen4_checks ${target})
    target_compile_options(${target} PRIVATE -UNDEBUG)
endfunction()

function(gen4_math_checks)
    gen4_test_program(test_math test_math.c LIBRARIES ntr_math)
endfunction()

function(gen4_firmware_check target)
    gen4_test_program(${target} test_native_nvram_compact.c "${gen4_common}/firmware/nvram.c")
    gen4_dwc_nvram(${target})
    target_compile_options(${target} PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
    if(WIN32)
        gen4_sdk_abi(${target} PRIVATE)
        target_compile_definitions(${target} PRIVATE SDK_VERSION_MAJOR=4)
        target_include_directories(${target} PRIVATE "${gen4_common}/firmware" "${GEN4_GENERATED}/include")
        target_link_libraries(${target} PRIVATE ntr_guest32)
    else()
        target_link_libraries(${target} PRIVATE nitro_config)
        target_sources(${target} PRIVATE "${gen4_common}/runtime/image_file.c")
        gen4_sanitize(${target})
    endif()
endfunction()

function(gen4_overlay_checks library)
    gen4_test_program(test_overlays test_overlays.c LIBRARIES ${library})
    foreach(target IN ITEMS overlay_image overlay_unsupported)
        add_library(${target} SHARED EXCLUDE_FROM_ALL "${gen4_tests}/overlay.c")
        add_dependencies(test_overlays ${target})
        if(WIN32)
            if(MINGW)
                target_link_options(${target} PRIVATE -nostdlib LINKER:--entry,DllMain)
            else()
                target_link_options(${target} PRIVATE LINKER:/nodefaultlib LINKER:/entry:DllMain)
            endif()
            set_target_properties(${target} PROPERTIES PREFIX "")
        endif()
    endforeach()
    target_compile_definitions(overlay_unsupported PRIVATE GEN4_BAD_OVERLAY)
    if(NOT WIN32)
        gen4_check(startup native_overlay_lifecycle COMMAND test_overlays native
            $<TARGET_FILE:overlay_image> $<TARGET_FILE:overlay_unsupported>)
        gen4_check(compiler guest32_overlay_registration COMMAND test_overlays guest)
    endif()
endfunction()

function(gen4_windows_host_checks)
    gen4_test_program(test_host test_host.c LIBRARIES ntr_windows_host)
    gen4_overlay_checks(ntr_guest32)
    gen4_test_program(test_vulkan_raster test_raster.c LIBRARIES ntr_vulkan_ds)
    gen4_firmware_check(test_windows_firmware)

    # The compositor and rasterizer share the SDK display registers.
    add_library(test_display_registers OBJECT EXCLUDE_FROM_ALL
        "${gen4_upstream}/libntr/libraries/sim/src/sim_vars.c")
    gen4_sdk_abi(test_display_registers PRIVATE)
    target_compile_definitions(test_display_registers PRIVATE SDK_VERSION_MAJOR=4 SDK_NATIVE_G3)
    target_include_directories(test_display_registers PRIVATE "${gen4_upstream}/libntr/include" "${GEN4_GENERATED}/include")
    target_compile_options(test_display_registers PRIVATE -UNDEBUG -fdata-sections)

    # Both cartridge layouts are exercised by each host suite.
    foreach(game IN ITEMS heartgold platinum)
        string(TOUPPER "${game}" layout)
        gen4_test_program(test_windows_${game} windows.c "${gen4_tests}/storage.c" "${gen4_tests}/test_native_network.c"
            "${gen4_common}/cartridge/cartridge.c"
            LIBRARIES ntr_windows_desktop ntr_vulkan_ds ntr_guest32 test_display_registers)
        target_compile_definitions(test_windows_${game} PRIVATE HG_CARTRIDGE_${layout})
    endforeach()
endfunction()

function(gen4_windows_game_checks)
    gen4_test_program(test_g3_raster_rules test_g3_native.cpp "${ntr_source}/libraries/sim/src/sim_vars.c"
        LIBRARIES nitro_config ntr_vulkan_ds)
    target_include_directories(test_g3_raster_rules PRIVATE "${gen4_common}/graphics")
endfunction()

function(gen4_platinum_soc_check)
    gen4_test_program(test_platinum_native_soc network.c "${gen4_common}/cartridge/cartridge.c"
        LIBRARIES platinum_libsoc platinum_libwcm platinum_libdwcauth platinum_shared_runtime nitro_sdk)
    target_compile_definitions(test_platinum_native_soc PRIVATE HG_CARTRIDGE_PLATINUM)
    target_compile_options(test_platinum_native_soc PRIVATE "-idirafter${game_plan}/shared/lib/include"
        "-idirafter${gen4_middleware_root}/lib/include")
    target_include_directories(test_platinum_native_soc PRIVATE ${platinum_compile_includes})
endfunction()

function(gen4_probe group name target file library)
    gen4_test_program(${target} "${file}" ${ARGN} LIBRARIES ${library})
    gen4_check(${group} ${name} COMMAND ${target})
endfunction()

function(gen4_python_check group name script)
    get_filename_component(port "${PROJECT_SOURCE_DIR}" NAME)
    gen4_check("${group}" "${name}" COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_tests}/${port}/${script}" ${ARGN})
    set_tests_properties("${name}" PROPERTIES
        ENVIRONMENT "HEARTGOLD_TEST_BINARY_DIR=${PROJECT_BINARY_DIR}")
endfunction()

function(gen4_archive_check name probe)
    gen4_check(archive "${name}" COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_tests}/run.py" --archive "${hg_distribution_fixtures}" "${probe}" -- ${ARGN})
    set_tests_properties("${name}" PROPERTIES SKIP_RETURN_CODE 77)
endfunction()

function(gen4_wm_probe target headers library)
    gen4_test_program(${target} test_wm.c ${ARGN} LIBRARIES ${library} nitro_sdk)
    target_include_directories(${target} PRIVATE "${headers}")
    target_compile_definitions(${target} PRIVATE HG_USE_ORIGINAL_WM)
    target_compile_options(${target} PRIVATE "-idirafter${gen4_middleware_root}/lib/NitroSDK/include")
endfunction()

function(gen4_startup_checks game title test)
    string(TOUPPER "${game}" prefix)
    gen4_check(startup ${test} COMMAND ${game} --check-startup)
    set_tests_properties(${test} PROPERTIES
        ENVIRONMENT "${prefix}_CARTRIDGE=not-a-runtime-input;${prefix}_SAVE=not-a-runtime-input;${prefix}_FIRMWARE=not-a-runtime-input"
        PASS_REGULAR_EXPRESSION "Native startup check: resident images and every binding verified"
        FAIL_REGULAR_EXPRESSION "${title} save:;${title} desktop ready:;${title} graphics:;${game} save:")
    add_dependencies(gen4_checks ${game})
    gen4_check(storage profile_lifecycle COMMAND "${Python3_EXECUTABLE}" -B "${gen4_tests}/run.py" --profile
        "$<TARGET_FILE:${game}>" "${game}" "${PROJECT_BINARY_DIR}")
endfunction()

function(gen4_shared_checks game)
    gen4_check(build port_independence COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_tests}/run.py" --port-graph "${game}" "${PROJECT_BINARY_DIR}")

    gen4_math_checks()
    gen4_check(sdk native_qsort COMMAND test_math qsort)
    gen4_test_program(test_sdk test_sdk.c LIBRARIES nitro_sdk)
    gen4_check(sdk sdk_interfaces COMMAND test_sdk interfaces)
    gen4_probe(sdk native_host test_host test_host.c native_host)
    gen4_probe(audio native_mixer test_native_mixer test_native_mixer.cpp nitro_sdk)
    gen4_probe(graphics real_metal_raster test_metal_raster test_raster.c hg_metal_raster)
    gen4_probe(graphics native_g3_commands_metal test_g3_native test_g3_native.cpp nitro_sdk)
    gen4_probe(graphics native_g2_metal_equivalence test_g2_metal_equivalence
        test_g2_metal_equivalence.cpp nitro_sdk "${native_sdk}/g2_reference.cpp")
    target_include_directories(test_g2_metal_equivalence PRIVATE "${sim_root}/include" "${sim_root}/src/native")
    target_compile_features(test_g2_metal_equivalence PRIVATE cxx_std_17)
    target_compile_options(test_g2_metal_equivalence PRIVATE -O2)
    set_tests_properties(native_host PROPERTIES TIMEOUT 10)

    gen4_test_program(test_storage storage.c LIBRARIES nitro_sdk)
    gen4_check(sdk overlay_disk_format COMMAND test_storage disk)
    gen4_check(storage native_backup COMMAND test_storage backup "${PROJECT_BINARY_DIR}")
    gen4_check(storage native_rom_fs COMMAND test_storage rom "${PROJECT_BINARY_DIR}")
    gen4_check(storage native_cartridge_storage COMMAND test_storage cartridge "${PROJECT_BINARY_DIR}")
    set_tests_properties(native_rom_fs native_backup PROPERTIES TIMEOUT 20)
    if(game STREQUAL "platinum")
        target_compile_definitions(test_storage PRIVATE HG_CARTRIDGE_PLATINUM)
        target_link_libraries(test_storage PRIVATE overlay_native)
    else()
        set_target_properties(test_metal_raster PROPERTIES LINKER_LANGUAGE OBJCXX)
    endif()
endfunction()

function(gen4_string_checks game)
    if(WIN32)
        set(kind OBJECT)
        set(scope PUBLIC)
        set(name test_original_string)
        if(game STREQUAL "platinum")
            set(name test_original_charcode)
        endif()
        set(guest test_guest32)
        set(dir "${GEN4_GENERATED}/guest32")
        set(arm "${dir}/guest.arm.ll")
        set(native "${dir}/native.ll")
        set(object "${PROJECT_BINARY_DIR}/guest32.obj")
        set(include "-I${GEN4_GENERATED}/include")
    else()
        set(kind STATIC)
        set(scope PRIVATE)
        set(name test_platinum_charcode)
        set(guest test_guest32_charcode)
        set(dir "${PROJECT_BINARY_DIR}/guest32-charcode")
        set(arm "${dir}/arm.ll")
        set(native "${dir}/arm64.ll")
        set(object "${dir}/charcode.o")
        set(include)
    endif()
    set(defines)
    gen4_test_program(${name} strings.c)
    if(game STREQUAL "platinum")
        # Supply the minimal types and assertion declarations from the DS project PCH.
        set(original platinum_charcode)
        add_library(${original} ${kind} "${game_source}/src/charcode.c" "${game_source}/src/charcode_util.c")
        target_include_directories(${original} PUBLIC "${game_source}/include")
        target_compile_definitions(${original} ${scope} SDK_DATA_ONLY PM_KEEP_ASSERTS)
        target_compile_options(${original} ${scope} "SHELL:-include nitro/types.h" "SHELL:-include global/assert.h")
        set(defines GEN4_PLATINUM)
        target_compile_definitions(${name} PRIVATE ${defines})
    else()
        set(original original_string)
        add_library(${original} OBJECT "${game_source}/src/string_util.c")
        # Keep the CRT's <assert.h> ahead of the game's own assert.h.
        target_compile_options(${original} PUBLIC "-iquote${game_source}/include" "-idirafter${game_source}/lib/include")
        target_compile_definitions(${original} PUBLIC ${GEN4_GAME_DEFINES})
    endif()
    target_link_libraries(${name} PRIVATE ${original})
    if(WIN32)
        gen4_sdk_abi(${original} PUBLIC)
        target_include_directories(${original} BEFORE PUBLIC "${ntr_source}/include" "${GEN4_GENERATED}/include")
        target_compile_definitions(${original} PUBLIC SDK_NATIVE_G3 SDK_VERSION_MAJOR=4 PRIVATE ${defines})
        target_compile_options(${original} PUBLIC -std=c11 -O2 -UNDEBUG)
        if(NOT TARGET guest32-lower)
            return()
        endif()
    else()
        target_link_libraries(${original} PUBLIC nitro_config)
        gen4_check(game platinum_charcode COMMAND ${name})
    endif()

    if(game STREQUAL "platinum")
        # The freestanding ARM frontend does not ship a libc include tree. The original
        # unit has no string.h calls, so its build-only copy omits that one include.
        set(charcode_input "${game_source}/src/charcode_util.c")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${charcode_input}")
        file(SHA256 "${charcode_input}" charcode_hash)
        if(NOT charcode_hash STREQUAL "aa54f023379504eef807b760bbcef9f1ac12feb25ebcf11334ce89f67f8f54d7")
            message(FATAL_ERROR "Review the guest charcode include adaptation for the new source revision")
        endif()
        file(READ "${charcode_input}" guest_charcode_source)
        string(REPLACE "#include <string.h>\n" "" guest_charcode_source "${guest_charcode_source}")
        file(CONFIGURE OUTPUT "${dir}/charcode_util.c" CONTENT "@guest_charcode_source@" @ONLY)
        set(source "${dir}/charcode_util.c")
        set(entries CharCode_Copy CharCode_Length CharCode_Compare)
        set(flags -DSDK_DATA_ONLY -DSDK_32BIT "-I${ntr_source}/include" "-I${game_source}/include" -include nitro/types.h)
    else()
        set(source "${game_source}/src/string_util.c")
        set(entries CopyU16StringArray StringLength StringNotEqual)
        set(flags -DSDK_ARM9 -DSDK_VERSION_MAJOR=4 -Wno-error=implicit-int
            "-I${game_source}/include" "-I${game_source}/lib/include" "-I${game_source}/lib/NitroSDK/include")
    endif()
    gen4_guest_ir("${source}" "${arm}" TRIPLE armv5te-none-eabi FLAGS ${include} ${flags})
    gen4_lower_guest("${arm}" "${native}" PREFIX g32_ OBJECT "${object}" ENTRIES ${entries})
    gen4_test_program(${guest} strings.c "${object}")
    target_compile_definitions(${guest} PRIVATE GEN4_GUEST ${defines})
    if(WIN32)
        # Compile the comparison harness independently of the original SDK headers.
        target_sources(${guest} PRIVATE $<TARGET_OBJECTS:${original}>)
        target_compile_options(${guest} PRIVATE -std=c11 -O2)
    else()
        target_link_libraries(${guest} PRIVATE ${original})
        gen4_check(compiler guest32_charcode COMMAND ${guest})
    endif()
endfunction()

function(gen4_platinum_checks)
    gen4_shared_checks(platinum)
    gen4_check(sdk sdk_crc COMMAND test_math crc)

    gen4_overlay_checks(guest32)
    gen4_string_checks(platinum)

    gen4_check(storage platinum_source_cartridge COMMAND test_storage cartridge
        "${PROJECT_BINARY_DIR}" "${PLATINUM_ASSETS}/../cartridge/platinum-source-cartridge.nds")

    gen4_test_program(test_memory memory.c
        "${game_source}/src/heap.c" "${game_source}/src/character_sprite.c"
        LIBRARIES platinum_libnnsg2d platinum_libnnsfnd nitro_sdk)
    target_compile_definitions(test_memory PRIVATE ${platinum_compile_definitions})
    target_compile_options(test_memory PRIVATE "-idirafter${game_plan}/shared/lib/include"
        "-idirafter${gen4_middleware_root}/lib/include")
    target_include_directories(test_memory PRIVATE "${ntr_source}/include"
        "${PROJECT_BINARY_DIR}/include" ${platinum_compile_includes} "${gen4_common}/graphics/g2d")
    target_precompile_headers(test_memory PRIVATE ${platinum_headers})
    target_compile_options(test_memory PRIVATE -ivfsoverlay "${game_plan}/vfs.json")
    gen4_check(sdk platinum_nitrosystem_heap COMMAND test_memory nitrosystem_heap)
    foreach(regression game_heap character_sprite)
        gen4_check(game "platinum_${regression}" COMMAND test_memory "${regression}")
    endforeach()

    gen4_wm_probe(test_radio "${wm_include}" platinum_shared_runtime
        "${wm_header}" "${wm_ack_object}" "${arm7_dir}/channel.o")
    target_link_libraries(test_radio PRIVATE guest32 platinum_libsoc)
    foreach(check wm_data_sharing arm7_wm_ack arm7_radio)
        gen4_check(network platinum_${check} COMMAND test_radio "${check}")
    endforeach()

    gen4_test_program(test_network network.c "${wfc_nas_time}"
        LIBRARIES platinum_libsoc platinum_libdwcauth platinum_wfc_state
            platinum_wfc_setup_sources platinum_libnnsfnd platinum_shared_runtime overlay_native nitro_sdk)
    target_compile_definitions(test_network PRIVATE RTC_GetDateTime=Test_ReadClock)
    target_compile_options(test_network PRIVATE "-idirafter${game_plan}/shared/lib/include"
        "-idirafter${gen4_middleware_root}/lib/include")
    target_include_directories(test_network PRIVATE "${wfc_host}" "${wfc_setup_host}"
        ${nas_sdk_includes} "${game_source}/lib/crypto/include" ${platinum_compile_includes})
    foreach(check native_soc wfc_wds wfc_state)
        gen4_check(network platinum_${check} COMMAND test_network "${check}")
    endforeach()
    set_tests_properties(platinum_native_soc PROPERTIES TIMEOUT 15)
    # Only the final executable links the DS GameSpy wrappers alongside the host transport.
    # If socket resolves locally, HG_NetAcquire re-enters its own session lock.
    gen4_check(network platinum_host_socket COMMAND "${CMAKE_NM}" -ju "$<TARGET_FILE:platinum>")
    set_tests_properties(platinum_host_socket PROPERTIES PASS_REGULAR_EXPRESSION "(^|\n)_socket(\n|$)")
    gen4_check(storage platinum_wfc_archive COMMAND test_network wfc_archive
        "${PLATINUM_ASSETS}/../cartridge/platinum-source-cartridge.nds"
        "${PLATINUM_ASSETS}/res/prebuilt/dwc/utility.bin")
    set_tests_properties(platinum_wfc_archive PROPERTIES TIMEOUT 20)

    gen4_test_program(test_http http.c LIBRARIES platinum_libdwcauth platinum_libdwcnd nitro_sdk)
    target_compile_definitions(test_http PRIVATE TEST_DWC_HTTP)
    target_include_directories(test_http PRIVATE "${gen4_common}/wireless" "${nas_include}" ${nas_sdk_includes})
    target_compile_options(test_http PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
    foreach(operation auth download)
        gen4_check(network platinum_wfc_${operation} COMMAND test_http "${operation}")
        set_tests_properties(platinum_wfc_${operation} PROPERTIES TIMEOUT 20)
    endforeach()

    gen4_probe(network platinum_wfc_http test_platinum_wfc_http http.c platinum_libsoc)
    set_tests_properties(platinum_wfc_http PROPERTIES TIMEOUT 20)

    gen4_check(build workspace_layout COMMAND "${Python3_EXECUTABLE}" -B "${gen4_tests}/run.py" --workspace)

    add_dependencies(gen4_checks platinum_link_check)
    gen4_startup_checks(platinum Platinum platinum_native_startup)
endfunction()

function(gen4_heartgold_checks)
    gen4_test_program(test_unicode_text heartgold/test_unicode_text.mm LIBRARIES native_host)
    set(hg_distribution_fixtures "${PROJECT_SOURCE_DIR}/../../profile/test-fixtures/heartgold/distributions")
    set(hg_unicode_fixture "${PROJECT_BINARY_DIR}/native-sdk/unicode_game_fixture.c")
    add_custom_command(OUTPUT "${hg_unicode_fixture}"
        COMMAND "${Python3_EXECUTABLE}" -B "${hg_tests}/test_game_sources.py" --unicode-output "${hg_unicode_fixture}"
        DEPENDS "${hg_tests}/test_game_sources.py" "${gen4_tests}/run.py" "${PROJECT_SOURCE_DIR}/wireless/radio/encode_distribution.py" assets/asset_manifest.py assets/source_cartridge.py "${gen4_nitrofs}" ${gen4_source_tools}
            compiler/native_sources.py compiler/native_image_graph.py compiler/data/catalogue.json
            ${game_source}/src/font_data.c ${game_source}/src/application/main_menu/wonder_card_album.c
            ${game_source}/src/naming_screen.c
            ${game_source}/src/text.c ${game_source}/src/string_control_code.c ${game_source}/charmap.txt VERBATIM)
    target_sources(test_unicode_text PRIVATE "${hg_unicode_fixture}")
    target_compile_options(test_unicode_text PRIVATE -fobjc-arc)
    target_compile_features(test_unicode_text PRIVATE cxx_std_17)
    target_include_directories(test_unicode_text PRIVATE os)
    gen4_archive_check(native_unicode_text unicode "$<TARGET_FILE:test_unicode_text>"
        "${PROJECT_BINARY_DIR}/tests/unicode-glyphs.png" "${hg_distribution_fixtures}")
    gen4_shared_checks(heartgold)
    gen4_probe(audio audio_event_timing test_audio_event_timing test_native_mixer.cpp nitro_sdk)
    set_source_files_properties("${gen4_tests}/test_native_mixer.cpp" PROPERTIES
        OBJECT_DEPENDS "${native_sdk}/gen4_mixer.cpp")
    target_compile_definitions(test_audio_event_timing PRIVATE GEN4_AUDIO_ENHANCED GEN4_TEST_MIXER_TIMING)
    target_include_directories(test_audio_event_timing PRIVATE "${native_sdk}" "${gen4_common}/audio"
        "${ntr_source}/libraries/sim/include" "${ntr_source}/libraries/sim7/include")
    target_compile_options(test_audio_event_timing PRIVATE -O2)

    gen4_probe(startup native_desktop test_native_desktop heartgold/test_native_desktop.mm nitro_sdk)
    target_compile_options(test_native_desktop PRIVATE -fobjc-arc)
    gen4_check(game native_trainer_input COMMAND test_native_desktop --trainer)
    set_tests_properties(native_desktop native_trainer_input PROPERTIES TIMEOUT 20)
    gen4_firmware_check(test_native_nvram_compact)
    gen4_check(storage native_nvram_compact COMMAND test_native_nvram_compact)

    gen4_check(sdk os_init COMMAND test_sdk os)
    set_tests_properties(os_init PROPERTIES TIMEOUT 10)
    # Exercise the registered heap adaptation when game sources are enabled.
    set(heap_root "${game_source}")
    if(HEARTGOLD_BUILD_GAME)
        set(heap_root "${native_root}")
    endif()
    gen4_probe(sdk nitrosystem_heap test_heap heartgold/test_heap.c nitro_sdk
        "${heap_root}/lib/NitroSystem/src/fnd_expheap.c"
        "${heap_root}/lib/NitroSystem/src/fnd_heapcommon.c"
        "${game_source}/lib/NitroSystem/src/fnd_list.c")
    target_compile_options(test_heap PRIVATE "-idirafter${game_source}/lib/include")
    gen4_sanitize(test_heap)
    add_dependencies(test_heap fx_constants)
    add_executable(uncompress_reference EXCLUDE_FROM_ALL "${game_source}/tools/asmdiff/ntruncompbw.c")
    add_dependencies(gen4_checks uncompress_reference)
    gen4_test_program(test_uncompress heartgold/test_uncompress.c "${gen4_common}/runtime/mi.c"
        SANITIZE LIBRARIES nitro_sdk)
    target_compile_options(test_uncompress PRIVATE -O2)
    add_dependencies(test_uncompress fx_constants)
    gen4_check(sdk backward_decompression COMMAND test_uncompress $<TARGET_FILE:uncompress_reference>)
    set_tests_properties(backward_decompression PROPERTIES TIMEOUT 20 ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0")

    gen4_test_program(local_plaza_join_probe test_native_network.c LIBRARIES native_host)
    target_include_directories(local_plaza_join_probe PRIVATE "${PROJECT_SOURCE_DIR}/wireless")
    gen4_check(network native_network COMMAND local_plaza_join_probe --transport)
    if(HEARTGOLD_BUILD_GAME)
        gen4_wm_probe(test_native_wireless "${native_root}/lib/include" heartgold_wm
            "${gen4_common}/guest32/guest32.c")
        target_compile_definitions(test_native_wireless PRIVATE GEN4_TEST_WM_SERVICES)
        target_link_libraries(test_native_wireless PRIVATE heartgold_wm_guest32_services)
        gen4_sanitize(test_native_wireless)
        add_dependencies(test_native_wireless heartgold_native_headers heartgold_wm_guest32_sources)
        gen4_check(network wm_guest32_services COMMAND test_native_wireless guest32)
    else()
        gen4_test_program(test_native_wireless test_wm.c LIBRARIES nitro_sdk)
        gen4_wvr(test_native_wireless)
    endif()
    target_compile_definitions(test_native_wireless PRIVATE GEN4_TEST_WVR)
    gen4_check(network native_wireless COMMAND test_native_wireless)
    set_tests_properties(native_network native_wireless PROPERTIES TIMEOUT 15)
    gen4_probe(network native_http test_native_http http.c native_host)
    gen4_check(network local_plaza_casesignal COMMAND local_plaza_join_probe --casesignal)
    set_tests_properties(local_plaza_casesignal PROPERTIES
        ENVIRONMENT "HEARTGOLD_WFC_BACKEND=local;HEARTGOLD_NO_BROWSER=1")
    set_tests_properties(native_http PROPERTIES TIMEOUT 20)

    # Durable receive-side regressions. These do not establish live WM readiness.
    gen4_test_program(test_radio_receiver heartgold/test_radio.c "${gen4_common}/wireless/radio.c" SANITIZE)
    gen4_check(network virtual_radio COMMAND test_radio_receiver virtual_radio)
    foreach(radio_test IN ITEMS distribution_station wifi_mac)
        gen4_archive_check(${radio_test} beacons "$<TARGET_FILE:test_radio_receiver>"
            "${radio_test}" "${hg_distribution_fixtures}/beacons")
    endforeach()
    set_tests_properties(virtual_radio distribution_station wifi_mac PROPERTIES
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}" TIMEOUT 30)
    gen4_archive_check(radio_distributions cards "${Python3_EXECUTABLE}" -B
        "${hg_tests}/test_game_sources.py" --build "${PROJECT_BINARY_DIR}" Distributions)

    # Geometry arithmetic is independently sanitizer-tested without the renderer.
    target_sources(test_math PRIVATE "${native_sdk}/g3_math.c")
    target_compile_definitions(test_math PRIVATE GEN4_TEST_GEOMETRY)
    gen4_sanitize(test_math)
    gen4_check(graphics native_g3_math COMMAND test_math geometry)
    gen4_check(graphics native_g3_raster_rules COMMAND test_g3_native raster)
    gen4_test_program(test_metal heartgold/test_metal.mm LIBRARIES nitro_sdk)
    target_include_directories(test_metal PRIVATE "${PROJECT_BINARY_DIR}/native")
    target_compile_features(test_metal PRIVATE cxx_std_17)
    target_compile_options(test_metal PRIVATE -fobjc-arc)
    gen4_check(graphics native_g3_tiled_resolve COMMAND test_metal resolve)
    gen4_check(graphics native_metal_presentation COMMAND test_metal presentation)
    gen4_check(graphics native_raytraced_lighting COMMAND test_metal lighting)
    set_tests_properties(native_raytraced_lighting PROPERTIES TIMEOUT 60
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}/../.."
        ENVIRONMENT "HEARTGOLD_LIGHTING=raytraced;HEARTGOLD_RENDER_SCALE=2;HEARTGOLD_LIGHTING_SAMPLES=8;HEARTGOLD_SHADOW_SAMPLES=32;HEARTGOLD_SHADOW_ANGLE=3")
    gen4_check(graphics native_metal_native_scale COMMAND test_metal native)
    set_tests_properties(native_metal_native_scale PROPERTIES ENVIRONMENT "HEARTGOLD_RENDER_SCALE=1")

    gen4_check(game native_transition_timing
        COMMAND "${Python3_EXECUTABLE}" -B "${hg_tests}/test_game_sources.py" --build "${PROJECT_BINARY_DIR}" TransitionTiming)
    set_tests_properties(native_transition_timing PROPERTIES TIMEOUT 60
        ENVIRONMENT "SDKROOT=${CMAKE_OSX_SYSROOT}")
endfunction()

function(gen4_heartgold_game_checks)
    gen4_python_check(game ev_training test_ev_training.py)
    add_dependencies(gen4_checks guest32-lower heartgold_guest32_match_keys heartgold_guest32_runtime)
    set(guest_compiler "${PROJECT_BINARY_DIR}/guest32-compiler")
    gen4_check(compiler guest32_regression COMMAND "${Python3_EXECUTABLE}" -B
        "${hg_tests}/test_guest32.py" regression
        --build "${guest_compiler}"
        --llvm-config "${guest32_tools}/llvm-config"
        --lowerer "$<TARGET_FILE:guest32-lower>"
        WORKING_DIRECTORY "${guest_compiler}")
    set(guest32_test_args --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}"
        --lowerer $<TARGET_FILE:guest32-lower>)
    foreach(probe IN ITEMS ds call_results)
        gen4_python_check(compiler guest32_${probe} test_guest32.py "${probe}" ${guest32_test_args})
    endforeach()
    gen4_python_check(compiler guest32_original_callbacks test_guest32.py callbacks ${guest32_test_args})
    gen4_python_check(compiler guest32_image test_guest32.py image ${guest32_test_args}
        --image-dir "${guest32_image_dir}")
    gen4_python_check(compiler guest32_bridge test_guest32.py bridge ${guest32_test_args}
        --original-ir "${guest32_ir}")
    gen4_python_check(compiler native_overlay_bindings test_game_sources.py Bindings
        --build "${PROJECT_BINARY_DIR}" --sdk "${ntr_source}" --compiler "${CMAKE_C_COMPILER}")

    gen4_test_program(test_coordinated heartgold/test_coordinated.c
        "${hg_tests}/test_coordinated_cpp.cpp"
        "${gen4_common}/runtime/native_math.c"
        "${ntr_source}/libraries/math/src/crc.c"
        "${native_root}/lib/src/nitrocrypto_rc4_fast.c"
        ${msl_runtime}
        "${ntr_source}/libraries/dgt/src/hash2.c"
        "${ntr_source}/libraries/os/src/os_alloc.c"
        "${ntr_source}/libraries/gx/src/g2.c"
        "${native_root}/lib/src/nitrocrypto_rc4.c"
        "${game_source}/lib/src/nitrocrypto_rc4_init.c"
        SANITIZE LIBRARIES nitro_sdk heartgold_runtime)
    target_include_directories(test_coordinated PRIVATE "${game_source}/include/library")
    target_compile_options(test_coordinated PRIVATE "-iquote${native_root}/include" "-iquote${game_source}/include" "-idirafter${game_source}/lib/include")
    add_dependencies(test_coordinated fx_constants heartgold_native_headers heartgold_runtime_sources heartgold_overlay_native_sources)
    gen4_check(sdk rc4_native COMMAND test_coordinated rc4)
    gen4_check(sdk svc_crc16 COMMAND test_coordinated crc16)
    gen4_check(game coordinated_native COMMAND test_coordinated abi)
    gen4_probe(game native_vblank_loading test_native_vblank_loading
        heartgold/test_native_vblank_loading.cpp nitro_sdk
        "${native_root}/src/sys_task_api.c"
        "${game_source}/src/sys_task.c")
    target_compile_definitions(test_native_vblank_loading PRIVATE PM_KEEP_ASSERTS)
    target_include_directories(test_native_vblank_loading PRIVATE "${native_root}/lib/include")
    add_dependencies(test_native_vblank_loading heartgold_native_headers)
    target_compile_options(test_native_vblank_loading PRIVATE
        "-iquote${game_source}/include"
        "-idirafter${game_source}/lib/include")
    gen4_sanitize(test_native_vblank_loading)
    gen4_python_check(storage source_cartridge test_game_sources.py SourceCartridge)
    gen4_python_check(build asset_scheduling test_game_sources.py Scheduling --build "${PROJECT_BINARY_DIR}")
    # Both tests use the production sound archive. Keep alias checks optimized
    # separately from the instrumented file loader and disposal callbacks.
    foreach(target IN ITEMS test_sound test_sound_storage)
        gen4_test_program(${target} heartgold/test_sound.c LIBRARIES heartgold_sound_storage nitro_sdk)
        target_include_directories(${target} PRIVATE "${native_root}/lib/include")
        target_compile_options(${target} PRIVATE "-idirafter${game_source}/lib/include")
        add_dependencies(${target} heartgold_native_headers)
    endforeach()
    target_sources(test_sound PRIVATE "${native_root}/lib/NitroSystem/src/snd_arc.c")
    gen4_sanitize(test_sound)
    gen4_check(audio sound_data COMMAND test_sound "${game_source}/files/data/sound/gs_sound_data.sdat")
    set_tests_properties(sound_data PROPERTIES ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0")
    target_compile_definitions(test_sound_storage PRIVATE TEST_SOUND_STORAGE)
    target_compile_options(test_sound_storage PRIVATE -O2)
    gen4_check(audio sound_storage COMMAND test_sound_storage)

    # Exercise the public resource ABI with original, immutable cartridge bytes.
    set(resource_fixtures "${PROJECT_BINARY_DIR}/resource-abi-fixtures")
    add_custom_command(OUTPUT "${resource_fixtures}/manifest.json" "${resource_fixtures}/wild_vblank.inc"
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/assets/source_cartridge.py"
            --task audit_nitro_resources --root "${game_source}/files" --output "${resource_fixtures}"
        DEPENDS "${PROJECT_SOURCE_DIR}/assets/source_cartridge.py" "${gen4_nitrofs}" ${gen4_source_tools}
            "${game_source}/src/field/encounter_effect_wild.c" VERBATIM)
    add_custom_target(resource_abi_fixtures DEPENDS "${resource_fixtures}/manifest.json" "${resource_fixtures}/wild_vblank.inc")
    gen4_test_program(test_resource_abi heartgold/test_resource_abi.c
        "${gen4_common}/graphics/g2d/resource_native.c"
        "${native_root}/lib/NitroSystem/src/g2d_load.c"
        "${native_root}/lib/NitroSystem/src/g2d_font_load.c"
        "${native_root}/lib/NitroSystem/src/g3d_model.c"
        "${native_root}/lib/NitroSystem/src/g3d_res_struct_accessor.c"
        SANITIZE LIBRARIES nitro_sdk)
    target_include_directories(test_resource_abi PRIVATE "${native_root}/lib/include" "${game_source}/include" "${PROJECT_SOURCE_DIR}" "${resource_fixtures}")
    target_compile_options(test_resource_abi PRIVATE "-idirafter${game_source}/lib/include")
    add_dependencies(test_resource_abi heartgold_native_headers resource_abi_fixtures)
    gen4_check(graphics native_g3_dictionary COMMAND test_resource_abi --models
        "${game_source}/files/demo/opening/gs_opening/gs_opening_00000103.NSBMD"
        "${game_source}/files/demo/opening/gs_opening/gs_opening_00000100.NSBMD"
        "${game_source}/files/demo/opening/gs_opening/gs_opening_00000097.NSBMD")
    gen4_check(game resource_abi COMMAND test_resource_abi "${resource_fixtures}")
    gen4_probe(sdk native_access test_native_access heartgold/test_native_access.c nitro_config
        wireless/native_access.c)
    target_compile_definitions(test_native_access PRIVATE "$<TARGET_PROPERTY:heartgold_main,COMPILE_DEFINITIONS>")
    target_include_directories(test_native_access PRIVATE
        "${PROJECT_SOURCE_DIR}/wireless"
        "$<TARGET_PROPERTY:heartgold_main,INCLUDE_DIRECTORIES>")
    target_compile_options(test_native_access PRIVATE
        "-idirafter${gen4_upstream}/pokeheartgold/lib/include")
    add_dependencies(test_native_access heartgold_native_headers)
endfunction()
