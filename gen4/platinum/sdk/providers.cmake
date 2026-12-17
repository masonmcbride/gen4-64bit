function(platinum_shared_headers target)
    target_compile_definitions(${target} PRIVATE HEARTGOLD ENGLISH HG_USE_ORIGINAL_WM HG_NATIVE_NNSYS_DATA
        OS_IE_HBLANK=OS_IE_H_BLANK OS_IE_VBLANK=OS_IE_V_BLANK)
    target_include_directories(${target} PRIVATE
        "${wm_include}" "${game_plan}/shared/lib/include"
        "${gen4_common}" "${gen4_common}/graphics" "${gen4_common}/runtime" "${gen4_common}/wireless"
        "$<$<COMPILE_LANGUAGE:C>:${gen4_middleware_root}/include>" "${gen4_middleware_root}/include/library"
        "$<$<COMPILE_LANGUAGE:C>:${gen4_middleware_root}/lib/NitroSDK/include>")
    target_compile_options(${target} PRIVATE
        "$<$<COMPILE_LANGUAGE:C>:-include${game_plan}/shared/lib/NitroDWC/src/tree-iterator4.h>")
    add_dependencies(${target} platinum_shared_runtime)
endfunction()

function(platinum_wireless_data)
    set(driver "${PROJECT_SOURCE_DIR}/overlays/providers.py")
    set(data "${game_compile_dir}/providers/network.S")
    add_library(platinum_network_abi OBJECT "${game_plan}/shared/abi.c")
    target_link_libraries(platinum_network_abi PRIVATE nitro_config)
    target_include_directories(platinum_network_abi PRIVATE "${ntr_source}/include" "${sdk_headers}")
    platinum_shared_headers(platinum_network_abi)
    target_compile_options(platinum_network_abi PRIVATE "-idirafter${gen4_middleware_root}/lib/include")
    add_custom_command(OUTPUT "${data}"
        COMMAND "${Python3_EXECUTABLE}" -B "${driver}" "${gen4_middleware_root}"
            "$<TARGET_OBJECTS:platinum_network_abi>" "${data}" "${CMAKE_SYSTEM_NAME}"
        DEPENDS platinum_network_abi $<TARGET_OBJECTS:platinum_network_abi> "${driver}"
            "${gen4_assembly_script}" "${gen4_nitro_wireless}" VERBATIM)
    target_sources(platinum_libsoc PRIVATE "${data}")
endfunction()

function(platinum_shared_runtime_sources)
    set(storage "${game_compile_dir}/providers/dwc_control.c")
    gen4_dwc_storage("${gen4_middleware_root}" control "${storage}")
    gen4_msl_sources(runtime "${game_compile_dir}/providers")
    target_sources(platinum_libdwcbase PRIVATE "${storage}" ${runtime} sdk/shared.c
        "${gen4_middleware_root}/lib/MSL_C/src/msl_assert.c")
    target_compile_definitions(platinum_libnnssnd PRIVATE _0210D750=SNDi_DecibelTable)
endfunction()
