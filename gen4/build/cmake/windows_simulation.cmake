set(sim_root "${ntr_source}/libraries/sim")
set(sim7_root "${ntr_source}/libraries/sim7")
set(native_sdk "${GEN4_GENERATED}/sdk")
gen4_simulation_sources()

set(sim_audio "${sim_root}/src/sim_audio.cpp")
if(GEN4_GAME STREQUAL "platinum")
    ntr_generate(sound-capture "${sim_audio}" "${native_sdk}/sim_audio.cpp")
    set(sim_audio "${native_sdk}/sim_audio.cpp")
endif()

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
    "${sim_audio}"
    "${sim_root}/src/blip-buf/blip_buf.c"
    "${sim_root}/src/sim_g3_CommandProcessor.cpp"
    "${sim7_root}/src/snd/snd_channel.c"
    "${sim7_root}/src/snd/snd_seq.c"
    "${sim7_root}/src/snd/snd_exchannel.c"
    "${gen4_common}/graphics/metal/lighting_capture.cpp"
    "${gen4_common}/firmware/nvram.c"
    "${gen4_common}/audio/pxi.c"
    "${gen4_common}/audio/native_audio.cpp")
target_compile_features(ntr_sim_state PRIVATE cxx_std_17)
target_include_directories(ntr_sim_state PRIVATE
    "${sim7_root}/include" "${sim_root}/include" "${sim_root}/src/native"
    "${sim_root}/src" "${gen4_common}/audio"
    "${gen4_common}/graphics/metal")
target_link_libraries(nitro_sdk INTERFACE ntr_sim_state ntr_vulkan_ds)
target_link_libraries(ntr_sim_state PUBLIC ntr_windows_desktop)
if(GEN4_GAME STREQUAL "platinum")
    set_source_files_properties("${gen4_common}/audio/native_audio.cpp"
        PROPERTIES COMPILE_DEFINITIONS GEN4_AUDIO_CAPTURE)
else()
    target_sources(ntr_sim_state PRIVATE wireless/native_wireless.c)
endif()
