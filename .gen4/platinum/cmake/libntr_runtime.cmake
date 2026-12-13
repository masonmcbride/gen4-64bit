find_library(APPKIT AppKit REQUIRED)
find_library(QUARTZCORE QuartzCore REQUIRED)
find_library(AUDIOTOOLBOX AudioToolbox REQUIRED)
find_library(GAMECONTROLLER GameController REQUIRED)
add_library(hg_desktop STATIC hardware_drivers/os/desktop.mm)
target_compile_features(hg_desktop PRIVATE cxx_std_17)
target_compile_options(hg_desktop PRIVATE -fobjc-arc)
target_link_libraries(hg_desktop PUBLIC native_host "${APPKIT}" "${QUARTZCORE}"
    "${AUDIOTOOLBOX}" "${GAMECONTROLLER}" "${METAL}")

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${shader}")
file(READ "${shader}" HG_METAL_SHADER_SOURCE)
configure_file(hardware_drivers/metal/shader.h.in "${metal_dir}/hg_ds_graphics_shader.h" @ONLY)
set(metal_library_header "${metal_dir}/hg_ds_graphics_library.h")
ntr_generate(embed-metal "${metal_dir}/ds_graphics.metallib" "${metal_library_header}")
add_library(hg_g3_metal STATIC hardware_drivers/metal/g3_metal.mm
    hardware_drivers/metal/lighting_capture.cpp "${metal_library_header}")
target_include_directories(hg_g3_metal PUBLIC hardware_drivers/metal
    PRIVATE hardware_drivers/os "${metal_dir}")
target_compile_features(hg_g3_metal PRIVATE cxx_std_17)
target_compile_options(hg_g3_metal PRIVATE $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>)
target_link_libraries(hg_g3_metal PUBLIC hg_desktop "${METAL}" "${FOUNDATION}")

set(sim_root "${ntr_source}/libraries/sim")
set(sim7_root "${ntr_source}/libraries/sim7")
set(native_sdk "${PROJECT_BINARY_DIR}/native-sdk")
ntr_generate(g3-math "${sim_root}/src/native/g3_math.c" "${native_sdk}/g3_math.c")
ntr_generate(g3-state "${sim_root}/src/native/g3_state.cpp" "${native_sdk}/g3_state.cpp")
ntr_generate(sim-frame "${sim_root}/src/native/sim_frame.cpp" "${native_sdk}/sim_frame.cpp")
ntr_generate(g2-frame "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_frame.cpp")
ntr_generate(g2-reference "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_reference.cpp")
ntr_generate(palette-decoder "${sim_root}/src/sim_g2.cpp" "${native_sdk}/sim_g2.cpp")
ntr_generate(sound-capture "${sim_root}/src/sim_audio.cpp" "${native_sdk}/sim_audio.cpp")

ntr_library(ntr_sim_state
    "${sim_root}/src/sim_vars.c"
    "${sim_root}/src/sim_assert.c"
    "${sim_root}/src/queue.c"
    "${native_sdk}/g3_math.c"
    "${native_sdk}/g3_state.cpp"
    "${sim_root}/src/native/g3_commands.cpp"
    "${native_sdk}/sim_frame.cpp"
    "${native_sdk}/g2_frame.cpp"
    "${native_sdk}/sim_g2.cpp"
    "${native_sdk}/sim_audio.cpp"
    "${sim_root}/src/blip-buf/blip_buf.c"
    "${sim_root}/src/sim_g3_CommandProcessor.cpp"
    "${sim7_root}/src/snd/snd_channel.c"
    "${sim7_root}/src/snd/snd_seq.c"
    "${sim7_root}/src/snd/snd_exchannel.c"
    "${gen4_shared}/audio/native_audio.cpp"
    "${gen4_shared}/audio/sim_sound_state.cpp"
    hardware_drivers/firmware/pxi.c
    "${gen4_shared}/firmware/nvram.c")
target_include_directories(ntr_sim_state PRIVATE
    "${sim7_root}/include" "${sim_root}/include" "${sim_root}/src/native"
    "${sim_root}/src" "${gen4_shared}/audio")
target_compile_features(ntr_sim_state PRIVATE cxx_std_17)
set_source_files_properties("${gen4_shared}/audio/native_audio.cpp"
    PROPERTIES COMPILE_DEFINITIONS GEN4_AUDIO_CAPTURE)
set_source_files_properties("${native_sdk}/g2_frame.cpp" "${native_sdk}/sim_g2.cpp"
    PROPERTIES COMPILE_OPTIONS "-O2")
target_link_libraries(ntr_sim_state PUBLIC hg_g3_metal)
target_link_libraries(nitro_sdk INTERFACE ntr_sim_state)

add_executable(test_g3_native "${gen4_tests}/test_g3_native.cpp")
target_link_libraries(test_g3_native PRIVATE nitro_sdk)
target_compile_options(test_g3_native PRIVATE -UNDEBUG)
add_test(NAME native_g3_commands_metal COMMAND test_g3_native)

add_executable(test_g2_metal_equivalence "${gen4_tests}/test_g2_metal_equivalence.cpp" "${native_sdk}/g2_reference.cpp")
target_include_directories(test_g2_metal_equivalence PRIVATE "${sim_root}/include" "${sim_root}/src/native")
target_compile_options(test_g2_metal_equivalence PRIVATE -O2 -UNDEBUG)
target_link_libraries(test_g2_metal_equivalence PRIVATE nitro_sdk)
add_test(NAME native_g2_metal_equivalence COMMAND test_g2_metal_equivalence)

add_executable(test_native_mixer tests/test_native_mixer.cpp)
target_compile_options(test_native_mixer PRIVATE -UNDEBUG)
target_link_libraries(test_native_mixer PRIVATE nitro_sdk)
add_test(NAME native_mixer COMMAND test_native_mixer)

add_executable(test_native_cartridge_storage tests/test_native_cartridge_storage.c)
target_compile_options(test_native_cartridge_storage PRIVATE -UNDEBUG)
target_link_libraries(test_native_cartridge_storage PRIVATE native_host)
add_test(NAME native_cartridge_storage COMMAND test_native_cartridge_storage "${PROJECT_BINARY_DIR}")

add_executable(test_native_rom_fs tests/test_native_rom_fs.c)
target_compile_options(test_native_rom_fs PRIVATE -UNDEBUG)
target_link_libraries(test_native_rom_fs PRIVATE nitro_sdk overlay_native)
add_test(NAME native_rom_fs COMMAND test_native_rom_fs "${PROJECT_BINARY_DIR}")

add_executable(test_native_backup "${gen4_tests}/test_native_backup.c")
target_compile_options(test_native_backup PRIVATE -UNDEBUG)
target_link_libraries(test_native_backup PRIVATE nitro_sdk)
add_test(NAME native_backup COMMAND test_native_backup "${PROJECT_BINARY_DIR}")
set_tests_properties(native_rom_fs native_backup PROPERTIES TIMEOUT 20)
