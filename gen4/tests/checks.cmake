include_guard(GLOBAL)
enable_testing()
add_custom_target(gen4_checks)

function(gen4_check group name)
    add_test(NAME "${name}" ${ARGN})
    set_tests_properties("${name}" PROPERTIES LABELS "${group}" TIMEOUT 30)
    if(TARGET "${ARGV3}")
        add_dependencies(gen4_checks "${ARGV3}")
        get_target_property(kind "${ARGV3}" TYPE)
        if(kind STREQUAL "EXECUTABLE" AND "${ARGV3}" MATCHES "^(test_|local_plaza_join_probe)")
            set_property(TARGET "${ARGV3}" PROPERTY EXCLUDE_FROM_ALL TRUE)
            target_compile_options("${ARGV3}" PRIVATE -UNDEBUG)
        endif()
    endif()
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

function(gen4_profile_test)
    if(TARGET heartgold)
        set(profile_game heartgold)
    else()
        set(profile_game platinum)
    endif()
    add_dependencies(gen4_checks ${profile_game})
    gen4_check(storage profile_lifecycle COMMAND "${Python3_EXECUTABLE}" -B "${gen4_tests}/run.py" --profile
        "$<TARGET_FILE:${profile_game}>" "${profile_game}" "${PROJECT_BINARY_DIR}")
endfunction()

function(gen4_shared_checks game)
    gen4_check(build port_independence COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_tests}/run.py" --port-graph "${game}" "${PROJECT_BINARY_DIR}")

    function(gen4_probe group name target file library)
        add_executable(${target} "${gen4_tests}/${file}" ${ARGN})
        target_link_libraries(${target} PRIVATE ${library})
        gen4_check(${group} ${name} COMMAND ${target})
    endfunction()

    gen4_probe(sdk native_qsort test_qsort test_qsort.c ntr_math)
    gen4_probe(sdk sdk_interfaces test_sdk_interfaces test_sdk_interfaces.c nitro_sdk)
    gen4_probe(sdk native_host test_host test_host.c native_host)
    gen4_probe(audio native_mixer test_native_mixer test_native_mixer.cpp nitro_sdk)
    gen4_probe(graphics real_metal_raster test_metal_raster test_metal_raster.c hg_metal_raster)
    gen4_probe(graphics native_g3_commands_metal test_g3_native test_g3_native.cpp nitro_sdk)
    gen4_probe(graphics native_g2_metal_equivalence test_g2_metal_equivalence
        test_g2_metal_equivalence.cpp nitro_sdk "${native_sdk}/g2_reference.cpp")
    target_include_directories(test_g2_metal_equivalence PRIVATE "${sim_root}/include" "${sim_root}/src/native")
    target_compile_features(test_g2_metal_equivalence PRIVATE cxx_std_17)
    target_compile_options(test_g2_metal_equivalence PRIVATE -O2)
    set_tests_properties(native_host PROPERTIES TIMEOUT 10)

    add_executable(test_storage "${gen4_tests}/storage.c")
    target_link_libraries(test_storage PRIVATE nitro_sdk)
    gen4_check(sdk overlay_disk_format COMMAND test_storage disk)
    gen4_check(storage native_backup COMMAND test_storage backup "${PROJECT_BINARY_DIR}")
    gen4_check(storage native_rom_fs COMMAND test_storage rom "${PROJECT_BINARY_DIR}")
    gen4_check(storage native_cartridge_storage COMMAND test_storage cartridge "${PROJECT_BINARY_DIR}")
    set_tests_properties(native_rom_fs native_backup PROPERTIES TIMEOUT 20)
    if(game STREQUAL "platinum")
        target_compile_definitions(test_native_mixer PRIVATE GEN4_AUDIO_CAPTURE)
        target_compile_definitions(test_storage PRIVATE HG_CARTRIDGE_PLATINUM)
        target_link_libraries(test_storage PRIVATE overlay_native)
    else()
        set_target_properties(test_metal_raster PROPERTIES LINKER_LANGUAGE OBJCXX)
    endif()
endfunction()

function(gen4_platinum_checks)
    gen4_shared_checks(platinum)
    add_executable(test_sdk_crc "${gen4_tests}/strings.c")
    target_compile_definitions(test_sdk_crc PRIVATE GEN4_SDK_CRC)
    target_link_libraries(test_sdk_crc PRIVATE ntr_math)
    gen4_check(sdk sdk_crc COMMAND test_sdk_crc)

    add_library(overlay_native_image SHARED EXCLUDE_FROM_ALL "${gen4_tests}/overlay.c")
    add_library(overlay_unsupported_image SHARED EXCLUDE_FROM_ALL "${gen4_tests}/overlay.c")
    add_dependencies(gen4_checks overlay_native_image overlay_unsupported_image)
    target_compile_definitions(overlay_unsupported_image PRIVATE UNSUPPORTED_CONSTRUCTOR)
    add_executable(test_overlay_native "${gen4_tests}/test_overlay_native.c")
    target_link_libraries(test_overlay_native PRIVATE overlay_native)
    gen4_check(startup native_overlay_lifecycle COMMAND test_overlay_native
        $<TARGET_FILE:overlay_native_image> $<TARGET_FILE:overlay_unsupported_image>)

    add_executable(test_guest32_overlay_registration "${gen4_tests}/test_guest32_overlay_registration.c")
    target_link_libraries(test_guest32_overlay_registration PRIVATE guest32)
    gen4_check(compiler guest32_overlay_registration COMMAND test_guest32_overlay_registration)

    # The original translation units need only Nitro types and their assertion
    # declarations from the Nintendo DS project PCH. Keep assertions enabled.
    add_library(platinum_charcode STATIC
        "${game_source}/src/charcode.c"
        "${game_source}/src/charcode_util.c")
    target_include_directories(platinum_charcode PUBLIC "${game_source}/include")
    target_link_libraries(platinum_charcode PUBLIC nitro_config)
    target_compile_definitions(platinum_charcode PRIVATE SDK_DATA_ONLY PM_KEEP_ASSERTS)
    target_compile_options(platinum_charcode PRIVATE
        "SHELL:-include nitro/types.h" "SHELL:-include global/assert.h")

    add_executable(test_platinum_charcode "${gen4_tests}/strings.c")
    target_compile_definitions(test_platinum_charcode PRIVATE GEN4_PLATINUM)
    target_link_libraries(test_platinum_charcode PRIVATE platinum_charcode)
    gen4_check(game platinum_charcode COMMAND test_platinum_charcode)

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
    set(guest_charcode_dir "${PROJECT_BINARY_DIR}/guest32-charcode")
    file(CONFIGURE OUTPUT "${guest_charcode_dir}/charcode_util.c" CONTENT "@guest_charcode_source@" @ONLY)
    get_target_property(guest_llvm_tools guest32-lower GEN4_LLVM_TOOLS_DIR)

    add_custom_command(OUTPUT "${guest_charcode_dir}/arm.ll"
        COMMAND "${guest_llvm_tools}/clang" --target=armv5te-none-eabi -ffreestanding -fno-builtin -O0
            -fsigned-char -fno-short-enums -Xclang -disable-O0-optnone -Xclang -disable-llvm-passes
            -DSDK_DATA_ONLY -DSDK_32BIT -I "${ntr_source}/include" -I "${game_source}/include"
            -include nitro/types.h -MD -MF "${guest_charcode_dir}/arm.d"
            -S -emit-llvm "${guest_charcode_dir}/charcode_util.c" -o "${guest_charcode_dir}/arm.ll"
        DEPENDS "${guest_charcode_dir}/charcode_util.c"
        DEPFILE "${guest_charcode_dir}/arm.d"
        VERBATIM)
    add_custom_command(OUTPUT "${guest_charcode_dir}/charcode.o"
        COMMAND guest32-lower "${guest_charcode_dir}/arm.ll" "${guest_charcode_dir}/arm64.ll"
            --prefix g32_ --entry CharCode_Copy --entry CharCode_Length --entry CharCode_Compare
        COMMAND "${guest_llvm_tools}/clang" --target=arm64-apple-macosx14.0.0 -O2 -c "${guest_charcode_dir}/arm64.ll"
            -o "${guest_charcode_dir}/charcode.o"
        DEPENDS guest32-lower "${guest_charcode_dir}/arm.ll"
        BYPRODUCTS "${guest_charcode_dir}/arm64.ll"
        VERBATIM)
    add_executable(test_guest32_charcode "${gen4_tests}/strings.c" "${guest_charcode_dir}/charcode.o")
    target_compile_definitions(test_guest32_charcode PRIVATE GEN4_PLATINUM GEN4_GUEST)
    target_link_libraries(test_guest32_charcode PRIVATE platinum_charcode)
    gen4_check(compiler guest32_charcode COMMAND test_guest32_charcode)

    gen4_check(storage platinum_matching_cartridge COMMAND test_storage cartridge
        "${PROJECT_BINARY_DIR}" "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds")

    add_executable(test_memory "${gen4_tests}/memory.c"
        "${game_source}/src/heap.c" "${game_source}/src/character_sprite.c")
    target_compile_definitions(test_memory PRIVATE ${platinum_compile_definitions})
    target_include_directories(test_memory PRIVATE "${ntr_source}/include"
        "${PROJECT_BINARY_DIR}/include" ${platinum_compile_includes} "${gen4_common}/graphics/g2d")
    target_precompile_headers(test_memory PRIVATE "${game_source}/include/pch/global_pch.h")
    target_compile_options(test_memory PRIVATE -ivfsoverlay "${game_compile_dir}/vfs.json")
    target_link_libraries(test_memory PRIVATE platinum_libnnsg2d platinum_libnnsfnd nitro_sdk)
    gen4_check(sdk platinum_nitrosystem_heap COMMAND test_memory nitrosystem_heap)
    foreach(regression game_heap character_sprite)
        gen4_check(game "platinum_${regression}" COMMAND test_memory "${regression}")
    endforeach()

    add_executable(test_radio "${gen4_tests}/network.c" "${wm_header}" "${wm_ack_object}")
    target_include_directories(test_radio PRIVATE "${wm_include}")
    target_compile_definitions(test_radio PRIVATE HG_USE_ORIGINAL_WM)
    target_compile_options(test_radio PRIVATE "-idirafter${gen4_middleware_root}/lib/NitroSDK/include")
    target_link_libraries(test_radio PRIVATE platinum_shared_runtime guest32 nitro_sdk)
    foreach(check wm_data_sharing arm7_wm_ack)
        gen4_check(network platinum_${check} COMMAND test_radio "${check}")
    endforeach()

    add_executable(test_network "${gen4_tests}/network.c" "${wfc_nas_time}")
    target_compile_definitions(test_network PRIVATE RTC_GetDateTime=Test_ReadClock)
    target_include_directories(test_network PRIVATE "${wfc_host}" "${wfc_setup_host}"
        ${nas_sdk_includes} "${game_source}/lib/crypto/include" ${platinum_compile_includes})
    target_link_libraries(test_network PRIVATE platinum_libsoc platinum_libdwcauth platinum_wfc_state
        platinum_wfc_setup_sources platinum_libnnsfnd platinum_shared_runtime overlay_native nitro_sdk)
    foreach(check native_soc wfc_wds wfc_state)
        gen4_check(network platinum_${check} COMMAND test_network "${check}")
    endforeach()
    set_tests_properties(platinum_native_soc PROPERTIES TIMEOUT 15)
    gen4_check(storage platinum_wfc_archive COMMAND test_network wfc_archive
        "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds"
        "${PLATINUM_DS_BUILD}/res/prebuilt/dwc/utility.bin")
    set_tests_properties(platinum_wfc_archive PROPERTIES TIMEOUT 20)

    add_executable(test_http "${gen4_tests}/http.c")
    target_include_directories(test_http PRIVATE "${gen4_common}/wireless" "${nas_include}" ${nas_sdk_includes})
    target_compile_options(test_http PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
    target_link_libraries(test_http PRIVATE platinum_libdwcauth platinum_libdwcnd nitro_sdk)
    foreach(operation auth download)
        gen4_check(network platinum_wfc_${operation} COMMAND test_http "${operation}")
        set_tests_properties(platinum_wfc_${operation} PROPERTIES TIMEOUT 20)
    endforeach()

    add_executable(test_platinum_wfc_http "${gen4_tests}/test_native_http.c")
    target_link_libraries(test_platinum_wfc_http PRIVATE platinum_libsoc)
    gen4_check(network platinum_wfc_http COMMAND test_platinum_wfc_http)
    set_tests_properties(platinum_wfc_http PROPERTIES TIMEOUT 20)

    gen4_check(build workspace_layout COMMAND "${Python3_EXECUTABLE}" -B "${gen4_tests}/run.py" --workspace)


    add_dependencies(gen4_checks platinum_link_check)
    gen4_profile_test()
endfunction()
