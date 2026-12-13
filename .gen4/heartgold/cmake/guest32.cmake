set(hg_cmake_dir "${CMAKE_CURRENT_LIST_DIR}")
# Original-image compiler admission. Partial function objects never become image
# providers: the complete-member target must succeed before representation review.
set(LLVM_DIR "${HEARTGOLD_GUEST32_LLVM_DIR}")
set(GUEST32_GAME_BINARY_DIR "${PROJECT_BINARY_DIR}")
add_subdirectory("${PROJECT_SOURCE_DIR}/compiler/guest32" "${PROJECT_BINARY_DIR}/guest32-compiler")
get_target_property(guest32_tools guest32-lower HG_LLVM_TOOLS_DIR)
# wm_guest32.cmake
# Whole original member, isolated until WM's guest32 providers are resolved.
set(wm_guest32_dir "${PROJECT_BINARY_DIR}/wm-guest32")
set(wm_guest32_driver "${hg_cmake_dir}/wl_arm7_guest32.py")
add_custom_command(OUTPUT "${wm_guest32_dir}/complete.stamp"
    BYPRODUCTS "${wm_guest32_dir}/wm_requests.o"
        "${wm_guest32_dir}/wm_guest32_layout.h" "${wm_guest32_dir}/wm_guest32_api.h"
        "${wm_guest32_dir}/layout-probe.c" "${wm_guest32_dir}/layout32.log"
        "${wm_guest32_dir}/layout64.log"
        "${wm_guest32_dir}/original.ll" "${wm_guest32_dir}/lowered.ll"
        "${wm_guest32_dir}/abi.json" "${wm_guest32_dir}/native.ll"
        "${wm_guest32_dir}/commands.json" "${wm_guest32_dir}/evidence.json"
        "${wm_guest32_dir}/field-table.md"
        "${wm_guest32_dir}/definitions.txt" "${wm_guest32_dir}/imports.txt"
    COMMAND "${Python3_EXECUTABLE}" -B "${wm_guest32_driver}" --task wm_guest32
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}"
        --out "${wm_guest32_dir}" --llvm-bin "${guest32_tools}"
        --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS guest32-lower fx_constants "${wm_guest32_driver}"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${game_source}/lib/NitroSDK/src/wm_requests.c"
        "${game_source}/lib/include/nitro/wm/wm_internal.h"
    DEPFILE "${wm_guest32_dir}/wm.d" VERBATIM)
add_custom_target(heartgold_wm_guest32_sources DEPENDS "${wm_guest32_dir}/complete.stamp")
add_custom_command(OUTPUT "${wm_guest32_dir}/providers.stamp"
    BYPRODUCTS "${wm_guest32_dir}/wm_core.o" "${wm_guest32_dir}/core.ll"
        "${wm_guest32_dir}/core.native.ll" "${wm_guest32_dir}/core.json"
        "${wm_guest32_dir}/core-catalog.json" "${wm_guest32_dir}/providers.json"
        "${wm_guest32_dir}/provider-commands.json" "${wm_guest32_dir}/state-template.h"
        "${wm_guest32_dir}/core-definitions.txt" "${wm_guest32_dir}/core-imports.txt"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/wl_arm7_guest32.py" --task wm_guest32_providers
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}" --out "${wm_guest32_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS "${wm_guest32_dir}/complete.stamp" guest32-lower
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${game_source}/lib/NitroSDK/src/wm_core.c"
        "${game_source}/lib/asm/nitro_sdk_data.s"
    DEPFILE "${wm_guest32_dir}/core.d" VERBATIM)
add_custom_target(heartgold_wm_guest32_providers DEPENDS "${wm_guest32_dir}/providers.stamp")
set_source_files_properties("${wm_guest32_dir}/wm_requests.o" PROPERTIES
    GENERATED TRUE EXTERNAL_OBJECT TRUE)
set_source_files_properties("${wm_guest32_dir}/wm_core.o" PROPERTIES
    GENERATED TRUE EXTERNAL_OBJECT TRUE)
add_library(heartgold_wm_guest32_audit STATIC EXCLUDE_FROM_ALL
    "${wm_guest32_dir}/wm_requests.o" "${wm_guest32_dir}/wm_core.o")
set_target_properties(heartgold_wm_guest32_audit PROPERTIES LINKER_LANGUAGE C)
add_dependencies(heartgold_wm_guest32_audit heartgold_wm_guest32_sources heartgold_wm_guest32_providers)
add_library(heartgold_wm_guest32_services STATIC EXCLUDE_FROM_ALL
    "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/wm_guest32_services.c")
target_include_directories(heartgold_wm_guest32_services PRIVATE "${wm_guest32_dir}")
target_link_libraries(heartgold_wm_guest32_services PRIVATE nitro_sdk)
add_dependencies(heartgold_wm_guest32_services heartgold_wm_guest32_sources)
add_executable(test_wm_guest32_services EXCLUDE_FROM_ALL
    "${PROJECT_SOURCE_DIR}/tests/test_wm_guest32_services.c"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32.c")
target_include_directories(test_wm_guest32_services PRIVATE
    "${PROJECT_SOURCE_DIR}/hardware_drivers" "${wm_guest32_dir}")
target_link_libraries(test_wm_guest32_services PRIVATE heartgold_wm_guest32_services)
target_compile_options(test_wm_guest32_services PRIVATE -UNDEBUG
    -fsanitize=address,undefined -fno-sanitize-recover=all)
target_link_options(test_wm_guest32_services PRIVATE -fsanitize=address,undefined)
add_dependencies(test_wm_guest32_services heartgold_wm_guest32_sources)
heartgold_test_fixture(wm_guest32 heartgold_wm_guest32_audit test_wm_guest32_services)
hg_python_test(wm_guest32 test_wm_guest32.py
    --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}"
    --lowerer $<TARGET_FILE:guest32-lower>)
set_tests_properties(wm_guest32 PROPERTIES FIXTURES_REQUIRED wm_guest32)
add_test(NAME wm_guest32_services COMMAND test_wm_guest32_services)
set_tests_properties(wm_guest32_services PROPERTIES FIXTURES_REQUIRED wm_guest32)
hg_python_test(wm_guest32_provider_gate test_wm_guest32_providers.py
    --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}"
    --lowerer $<TARGET_FILE:guest32-lower>)
set_tests_properties(wm_guest32_provider_gate PROPERTIES FIXTURES_REQUIRED wm_guest32)


# Original ARM7 wireless compilation.
# Compile the original driver and retain ABI/symbol evidence.
set(wl_arm7_dir "${PROJECT_BINARY_DIR}/wl-arm7-guest32")
file(GLOB wl_arm7_sources CONFIGURE_DEPENDS
    "${game_source}/sub/lib/src/wl_*.c" "${game_source}/sub/lib/src/wmsp_*.c")
file(GLOB wl_arm7_recipes CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/compiler/guest32/*.py")
set(wl_arm7_outputs)
foreach(source IN LISTS wl_arm7_sources)
    get_filename_component(stem "${source}" NAME_WE)
    list(APPEND wl_arm7_outputs "${wl_arm7_dir}/${stem}.ll")
endforeach()
add_custom_command(OUTPUT "${wl_arm7_dir}/complete.stamp"
    BYPRODUCTS ${wl_arm7_outputs}
        "${wl_arm7_dir}/evidence.json" "${wl_arm7_dir}/image-evidence.json"
        "${wl_arm7_dir}/veneer-aliases.json" "${wl_arm7_dir}/wireless-audit.a"
        "${wl_arm7_dir}/arm32-layouts.json" "${wl_arm7_dir}/description.json"
        "${wl_arm7_dir}/linked.ll" "${wl_arm7_dir}/internal-veneers.ll"
        "${wl_arm7_dir}/native-abi.ll" "${wl_arm7_dir}/data.c"
        "${wl_arm7_dir}/image.ll" "${wl_arm7_dir}/lowered.ll"
        "${wl_arm7_dir}/catalog.json" "${wl_arm7_dir}/abi.json"
        "${wl_arm7_dir}/wireless.o" "${wl_arm7_dir}/data.o"
    COMMAND "${Python3_EXECUTABLE}" -B
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}"
        --out "${wl_arm7_dir}" --llvm-bin "${guest32_tools}"
        --lowerer $<TARGET_FILE:guest32-lower> --depfile "${wl_arm7_dir}/inputs.d"
    DEPENDS guest32-lower heartgold_native_headers fx_constants ${wl_arm7_sources} ${wl_arm7_recipes}
        "${fx_header}" "${Python3_EXECUTABLE}"
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        "${hg_cmake_dir}/native_data_ir.py"
        "${hg_cmake_dir}/native_sources.py"
        "${game_source}/sub/asm/wireless_rodata.s"
        "${game_source}/sub/lib/asm/wmsp_bss.s"
        "${game_source}/sub/asm/rtc_wvr_bss.s"
        "${guest32_tools}/clang" "${guest32_tools}/llvm-link"
        "${guest32_tools}/opt" "${guest32_tools}/llvm-ar" "${guest32_tools}/llvm-nm"
    DEPFILE "${wl_arm7_dir}/inputs.d"
    COMMENT "Compiling original ARM7 wireless image"
    VERBATIM)
add_custom_target(heartgold_wl_arm7_guest32 DEPENDS "${wl_arm7_dir}/complete.stamp")

heartgold_test_fixture(wireless_arm7_image heartgold_wl_arm7_guest32)
hg_python_test(wireless_arm7_image wireless/test_arm7_image.py --build "${PROJECT_BINARY_DIR}")
set_tests_properties(wireless_arm7_image PROPERTIES FIXTURES_REQUIRED wireless_arm7_image)

# Executable original ARM7 runtime. It is separate from provider admission:
# successful boot, IRQ/PXI ownership and scan execution are runtime gates.
set(arm7_runtime_dir "${PROJECT_BINARY_DIR}/wl-arm7-guest32/runtime")
add_custom_command(OUTPUT "${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o"
        "${arm7_runtime_dir}/dispatch.c" "${arm7_runtime_dir}/aliases.S" "${arm7_runtime_dir}/hw_masks.h"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/wl_arm7_guest32.py" --task wl_arm7_runtime
        --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS heartgold_wl_arm7_guest32 "${wl_arm7_dir}/evidence.json"
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        "${hg_cmake_dir}/wl_arm7_guest32.py"
        "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/arm7/boot.c"
        "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/arm7/providers.json"
    VERBATIM)
set_source_files_properties("${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o" PROPERTIES EXTERNAL_OBJECT TRUE GENERATED TRUE)
add_library(heartgold_arm7_runtime STATIC EXCLUDE_FROM_ALL
    "${PROJECT_SOURCE_DIR}/hardware_drivers/wireless/arm7/runtime.c"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/os/msl_arithmetic.c"
    "${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o"
    "${arm7_runtime_dir}/dispatch.c" "${arm7_runtime_dir}/aliases.S")
target_include_directories(heartgold_arm7_runtime PRIVATE "${PROJECT_SOURCE_DIR}/hardware_drivers" "${arm7_runtime_dir}")
target_link_libraries(heartgold_arm7_runtime PUBLIC nitro_sdk heartgold_guest32_runtime heartgold_guest32_context heartgold_guest32_mi)
target_link_libraries(heartgold PRIVATE heartgold_arm7_runtime)
target_compile_definitions(heartgold PRIVATE HG_ORIGINAL_ARM7_WIRELESS=1)
set(guest32_dir "${PROJECT_BINARY_DIR}/guest32-ovy0")
set(guest32_original "${game_source}/lib/NitroDWC/src/match_browse.c")
set(guest32_ir "${guest32_dir}/match_browse.ll")
set(guest32_native_ir "${guest32_dir}/native.ll")
set(guest32_abi "${PROJECT_BINARY_DIR}/guest32-abi/dwc.json")
add_custom_command(OUTPUT "${guest32_ir}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${guest32_dir}"
    COMMAND "${guest32_tools}/clang" -target armv5-apple-darwin
        -ffreestanding -fno-builtin -fsigned-char -fno-short-enums -std=gnu89
        -DSDK_ARM9 -DSDK_CODE_ARM -DSDK_FINALROM
        "-I${PROJECT_BINARY_DIR}/include" "-I${game_source}/include"
        "-I${game_source}/include/library" "-I${game_source}/lib/include"
        "-I${game_source}/lib/NitroSDK/include"
        -O0 -Xclang -disable-O0-optnone -Xclang -disable-llvm-passes
        -MD -MF "${guest32_ir}.d" -MT "${guest32_ir}"
        -S -emit-llvm "${guest32_original}" -o "${guest32_ir}"
    DEPENDS "${guest32_original}" fx_constants
    DEPFILE "${guest32_ir}.d" VERBATIM)
add_custom_command(OUTPUT "${guest32_native_ir}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${guest32_dir}"
    COMMAND "${guest32_tools}/clang" -O0 -S -emit-llvm
        "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_dwc.c" -o "${guest32_native_ir}"
        -MD -MF "${guest32_native_ir}.d" -MT "${guest32_native_ir}"
    DEPENDS "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_dwc.c"
    DEPFILE "${guest32_native_ir}.d" VERBATIM)
add_custom_target(heartgold_guest32_ovy0_ir DEPENDS "${guest32_ir}" "${guest32_native_ir}")
add_custom_command(OUTPUT "${guest32_dir}/match_browse.native.ll"
    COMMAND $<TARGET_FILE:guest32-lower> "${guest32_ir}" "${guest32_dir}/match_browse.native.ll"
        --abi "${guest32_abi}" --native-ir "${guest32_native_ir}" --prefix guest32_
    DEPENDS guest32-lower "${guest32_ir}" "${guest32_native_ir}" "${guest32_abi}" VERBATIM)
add_custom_command(OUTPUT "${guest32_dir}/match_browse.o"
    COMMAND "${CMAKE_C_COMPILER}" -O2 -c "${guest32_dir}/match_browse.native.ll"
        -o "${guest32_dir}/match_browse.o"
    DEPENDS "${guest32_dir}/match_browse.native.ll" VERBATIM)
# Whole-image admission is manifest complete. Never expose a partial archive.
set(guest32_image_inputs ${hg_original_image_OVY_0_inputs})
file(GLOB_RECURSE guest32_headers CONFIGURE_DEPENDS
    "${game_source}/include/*.h" "${game_source}/lib/include/*.h")
string(JOIN "\n" guest32_header_lines ${guest32_headers})
file(CONFIGURE OUTPUT "${PROJECT_BINARY_DIR}/guest32-header-inputs.txt"
    CONTENT "${guest32_header_lines}\n" @ONLY)
list(APPEND guest32_image_inputs "${PROJECT_BINARY_DIR}/guest32-header-inputs.txt")
set(guest32_image_dir "${PROJECT_BINARY_DIR}/guest32-ovy0-image")
set(guest32_driver "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py")
set(guest32_frontend_inputs
    "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
    "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
    "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
    "${hg_cmake_dir}/native_sources.py"
    "${hg_cmake_dir}/data/catalogue.json.gz")
add_custom_command(OUTPUT "${guest32_image_dir}/complete.stamp"
    BYPRODUCTS "${guest32_image_dir}/frontend-coverage.json" "${guest32_image_dir}/inline-identities.json" "${guest32_image_dir}/ownership-conflicts.json"
        "${guest32_image_dir}/compiler-catalog.hgc" "${guest32_image_dir}/compile-profile.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --game "${game_source}"
        --build "${PROJECT_BINARY_DIR}" --out "${guest32_image_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS guest32-lower guest32-codegen fx_constants "${game_source}/main.lsf" ${guest32_image_inputs} ${guest32_headers}
        "${guest32_driver}" ${guest32_frontend_inputs} "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${game_source}/lib/NitroDWC/src/available_check_poll.alias-map.json"
    DEPFILE "${guest32_image_dir}/image.d"
    VERBATIM)
add_custom_target(heartgold_guest32_ovy0 DEPENDS "${guest32_image_dir}/complete.stamp")

set(guest32_archive "${guest32_image_dir}/libheartgold_overlay_0.a")
add_custom_command(
    OUTPUT "${guest32_archive}"
    COMMAND "${Python3_EXECUTABLE}" -B
        "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py" --task archive
        --coverage "${guest32_image_dir}/coverage.json"
        --image-dir "${guest32_image_dir}"
        --archive "${guest32_archive}"
        --ar "${guest32_tools}/llvm-ar"
        --image-name OVY_0
    DEPENDS
        "${guest32_image_dir}/complete.stamp"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py"
    VERBATIM
)
add_custom_target(
    heartgold_guest32_ovy0_archive
    DEPENDS "${guest32_archive}"
)

add_custom_target(heartgold_guest32_ovy0_coverage
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --game "${game_source}"
        --build "${PROJECT_BINARY_DIR}" --out "${guest32_image_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower> --report-only
    DEPENDS guest32-lower guest32-codegen fx_constants VERBATIM)
add_custom_command(OUTPUT "${guest32_dir}/match_keys.functions.ll"
    COMMAND $<TARGET_FILE:guest32-lower> "${guest32_ir}" "${guest32_dir}/match_keys.functions.ll"
        --abi "${guest32_abi}" --native-ir "${guest32_native_ir}" --prefix guest32_
        --entry DWCi_GetNewMatchKeyID --entry DWCi_ClearMatchKeys
    DEPENDS guest32-lower "${guest32_ir}" "${guest32_native_ir}" "${guest32_abi}" VERBATIM)
add_custom_target(heartgold_guest32_match_keys ALL DEPENDS "${guest32_dir}/match_keys.functions.ll")
add_dependencies(heartgold_guest32_match_keys heartgold_overlay_native_sources)
hg_python_test(guest32_ovy0_pipeline test_guest32_bridge.py --build "${PROJECT_BINARY_DIR}/guest32-ovy0-tests"
    --game-build "${PROJECT_BINARY_DIR}" --llvm-config "${guest32_tools}/llvm-config"
    --lowerer $<TARGET_FILE:guest32-lower> --original-ir "${guest32_ir}")

# Host-side support for guest-addressed native ARM64 execution.
# Separate from original-image membership.
add_library(heartgold_guest32_runtime STATIC
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32.c"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_overlay.c")
enable_language(ASM)
add_library(heartgold_guest32_context STATIC
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_context.c"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_context.S")
add_library(heartgold_guest32_cache STATIC
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_cache.c")
target_link_libraries(heartgold_guest32_cache PUBLIC ntr_os)
set_target_properties(heartgold_guest32_runtime PROPERTIES
    C_STANDARD 11
    C_STANDARD_REQUIRED YES)

heartgold_test_fixture(guest32_callbacks guest32-lower test_os heartgold_guest32_runtime)
hg_python_test(guest32_original_callbacks test_guest32_callbacks.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
set_tests_properties(guest32_original_callbacks PROPERTIES FIXTURES_REQUIRED guest32_callbacks)
hg_python_test(guest32_whole_program_projection test_whole_program.py)
hg_python_test(guest32_call_results test_guest32_call_results.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
add_custom_target(heartgold_whole_program_plan
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py" --task whole_program
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}"
        --out "${PROJECT_BINARY_DIR}/whole-program/plan.json"
    BYPRODUCTS "${PROJECT_BINARY_DIR}/whole-program/plan.json"
    DEPENDS heartgold_guest32_provider_closure
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
    VERBATIM)

hg_python_test(guest32_incremental test_guest32_incremental.py)
set_tests_properties(guest32_incremental PROPERTIES
    ENVIRONMENT "HEARTGOLD_TEST_BINARY_DIR=${PROJECT_BINARY_DIR}")
hg_python_test(guest32_provider_catalog test_guest32_extra_roots.py
    --build "${PROJECT_BINARY_DIR}" --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_image_execution test_guest32_image.py
    --build "${PROJECT_BINARY_DIR}" --image-dir "${guest32_image_dir}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_ds_execution test_guest32_ds.py
    --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}"
    --lowerer $<TARGET_FILE:guest32-lower>)

# Complete original main-image provider members, retaining the guest ABI.
function(heartgold_guest_provider name member)
    set(dir "${PROJECT_BINARY_DIR}/guest32-${name}")
    string(REGEX REPLACE "\\.o$" ".c" source "${member}")
    add_custom_command(OUTPUT "${dir}/provider.a" "${dir}/providers.json"
        BYPRODUCTS "${dir}/provider.o" "${dir}/guest.ll" "${dir}/native.ll"
            "${dir}/abi.json" "${dir}/native-abi.ll" "${dir}/description.json" "${dir}/headers.json"
            "${dir}/guest.ll.d" "${dir}/guest.ll.receipt.json" "${dir}/native.ll.receipt.json"
            "${dir}/provider.o.receipt.json" "${dir}/provider.d"
        COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py" --task member
            --game "${game_source}" --build "${PROJECT_BINARY_DIR}" --out "${dir}"
            --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
            --owner main --member "${member}"
        DEPENDS guest32-lower guest32-codegen fx_constants "${game_source}/${source}" "${game_source}/main.lsf"
            "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py"
            "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
            "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        DEPFILE "${dir}/provider.d" VERBATIM)
    add_custom_target(heartgold_guest32_${name}_build DEPENDS "${dir}/provider.a" "${dir}/providers.json")
    add_library(heartgold_guest32_${name} STATIC IMPORTED GLOBAL)
    set_target_properties(heartgold_guest32_${name} PROPERTIES IMPORTED_LOCATION "${dir}/provider.a")
    add_dependencies(heartgold_guest32_${name} heartgold_guest32_${name}_build)
    target_link_libraries(heartgold PRIVATE heartgold_guest32_${name})
endfunction()
heartgold_guest_provider(account lib/NitroDWC/src/dwc_account.o)
heartgold_guest_provider(crc lib/NitroSDK/src/math/MATH_crc.o)
heartgold_guest_provider(std lib/NitroSDK/src/std_string.o)
target_link_libraries(heartgold PRIVATE heartgold_guest32_runtime)

set(guest38_dir "${PROJECT_BINARY_DIR}/guest32-ovy38-image")
set(guest38_inputs ${hg_original_image_OVY_38_inputs})
add_custom_command(OUTPUT "${guest38_dir}/complete.stamp"
    BYPRODUCTS "${guest38_dir}/frontend-coverage.json" "${guest38_dir}/inline-identities.json" "${guest38_dir}/ownership-conflicts.json"
        "${guest38_dir}/compiler-catalog.hgc" "${guest38_dir}/compile-profile.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --image OVY_38 --game "${game_source}"
        --build "${PROJECT_BINARY_DIR}" --out "${guest38_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS guest32-lower guest32-codegen fx_constants "${game_source}/main.lsf" ${guest38_inputs}
        "${guest32_driver}" ${guest32_frontend_inputs} "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
    DEPFILE "${guest38_dir}/image.d" VERBATIM)
add_custom_command(OUTPUT "${guest38_dir}/libheartgold_overlay_38.a"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py" --task archive
        --coverage "${guest38_dir}/coverage.json" --image-dir "${guest38_dir}"
        --archive "${guest38_dir}/libheartgold_overlay_38.a" --ar "${guest32_tools}/llvm-ar" --image-name OVY_38
    DEPENDS "${guest38_dir}/complete.stamp" "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py" VERBATIM)
add_custom_target(heartgold_guest32_ovy38_archive DEPENDS "${guest38_dir}/libheartgold_overlay_38.a")

# Separate objects retain lazy extraction of CPS and VCT providers.
set(hg_scalar_objects)
foreach(kind IN ITEMS CPS_RETURN CPS_ARGS VCT)
    add_library(hg_bridge_${kind} OBJECT "${PROJECT_SOURCE_DIR}/compiler/guest32/bridges.c")
    target_compile_definitions(hg_bridge_${kind} PRIVATE HG_BRIDGE_${kind})
    target_compile_options(hg_bridge_${kind} PRIVATE "-idirafter${game_source}/lib/include")
    target_include_directories(hg_bridge_${kind} PRIVATE "${native_root}/lib/include")
    add_dependencies(hg_bridge_${kind} heartgold_native_headers)
    target_link_libraries(hg_bridge_${kind} PRIVATE nitro_sdk)
    list(APPEND hg_scalar_objects $<TARGET_OBJECTS:hg_bridge_${kind}>)
endforeach()
add_library(heartgold_guest32_scalar_bridges STATIC ${hg_scalar_objects})
target_link_libraries(heartgold_guest32_scalar_bridges PRIVATE nitro_sdk)
add_library(heartgold_guest32_libc_memory STATIC "${PROJECT_SOURCE_DIR}/compiler/guest32/bridges.c")
target_include_directories(heartgold_guest32_libc_memory PRIVATE "${PROJECT_SOURCE_DIR}")
hg_python_test(guest32_closure_execution test_guest32_closure.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
add_custom_target(heartgold_guest32_link_diagnostics
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/guest32_closure.py"
        --build "${PROJECT_BINARY_DIR}" --compiler "${CMAKE_C_COMPILER}" --lowerer $<TARGET_FILE:guest32-lower>
        --diagnostic-stages
    DEPENDS heartgold_guest32_ovy0_archive heartgold_guest32_ovy38_archive
        heartgold_guest32_account_build heartgold_guest32_crc_build heartgold_guest32_runtime
        heartgold_guest32_std_build
        heartgold_guest32_scalar_bridges heartgold_guest32_libc_memory heartgold_overlay_link_contract
    VERBATIM)

# Original MI memory instructions in the existing shared guest representation.
# Keep the SDK_PORT byte-pattern clear and memcpy implementation out of this path.
set(guest_mi_source "${PROJECT_BINARY_DIR}/guest32-mi/mi_memory.c")
native_generate(guest-mi-memory "${game_source}/lib/NitroSDK/src/mi/mi_memory.c"
    "${guest_mi_source}" "${hg_cmake_dir}/native_data_ir.py")
add_library(heartgold_guest32_mi STATIC "${guest_mi_source}")
target_include_directories(heartgold_guest32_mi PRIVATE "${PROJECT_SOURCE_DIR}/hardware_drivers")
set(guest_mi_manifest "${PROJECT_BINARY_DIR}/guest32-mi/providers.json")
add_custom_command(OUTPUT "${guest_mi_manifest}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/native_data_ir.py" --task native_mi
        --source "${game_source}/lib/NitroSDK/src/mi/mi_memory.c"
        --archive $<TARGET_FILE:heartgold_guest32_mi> --out "${guest_mi_manifest}" --nm "${CMAKE_NM}"
    DEPENDS heartgold_guest32_mi "${hg_cmake_dir}/native_data_ir.py"
        "${game_source}/lib/NitroSDK/src/mi/mi_memory.c" VERBATIM)
add_custom_target(heartgold_guest32_mi_manifest DEPENDS "${guest_mi_manifest}")
target_link_libraries(heartgold PRIVATE heartgold_guest32_mi)
add_dependencies(heartgold_guest32_link_diagnostics heartgold_guest32_mi_manifest)
hg_python_test(guest32_mi_execution test_guest32_mi.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_std_execution test_guest32_std.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)

# Joint placement is separate from native image admission. Original overlay
# archives and explicit initializers retain their original ownership/lifetimes.
set(guest32_shared_dir "${PROJECT_BINARY_DIR}/guest32-shared")
set(guest32_shared_outputs "${guest32_shared_dir}/shared.json" "${guest32_shared_dir}/shared.d")
foreach(id IN ITEMS 0 38)
    set(dir "${guest32_shared_dir}/OVY_${id}")
    list(APPEND guest32_shared_outputs "${dir}/libheartgold_overlay_${id}.a"
        "${dir}/plan.json" "${dir}/image.json" "${dir}/coverage.json" "${dir}/frontend-coverage.json" "${dir}/inline-identities.json" "${dir}/ownership-conflicts.json" "${dir}/data-relocations.json"
        "${dir}/cross-unit-abi.json" "${dir}/complete.stamp" "${dir}/image.d" "${dir}/native-abi.ll")
    list(APPEND guest32_shared_outputs "${dir}/compiler-catalog.hgc" "${dir}/compile-profile.json")
    foreach(file IN ITEMS backend-profile.json lower-jobs.buffer lower-report.json lower-batch.log
            codegen-jobs.json codegen-report.json codegen-batch.log)
        list(APPEND guest32_shared_outputs "${dir}/${file}")
    endforeach()
    set(objects ${hg_original_image_OVY_${id}_objects})
    set(inputs ${hg_original_image_OVY_${id}_inputs})
    list(LENGTH objects count)
    math(EXPR last "${count}-1")
    foreach(i RANGE 0 ${last})
        list(GET objects ${i} obj)
        list(APPEND guest32_shared_outputs "${dir}/${obj}/native.o")
        if(obj IN_LIST hg_original_image_OVY_${id}_C_objects)
            foreach(file IN ITEMS guest.bc guest.bc.receipt.json guest.ll guest.ll.d frontend.log operations.json
                    abi.json native.ll native.ll.receipt.json lower.log native.o.receipt.json object.log)
                list(APPEND guest32_shared_outputs "${dir}/${obj}/${file}")
            endforeach()
        else()
            foreach(file IN ITEMS data.c data.d native.o.receipt.json object.log)
                list(APPEND guest32_shared_outputs "${dir}/${obj}/${file}")
            endforeach()
            # Section .bin dumps are diagnostics, not inputs to the emitted C
            # or archive. Empty declared sections intentionally emit no dump.
        endif()
    endforeach()
endforeach()
add_custom_command(OUTPUT "${guest32_shared_dir}/complete.stamp"
    BYPRODUCTS ${guest32_shared_outputs}
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py" --task shared
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}" --out "${guest32_shared_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    DEPENDS guest32-lower guest32-codegen fx_constants heartgold_native_headers ${guest32_image_inputs} ${guest38_inputs} ${guest32_headers}
        "${game_source}/main.lsf" "${guest32_driver}" ${guest32_frontend_inputs}
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/image.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${hg_cmake_dir}/native_data_ir.py"
        "${hg_cmake_dir}/data/catalogue.json.gz"
    DEPFILE "${guest32_shared_dir}/shared.d"
    VERBATIM)
add_custom_target(heartgold_guest32_shared DEPENDS "${guest32_shared_dir}/complete.stamp")
add_custom_target(heartgold_guest32_shared_link_diagnostics
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/guest32_closure.py"
        --build "${PROJECT_BINARY_DIR}" --compiler "${CMAKE_C_COMPILER}" --lowerer $<TARGET_FILE:guest32-lower>
        --diagnostic-stages
        --image-root "${guest32_shared_dir}" --out "${guest32_shared_dir}/links"
    DEPENDS heartgold_guest32_shared heartgold_guest32_account_build heartgold_guest32_crc_build
        heartgold_guest32_std_build heartgold_guest32_runtime heartgold_guest32_mi_manifest
        heartgold_guest32_scalar_bridges heartgold_guest32_libc_memory heartgold_overlay_link_contract
    VERBATIM)
heartgold_test_fixture(guest32_shared heartgold_guest32_shared heartgold_guest32_ovy38_archive
        heartgold_guest32_account_build heartgold_guest32_crc_build
        heartgold_guest32_std_build heartgold_guest32_mi_manifest)
hg_python_test(guest32_shared_execution test_guest32_shared.py --build "${PROJECT_BINARY_DIR}"
    --image-root "${guest32_shared_dir}" --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
set_tests_properties(guest32_shared_execution PROPERTIES FIXTURES_REQUIRED guest32_shared)
set_tests_properties(guest32_closure_execution guest32_mi_execution guest32_std_execution
    PROPERTIES FIXTURES_REQUIRED guest32_shared)

# Deliberately bounded software experiments, not admission of complete images.
hg_python_test(guest32_provider_experiments test_provider_experiments.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower> --execute)

# Explicit completion target. Each stage validates content receipts against the
# original sources, effective VFS dependencies, compiler and joint ABI catalog.
# It is intentionally separate from game admission and hardware validation.
set(guest32_provider_dir "${PROJECT_BINARY_DIR}/provider-closure170")
set(guest32_provider_outputs)
foreach(file IN ITEMS guest.ll frontend.log)
    set(paths ${hg_declared_guest_ir_objects})
    list(TRANSFORM paths PREPEND "${guest32_provider_dir}/")
    list(TRANSFORM paths APPEND "/${file}")
    list(APPEND guest32_provider_outputs ${paths})
endforeach()
foreach(file IN ITEMS abi.json native.ll
        lower.log native.o object.log provider.a)
    set(paths ${hg_declared_provider_objects})
    list(TRANSFORM paths PREPEND "${guest32_provider_dir}/")
    list(TRANSFORM paths APPEND "/${file}")
    list(APPEND guest32_provider_outputs ${paths})
endforeach()
foreach(file IN LISTS guest32_shared_outputs)
    # Publication invalidates stage-local command receipts when paths move.
    # They are cache metadata, not published outputs of the closure generation.
    if(file MATCHES "\\.receipt\\.json$" OR
       file STREQUAL "${guest32_shared_dir}/shared.d" OR
       file MATCHES "/OVY_[0-9]+/plan\\.json$")
        continue()
    endif()
    string(REPLACE "${guest32_shared_dir}" "${guest32_provider_dir}" file "${file}")
    list(APPEND guest32_provider_outputs "${file}")
endforeach()
# Production admission always rebuilds the current source selection. Historical
# recovery fixtures remain test inputs, never an implicit production build mode.
# Track the source inputs that can affect original game provider closure.
# CONFIGURE_DEPENDS discovers added and removed source files too.
file(GLOB_RECURSE guest32_closure_source_inputs
    CONFIGURE_DEPENDS
    "${game_source}/*.[chsS]"
    "${game_source}/*.cpp")

file(GLOB_RECURSE guest32_closure_tool_inputs
    CONFIGURE_DEPENDS
    "${PROJECT_SOURCE_DIR}/compiler/guest32/*.py")
list(APPEND guest32_closure_tool_inputs
    "${hg_cmake_dir}/native_sources.py"
    "${hg_cmake_dir}/data/catalogue.json.gz"
    "${hg_cmake_dir}/guest32_closure.py")
list(APPEND guest32_closure_tool_inputs
    "${hg_cmake_dir}/native_overlay_link.py"
    "${hg_cmake_dir}/native_overlay_link.py")

hg_python_test(guest32_provider_frontend test_guest32_provider_frontend.py
    --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}")
hg_python_test(guest32_discovery_reuse test_provider_discovery.py
    --build "${PROJECT_BINARY_DIR}" --clang "${guest32_tools}/clang"
    --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_provider_batch test_provider_batch.py
    --build "${PROJECT_BINARY_DIR}" --clang "${guest32_tools}/clang"
    --lowerer $<TARGET_FILE:guest32-lower> --codegen $<TARGET_FILE:guest32-codegen>)
hg_python_test(guest32_frontend_prefix test_frontend_prefix.py
    --build "${PROJECT_BINARY_DIR}" --clang "${guest32_tools}/clang")
hg_python_test(guest32_frontend_batch test_frontend_batch.py
    --build "${PROJECT_BINARY_DIR}" --clang "${guest32_tools}/clang"
    --codegen $<TARGET_FILE:guest32-codegen>)
hg_python_test(guest32_provider_plan test_provider_plan.py --build "${PROJECT_BINARY_DIR}")
hg_python_test(guest32_provider_abi test_provider_abi.py --build "${PROJECT_BINARY_DIR}"
    --clang "${guest32_tools}/clang")

set(guest32_provider_completion_outputs
    "${guest32_provider_dir}/data/provider.a"
    "${guest32_provider_dir}/data/providers.json"
    "${guest32_provider_dir}/data/data.json"
        "${guest32_provider_dir}/discovery.json" "${guest32_provider_dir}/closure.json"
        "${guest32_provider_dir}/execution-plan.json"
        "${guest32_provider_dir}/provider-artifacts/symbol-inputs.json"
        "${guest32_provider_dir}/provider-artifacts/symbols.json"
        "${guest32_provider_dir}/thread-entry.json" "${guest32_provider_dir}/bindings.json"
        "${guest32_provider_dir}/providers.json" "${guest32_provider_dir}/runtime-providers.json"
        "${guest32_provider_dir}/catalog.json" "${guest32_provider_dir}/thread-entry.c"
        "${guest32_provider_dir}/compiler-catalog.hgc"
        "${guest32_provider_dir}/direct-catalog.hgc"
        "${guest32_provider_dir}/provider-profile.json" "${guest32_provider_dir}/finish-profile.json"
        "${guest32_provider_dir}/backend-profile.json"
        "${guest32_provider_dir}/frontend-profile.json"
        "${guest32_provider_dir}/thread-entry.o" "${guest32_provider_dir}/thread-entry.a"
        "${guest32_provider_dir}/frontend/lib/NitroSDK/src/os/os_alarm_before_handler.c"
        "${guest32_provider_dir}/frontend/lib/NitroSDK/src/os/os_alarm_after_handler.c"
        "${guest32_provider_dir}/links/symbol-inputs.json" "${guest32_provider_dir}/links/symbols.json"
        "${guest32_provider_dir}/links/OVY_0-global.dylib"
        "${guest32_provider_dir}/links/OVY_38-global.dylib"
)
add_custom_command(OUTPUT "${guest32_provider_dir}/complete.stamp"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/compiler/guest32/closure.py" --task finish
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}" --out "${guest32_provider_dir}"
        --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
        --codegen $<TARGET_FILE:guest32-codegen>
        --image-root "${guest32_shared_dir}" --compiler "${CMAKE_C_COMPILER}"
        --root-symbol NitroMain --root-symbol CodeEntryArgs_New --root-symbol ListMenuInit
        --provider-plan "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
    BYPRODUCTS ${guest32_provider_outputs} ${guest32_provider_completion_outputs}
    DEPENDS ${guest32_closure_source_inputs}
        "${PROJECT_BINARY_DIR}/native-graph/source-records.json"
        "${PROJECT_BINARY_DIR}/guest32-publication-outputs.txt"
        "${PROJECT_BINARY_DIR}/guest32-runtime-inputs.txt"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${hg_cmake_dir}/native_data_ir.py"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json"
        "${PROJECT_SOURCE_DIR}/compiler/guest32/main_provider_abi.json.gz"
        ${guest32_closure_tool_inputs}
        guest32-lower guest32-codegen "${PROJECT_BINARY_DIR}/guest32-compiler/codegen-inputs.json"
        heartgold_guest32_shared heartgold_guest32_context heartgold_guest32_cache
        heartgold_guest32_account_build heartgold_guest32_crc_build heartgold_guest32_std_build
        heartgold_guest32_runtime heartgold_guest32_mi_manifest heartgold_guest32_scalar_bridges
        heartgold_guest32_libc_memory heartgold_overlay_link_contract
        "${game_source}/tools/alarm-partition/profile.json"
        "${game_source}/tools/alarm-partition/partition.py"
    VERBATIM)

add_custom_target(heartgold_guest32_provider_closure
    DEPENDS "${guest32_provider_dir}/complete.stamp")
hg_python_test(guest32_recovery_publication test_guest32_recovery.py --build "${PROJECT_BINARY_DIR}")
hg_python_test(guest32_absolute_overlay_ids test_guest32_absolute_symbols.py
    --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}"
    --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_effective_inputs test_guest32_effective_inputs.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}")
hg_python_test(guest32_varargs_execution test_guest32_varargs.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
hg_python_test(guest32_original_execution test_guest32_execution170.py --build "${PROJECT_BINARY_DIR}"
    --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
add_custom_target(heartgold_guest32_execution_data DEPENDS "${guest32_provider_dir}/data/provider.a")
heartgold_test_fixture(guest32_execution_data heartgold_guest32_execution_data)
set_tests_properties(guest32_original_execution PROPERTIES FIXTURES_REQUIRED guest32_execution_data)

# Bind proven byte-compatible resident storage; never allocate a guest copy.
# This does not authorize image admission or entry wrappers for the blocked state.
set(hg_execution_dir "${PROJECT_BINARY_DIR}/execution-boundary")
add_custom_command(OUTPUT "${hg_execution_dir}/state/state.json"
        "${hg_execution_dir}/state/bindings.c"
        "${hg_execution_dir}/state/typed-bindings.c"
        "${hg_execution_dir}/state/typed-plans.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/guest32_closure.py" --task guest32_state
        --build "${PROJECT_BINARY_DIR}" --closure "${guest32_provider_dir}"
        --game "${game_source}" --lowerer $<TARGET_FILE:guest32-lower>
        --out "${hg_execution_dir}/state"
    BYPRODUCTS "${hg_execution_dir}/state/state.d" "${hg_execution_dir}/state/storage-inputs.json"
        "${hg_execution_dir}/state/storage-contracts.json"
    DEPENDS heartgold_main heartgold_guest32_provider_closure
        "${hg_cmake_dir}/guest32_closure.py"
        "${hg_cmake_dir}/guest32_closure.py"
        "${hg_cmake_dir}/guest32_closure.py"
    DEPFILE "${hg_execution_dir}/state/state.d"
    VERBATIM)
add_custom_target(heartgold_guest32_state_proof DEPENDS "${hg_execution_dir}/state/state.json"
    "${hg_execution_dir}/state/bindings.c" "${hg_execution_dir}/state/typed-bindings.c"
    "${hg_execution_dir}/state/typed-plans.json")
set_source_files_properties(
    "${hg_execution_dir}/state/bindings.c"
    "${hg_execution_dir}/state/typed-bindings.c"
    PROPERTIES GENERATED TRUE)
add_library(heartgold_guest32_main_state STATIC
    "${hg_execution_dir}/state/bindings.c"
    "${hg_execution_dir}/state/typed-bindings.c"
    "${PROJECT_SOURCE_DIR}/hardware_drivers/guest32/guest32_main_state.c")
target_include_directories(heartgold_guest32_main_state PRIVATE "${PROJECT_SOURCE_DIR}/hardware_drivers")
add_dependencies(heartgold_guest32_main_state heartgold_guest32_state_proof)
target_link_libraries(heartgold PRIVATE heartgold_guest32_main_state heartgold_guest32_runtime)
heartgold_test_fixture(execution_boundary heartgold_guest32_main_state)
hg_python_test(guest32_execution_boundary test_guest32_execution_boundary.py
    --build "${PROJECT_BINARY_DIR}" --game "${game_source}"
    --lowerer $<TARGET_FILE:guest32-lower> --llvm-bin "${guest32_tools}")
set_tests_properties(guest32_execution_boundary PROPERTIES FIXTURES_REQUIRED execution_boundary)

# Private address-identity hooks on the source-faithful u32 save marker.
set_property(SOURCE "${native_root}/src/system.c" APPEND PROPERTY
    INCLUDE_DIRECTORIES "${PROJECT_SOURCE_DIR}/hardware_drivers")

# Provider admission consumes these exact runtime archives. Publish selection
# once instead of rediscovering matching files in the build directory.
set(guest32_runtime_input_lines "")
foreach(name IN ITEMS runtime context cache scalar_bridges libc_memory mi)
    string(APPEND guest32_runtime_input_lines "$<TARGET_FILE:heartgold_guest32_${name}>\n")
endforeach()
file(GENERATE OUTPUT "${PROJECT_BINARY_DIR}/guest32-runtime-inputs.txt"
    CONTENT "${guest32_runtime_input_lines}")

set(guest32_extra_output_file "${PROJECT_SOURCE_DIR}/compiler/guest32/catalogue.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${guest32_extra_output_file}")
file(READ "${guest32_extra_output_file}" guest32_extra_output_json)
string(JSON guest32_extra_output_count LENGTH "${guest32_extra_output_json}" publication_extra_outputs)
math(EXPR guest32_extra_output_last "${guest32_extra_output_count}-1")
set(guest32_extra_output_names)
foreach(i RANGE 0 ${guest32_extra_output_last})
    string(JSON name GET "${guest32_extra_output_json}" publication_extra_outputs ${i})
    list(APPEND guest32_extra_output_names "${name}")
endforeach()
set(guest32_publication_outputs ${guest32_provider_outputs} ${guest32_provider_completion_outputs} "${guest32_provider_dir}/complete.stamp")
foreach(name IN LISTS guest32_extra_output_names)
    list(APPEND guest32_publication_outputs "${guest32_provider_dir}/${name}")
endforeach()
list(REMOVE_DUPLICATES guest32_publication_outputs)
string(JOIN "\n" guest32_publication_output_lines ${guest32_publication_outputs})
file(CONFIGURE OUTPUT "${PROJECT_BINARY_DIR}/guest32-publication-outputs.txt"
    CONTENT "${guest32_publication_output_lines}\n" @ONLY)
