set(hg_compiler_dir "${CMAKE_CURRENT_LIST_DIR}")
# Original-image compiler admission. Partial function objects never become image
# providers: the complete-member target must succeed before representation review.
set(guest_source "${hg_compiler_dir}/guest32")
set(abi_catalogue "${guest_source}/catalogue.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${abi_catalogue}")
file(READ "${abi_catalogue}" guest_catalogue)
block()
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${PROJECT_BINARY_DIR}/guest32-compiler")
    if(NOT LLVM_DIR AND EXISTS "${HEARTGOLD_GUEST32_LLVM_DIR}/LLVMConfig.cmake")
        set(LLVM_DIR "${HEARTGOLD_GUEST32_LLVM_DIR}")
    endif()
    gen4_guest_compiler("${CMAKE_RUNTIME_OUTPUT_DIRECTORY}")

    string(JSON dwc_abi GET "${guest_catalogue}" dwc_abi)
    file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/guest32-abi/dwc.json" CONTENT "${dwc_abi}\n")

    # Keep the standalone inspection command on the same implementation as Ninja.
    set(launcher "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/native-object-launcher")
    add_custom_command(OUTPUT "${launcher}"
        COMMAND "${CMAKE_COMMAND}" -E create_symlink "${gen4_compilation}" "${launcher}"
        DEPENDS "${gen4_compilation}" VERBATIM)
    add_custom_target(native-object-launcher DEPENDS "${launcher}")
endblock()

set(guest32_driver "${guest_source}/image.py")
get_target_property(guest32_tools guest32-lower GEN4_LLVM_TOOLS_DIR)
# Whole original member, isolated until WM's guest32 providers are resolved.
set(wm_guest32_dir "${PROJECT_BINARY_DIR}/wm-guest32")
set(wm_guest32_driver "${PROJECT_SOURCE_DIR}/wireless/wl_arm7_guest32.py")
set(wireless_compiler "${Python3_EXECUTABLE}" -B "${wm_guest32_driver}")
set(guest_flags --build "${PROJECT_BINARY_DIR}" --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>)
set(wm_flags --game "${game_source}" --out "${wm_guest32_dir}" ${guest_flags})
set(wm_inputs guest32-lower "${wm_guest32_driver}" "${gen4_nitro_wireless}" "${guest32_driver}" "${gen4_guest_link}"
    "${gen4_assembly_script}" ${gen4_source_tools})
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
    COMMAND ${wireless_compiler} --task wm_guest32 ${wm_flags}
    DEPENDS ${wm_inputs} fx_constants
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
    COMMAND ${wireless_compiler} --task wm_guest32_providers ${wm_flags}
    DEPENDS ${wm_inputs} "${wm_guest32_dir}/complete.stamp"
        "${game_source}/lib/NitroSDK/src/wm_core.c"
        "${game_source}/lib/asm/nitro_sdk_data.s"
    DEPFILE "${wm_guest32_dir}/core.d" VERBATIM)
add_custom_target(heartgold_wm_guest32_providers DEPENDS "${wm_guest32_dir}/providers.stamp")
set(wm_objects "${wm_guest32_dir}/wm_requests.o" "${wm_guest32_dir}/wm_core.o")
set_source_files_properties(${wm_objects} PROPERTIES GENERATED TRUE EXTERNAL_OBJECT TRUE)
add_library(heartgold_wm_guest32_audit STATIC EXCLUDE_FROM_ALL ${wm_objects})
set_target_properties(heartgold_wm_guest32_audit PROPERTIES LINKER_LANGUAGE C)
add_dependencies(heartgold_wm_guest32_audit heartgold_wm_guest32_sources heartgold_wm_guest32_providers)
add_library(heartgold_wm_guest32_services STATIC EXCLUDE_FROM_ALL
    "${gen4_common}/guest32/bridges.c")
target_compile_definitions(heartgold_wm_guest32_services PRIVATE HG_BRIDGE_WM)
target_include_directories(heartgold_wm_guest32_services PUBLIC "${gen4_common}" "${wm_guest32_dir}")
target_link_libraries(heartgold_wm_guest32_services PRIVATE nitro_sdk)
add_dependencies(heartgold_wm_guest32_services heartgold_wm_guest32_sources)
# Original ARM7 wireless compilation.
# Compile the original driver and retain ABI/symbol evidence.
set(wl_arm7_dir "${PROJECT_BINARY_DIR}/wl-arm7-guest32")
file(GLOB wl_arm7_sources CONFIGURE_DEPENDS
    "${game_source}/sub/lib/src/wl_*.c" "${game_source}/sub/lib/src/wmsp_*.c")
file(GLOB wl_arm7_recipes CONFIGURE_DEPENDS "${guest_source}/*.py")
gen4_arm7_wireless("${wl_arm7_dir}" complete.stamp inputs.d
    DRIVER "${wm_guest32_driver}" BUILD "${PROJECT_BINARY_DIR}" MEMBERS ${wl_arm7_sources}
    OPTIONS --llvm-bin "${guest32_tools}" --lowerer $<TARGET_FILE:guest32-lower>
    BYPRODUCTS evidence.json image-evidence.json veneer-aliases.json wireless-audit.a
        description.json image-commands.json wl_task.c.layouts.log linked.ll internal-veneers.ll
        native-abi.ll data.c image.ll lowered.ll catalog.json abi.json wireless.o data.o
    INPUTS guest32-lower heartgold_native_headers fx_constants ${wl_arm7_sources} ${wl_arm7_recipes}
        "${fx_header}" "${hg_compiler_dir}/native_data_ir.py" "${hg_compiler_dir}/native_sources.py"
        "${game_source}/sub/asm/wireless_rodata.s" "${game_source}/sub/lib/asm/wmsp_bss.s"
        "${game_source}/sub/asm/rtc_wvr_bss.s"
        "${guest32_tools}/llvm-link" "${guest32_tools}/opt" "${guest32_tools}/llvm-ar" "${guest32_tools}/llvm-nm")
add_custom_target(heartgold_wl_arm7_guest32 DEPENDS "${wl_arm7_dir}/complete.stamp")

# Executable original ARM7 runtime. It is separate from provider admission:
# successful boot, IRQ/PXI ownership and scan execution are runtime gates.
set(arm7_runtime_dir "${wl_arm7_dir}/runtime")
add_custom_command(OUTPUT "${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o"
        "${arm7_runtime_dir}/dispatch.c" "${arm7_runtime_dir}/aliases.S" "${arm7_runtime_dir}/hw_masks.h"
    COMMAND ${wireless_compiler} --task wl_arm7_runtime --game "${game_source}" ${guest_flags}
    DEPENDS heartgold_wl_arm7_guest32 "${wl_arm7_dir}/evidence.json"
        ${gen4_source_tools}
        "${wm_guest32_driver}" "${gen4_guest_link}" "${gen4_nitro_wireless}"
        "${game_source}/sub/ichneumon_sub.lsf"
        "${PROJECT_SOURCE_DIR}/wireless/arm7/boot.c"
    VERBATIM)
set_source_files_properties("${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o" PROPERTIES EXTERNAL_OBJECT TRUE GENERATED TRUE)
add_library(heartgold_arm7_runtime STATIC EXCLUDE_FROM_ALL
    "${PROJECT_SOURCE_DIR}/wireless/arm7/runtime.c"
    "${arm7_runtime_dir}/wireless.o" "${arm7_runtime_dir}/data.o"
    "${arm7_runtime_dir}/dispatch.c" "${arm7_runtime_dir}/aliases.S")
target_include_directories(heartgold_arm7_runtime PRIVATE "${PROJECT_SOURCE_DIR}" "${arm7_runtime_dir}")
target_link_libraries(heartgold_arm7_runtime PUBLIC nitro_sdk heartgold_guest32_runtime heartgold_guest32_context heartgold_guest32_mi)
target_link_libraries(heartgold PRIVATE heartgold_arm7_runtime)
target_compile_definitions(heartgold_arm7_runtime PUBLIC HG_ORIGINAL_ARM7_WIRELESS=1)
set(guest32_dir "${PROJECT_BINARY_DIR}/guest32-ovy0")
set(guest32_original "${game_source}/lib/NitroDWC/src/match_browse.c")
set(guest32_ir "${guest32_dir}/match_browse.ll")
set(guest32_native_ir "${guest32_dir}/native.ll")
set(guest32_abi "${PROJECT_BINARY_DIR}/guest32-abi/dwc.json")
gen4_guest_ir("${guest32_original}" "${guest32_ir}" TRIPLE armv5-apple-darwin
    FLAGS -std=gnu89 -DSDK_ARM9 -DSDK_CODE_ARM -DSDK_FINALROM
        "-I${PROJECT_BINARY_DIR}/include" "-I${game_source}/include"
        "-I${game_source}/include/library" "-I${game_source}/lib/include"
        "-I${game_source}/lib/NitroSDK/include"
    DEPENDS fx_constants)
gen4_guest_ir("${gen4_common}/guest32/bridges.c" "${guest32_native_ir}"
    FLAGS -DHG_BRIDGE_DWC "-I${gen4_common}")
add_custom_target(heartgold_guest32_ovy0_ir DEPENDS "${guest32_ir}" "${guest32_native_ir}")
set(match_abi PREFIX guest32_ ABI "${guest32_abi}" NATIVE "${guest32_native_ir}")
gen4_lower_guest("${guest32_ir}" "${guest32_dir}/match_browse.native.ll" ${match_abi}
    OBJECT "${guest32_dir}/match_browse.o")

# The standalone and jointly placed overlays use the same compiler inputs.
set(guest_overlays 0 38)
file(GLOB_RECURSE guest32_headers CONFIGURE_DEPENDS
    "${game_source}/include/*.h" "${game_source}/lib/include/*.h")
string(JOIN "\n" guest32_header_lines ${guest32_headers})
file(CONFIGURE OUTPUT "${PROJECT_BINARY_DIR}/guest32-header-inputs.txt"
    CONTENT "${guest32_header_lines}\n" @ONLY)
set(guest32_image_dir "${PROJECT_BINARY_DIR}/guest32-ovy0-image")
# Isolated members, overlays and the resident link use the same compiler and
# source-selection contracts. Keep them in the dependency graph even on a warm build.
set(guest_compiler_tools
    "${guest32_driver}" "${gen4_guest_link}" "${gen4_assembly_script}" ${gen4_middleware_tools}
    "${gen4_nitro_wireless}" "${gen4_overlay_tool}" "${abi_catalogue}"
    "${hg_compiler_dir}/native_sources.py" "${hg_compiler_dir}/native_image_graph.py"
    "${hg_compiler_dir}/native_data_ir.py" "${hg_compiler_dir}/data/catalogue.json")
set(guest_compiler_inputs guest32-lower guest32-codegen fx_constants ${guest_compiler_tools}
    "${PROJECT_BINARY_DIR}/guest32-compiler/codegen-inputs.json"
    "${game_source}/main.lsf" "${PROJECT_BINARY_DIR}/guest32-header-inputs.txt" ${guest32_headers})
set(guest_image_reports frontend-coverage.json inline-identities.json ownership-conflicts.json
    compiler-catalog.hgc compile-profile.json)
set(guest_image_inputs)
foreach(id IN LISTS guest_overlays)
    set(dir "${PROJECT_BINARY_DIR}/guest32-ovy${id}-image")
    set(archive "${dir}/libheartgold_overlay_${id}.a")
    set(inputs ${hg_original_image_OVY_${id}_inputs})
    if(id EQUAL 0)
        list(APPEND inputs "${game_source}/lib/NitroDWC/src/available_check_poll.alias-map.json")
    endif()
    list(APPEND guest_image_inputs ${inputs})
    list(TRANSFORM guest_image_reports PREPEND "${dir}/" OUTPUT_VARIABLE reports)
    add_custom_command(OUTPUT "${dir}/complete.stamp" BYPRODUCTS ${reports}
        COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --image OVY_${id}
            --game "${game_source}" --out "${dir}" ${guest_flags}
        DEPENDS ${guest_compiler_inputs} ${inputs}
        DEPFILE "${dir}/image.d" VERBATIM)
    add_custom_command(OUTPUT "${archive}"
        COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/closure.py" --task archive
            --coverage "${dir}/coverage.json" --image-dir "${dir}" --archive "${archive}"
            --ar "${guest32_tools}/llvm-ar" --image-name OVY_${id}
        DEPENDS "${dir}/complete.stamp" "${guest_source}/closure.py" VERBATIM)
    add_custom_target(heartgold_guest32_ovy${id}_archive DEPENDS "${archive}")
endforeach()
add_custom_target(heartgold_guest32_ovy0 DEPENDS "${guest32_image_dir}/complete.stamp")
add_custom_target(heartgold_guest32_ovy0_coverage
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --game "${game_source}"
        --out "${guest32_image_dir}" ${guest_flags} --report-only
    DEPENDS guest32-lower guest32-codegen fx_constants VERBATIM)
gen4_lower_guest("${guest32_ir}" "${guest32_dir}/match_keys.functions.ll" ${match_abi}
    ENTRIES DWCi_GetNewMatchKeyID DWCi_ClearMatchKeys)
add_custom_target(heartgold_guest32_match_keys ALL DEPENDS "${guest32_dir}/match_keys.functions.ll")
add_dependencies(heartgold_guest32_match_keys heartgold_overlay_native_sources)

gen4_guest_runtime(heartgold_guest32_runtime)
gen4_guest_services(heartgold_guest32 "${native_root}/lib/include" "${game_source}/lib/include"
    heartgold_native_headers)

add_custom_target(heartgold_whole_program_plan
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --task whole_program
        --game "${game_source}" --build "${PROJECT_BINARY_DIR}"
        --out "${PROJECT_BINARY_DIR}/whole-program/plan.json"
    BYPRODUCTS "${PROJECT_BINARY_DIR}/whole-program/plan.json"
    DEPENDS heartgold_guest32_provider_closure ${guest_compiler_tools}
    VERBATIM)

# Complete original main-image provider members, retaining the guest ABI.
function(heartgold_guest_provider name member)
    set(dir "${PROJECT_BINARY_DIR}/guest32-${name}")
    string(REGEX REPLACE "\\.o$" ".c" source "${member}")
    add_custom_command(OUTPUT "${dir}/provider.a" "${dir}/providers.json"
        BYPRODUCTS "${dir}/provider.o" "${dir}/guest.ll" "${dir}/native.ll"
            "${dir}/abi.json" "${dir}/native-abi.ll" "${dir}/description.json" "${dir}/headers.json"
            "${dir}/guest.ll.d" "${dir}/guest.ll.receipt.json" "${dir}/native.ll.receipt.json"
            "${dir}/provider.o.receipt.json" "${dir}/provider.d"
        COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/closure.py" --task member
            --game "${game_source}" --out "${dir}" ${guest_flags}
            --owner main --member "${member}"
        DEPENDS guest32-lower guest32-codegen fx_constants "${game_source}/${source}" "${game_source}/main.lsf"
            "${guest_source}/closure.py" ${guest_compiler_tools}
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

add_custom_target(heartgold_guest32_link_diagnostics
    COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/admission.py"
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
gen4_source_job(sdk "" guest-mi-memory "${game_source}/lib/NitroSDK/src/mi/mi_memory.c" "${guest_mi_source}")
add_library(heartgold_guest32_mi STATIC "${guest_mi_source}")
target_include_directories(heartgold_guest32_mi PRIVATE "${gen4_common}")
set(guest_mi_manifest "${PROJECT_BINARY_DIR}/guest32-mi/providers.json")
add_custom_command(OUTPUT "${guest_mi_manifest}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_compiler_dir}/native_data_ir.py" --task native_mi
        --source "${game_source}/lib/NitroSDK/src/mi/mi_memory.c"
        --archive $<TARGET_FILE:heartgold_guest32_mi> --out "${guest_mi_manifest}" --nm "${CMAKE_NM}"
    DEPENDS heartgold_guest32_mi "${hg_compiler_dir}/native_data_ir.py" ${gen4_source_tools}
        "${game_source}/lib/NitroSDK/src/mi/mi_memory.c" VERBATIM)
add_custom_target(heartgold_guest32_mi_manifest DEPENDS "${guest_mi_manifest}")
target_link_libraries(heartgold PRIVATE heartgold_guest32_mi)
add_dependencies(heartgold_guest32_link_diagnostics heartgold_guest32_mi_manifest)

# Joint placement is separate from native image admission. Original overlay
# archives and explicit initializers retain their original ownership/lifetimes.
set(guest32_shared_dir "${PROJECT_BINARY_DIR}/guest32-shared")
set(guest32_shared_outputs "${guest32_shared_dir}/shared.json" "${guest32_shared_dir}/shared.d")
foreach(id IN LISTS guest_overlays)
    set(dir "${guest32_shared_dir}/OVY_${id}")
    set(outputs libheartgold_overlay_${id}.a plan.json image.json coverage.json
        frontend-coverage.json inline-identities.json ownership-conflicts.json data-relocations.json
        cross-unit-abi.json complete.stamp image.d native-abi.ll compiler-catalog.hgc compile-profile.json
        backend-profile.json lower-jobs.buffer lower-report.json lower-batch.log
        codegen-jobs.json codegen-report.json codegen-batch.log)
    list(TRANSFORM outputs PREPEND "${dir}/")
    list(APPEND guest32_shared_outputs ${outputs})
    foreach(obj IN LISTS hg_original_image_OVY_${id}_objects)
        list(APPEND guest32_shared_outputs "${dir}/${obj}/native.o")
        if(obj IN_LIST hg_original_image_OVY_${id}_C_objects)
            set(outputs guest.bc guest.bc.receipt.json guest.ll guest.ll.d frontend.log operations.json
                abi.json native.ll native.ll.receipt.json lower.log native.o.receipt.json object.log)
        else()
            # Empty data sections intentionally have no diagnostic .bin dump.
            set(outputs data.c data.d native.o.receipt.json object.log)
        endif()
        list(TRANSFORM outputs PREPEND "${dir}/${obj}/")
        list(APPEND guest32_shared_outputs ${outputs})
    endforeach()
endforeach()
add_custom_command(OUTPUT "${guest32_shared_dir}/complete.stamp"
    BYPRODUCTS ${guest32_shared_outputs}
    COMMAND "${Python3_EXECUTABLE}" -B "${guest32_driver}" --task shared
        --game "${game_source}" --out "${guest32_shared_dir}" ${guest_flags}
    DEPENDS ${guest_compiler_inputs} ${guest_image_inputs} heartgold_native_headers "${guest_source}/closure.py"
    DEPFILE "${guest32_shared_dir}/shared.d" VERBATIM)
add_custom_target(heartgold_guest32_shared DEPENDS "${guest32_shared_dir}/complete.stamp")
add_custom_target(heartgold_guest32_shared_link_diagnostics
    COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/admission.py"
        --build "${PROJECT_BINARY_DIR}" --compiler "${CMAKE_C_COMPILER}" --lowerer $<TARGET_FILE:guest32-lower>
        --diagnostic-stages
        --image-root "${guest32_shared_dir}" --out "${guest32_shared_dir}/links"
    DEPENDS heartgold_guest32_shared heartgold_guest32_account_build heartgold_guest32_crc_build
        heartgold_guest32_std_build heartgold_guest32_runtime heartgold_guest32_mi_manifest
        heartgold_guest32_scalar_bridges heartgold_guest32_libc_memory heartgold_overlay_link_contract
    VERBATIM)

# Explicit completion target. Each stage validates content receipts against the
# original sources, effective VFS dependencies, compiler and joint ABI catalog.
# It is intentionally separate from game admission and hardware validation.
set(guest32_provider_dir "${PROJECT_BINARY_DIR}/provider-closure170")
function(guest_member_outputs members)
    set(outputs ${guest32_provider_outputs})
    foreach(file IN LISTS ARGN)
        list(TRANSFORM ${members} PREPEND "${guest32_provider_dir}/" OUTPUT_VARIABLE paths)
        list(TRANSFORM paths APPEND "/${file}")
        list(APPEND outputs ${paths})
    endforeach()
    set(guest32_provider_outputs ${outputs} PARENT_SCOPE)
endfunction()
set(guest32_provider_outputs)
guest_member_outputs(hg_declared_guest_ir_objects guest.ll frontend.log)
guest_member_outputs(hg_declared_provider_objects abi.json native.ll lower.log native.o object.log provider.a)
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

set(guest32_provider_completion_outputs
    data/provider.a data/providers.json data/data.json discovery.json closure.json execution-plan.json
    provider-artifacts/symbol-inputs.json provider-artifacts/symbols.json thread-entry.json bindings.json
    providers.json runtime-providers.json catalog.json thread-entry.c compiler-catalog.hgc direct-catalog.hgc
    provider-profile.json finish-profile.json backend-profile.json frontend-profile.json thread-entry.o thread-entry.a
    frontend/lib/NitroSDK/src/os/os_alarm_before_handler.c frontend/lib/NitroSDK/src/os/os_alarm_after_handler.c
    links/symbol-inputs.json links/symbols.json)
foreach(id IN LISTS guest_overlays)
    list(APPEND guest32_provider_completion_outputs "links/OVY_${id}-global.dylib")
endforeach()
list(TRANSFORM guest32_provider_completion_outputs PREPEND "${guest32_provider_dir}/")
add_custom_command(OUTPUT "${guest32_provider_dir}/complete.stamp"
    COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/closure.py" --task finish
        --game "${game_source}" --out "${guest32_provider_dir}" ${guest_flags}
        --codegen $<TARGET_FILE:guest32-codegen>
        --image-root "${guest32_shared_dir}" --compiler "${CMAKE_C_COMPILER}"
        --root-symbol NitroMain --root-symbol CodeEntryArgs_New --root-symbol ListMenuInit
        --provider-plan "${abi_catalogue}"
    BYPRODUCTS ${guest32_provider_outputs} ${guest32_provider_completion_outputs}
    DEPENDS ${guest32_closure_source_inputs}
        "${PROJECT_BINARY_DIR}/native-graph/source-records.json"
        "${PROJECT_BINARY_DIR}/guest32-publication-outputs.txt"
        "${PROJECT_BINARY_DIR}/guest32-runtime-inputs.txt"
        ${guest_compiler_tools} "${guest_source}/closure.py" "${guest_source}/admission.py"
        "${guest_source}/main_provider_abi.json.gz"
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
add_custom_target(heartgold_guest32_execution_data DEPENDS "${guest32_provider_dir}/data/provider.a")

# Bind proven byte-compatible resident storage; never allocate a guest copy.
# This does not authorize image admission or entry wrappers for the blocked state.
set(hg_execution_dir "${PROJECT_BINARY_DIR}/execution-boundary")
set(state_dir "${hg_execution_dir}/state")
set(bindings "${state_dir}/bindings.c" "${state_dir}/typed-bindings.c")
set(state_outputs "${state_dir}/state.json" ${bindings} "${state_dir}/typed-plans.json")
add_custom_command(OUTPUT ${state_outputs}
    COMMAND "${Python3_EXECUTABLE}" -B "${guest_source}/admission.py" --task guest32_state
        --build "${PROJECT_BINARY_DIR}" --closure "${guest32_provider_dir}"
        --game "${game_source}" --lowerer $<TARGET_FILE:guest32-lower> --out "${state_dir}"
    BYPRODUCTS "${state_dir}/state.d" "${state_dir}/storage-inputs.json" "${state_dir}/storage-contracts.json"
    DEPENDS heartgold_main heartgold_guest32_provider_closure "${guest_source}/admission.py"
        ${guest_compiler_tools}
    DEPFILE "${state_dir}/state.d" VERBATIM)
add_custom_target(heartgold_guest32_state_proof DEPENDS ${state_outputs})
add_library(heartgold_guest32_main_state STATIC ${bindings} "${gen4_common}/guest32/bridges.c")
target_compile_definitions(heartgold_guest32_main_state PRIVATE HG_BRIDGE_MAIN_STATE)
target_include_directories(heartgold_guest32_main_state PRIVATE "${gen4_common}")
add_dependencies(heartgold_guest32_main_state heartgold_guest32_state_proof)
target_link_libraries(heartgold PRIVATE heartgold_guest32_main_state heartgold_guest32_runtime)

# Private address-identity hooks on the source-faithful u32 save marker.
set_property(SOURCE "${native_root}/src/system.c" APPEND PROPERTY
    INCLUDE_DIRECTORIES "${gen4_common};${PROJECT_SOURCE_DIR}")

# Provider admission consumes these exact runtime archives. Publish selection
# once instead of rediscovering matching files in the build directory.
set(guest32_runtime_input_lines "")
foreach(name IN ITEMS runtime context cache scalar_bridges libc_memory mi)
    string(APPEND guest32_runtime_input_lines "$<TARGET_FILE:heartgold_guest32_${name}>\n")
endforeach()
file(GENERATE OUTPUT "${PROJECT_BINARY_DIR}/guest32-runtime-inputs.txt"
    CONTENT "${guest32_runtime_input_lines}")

set(guest32_publication_outputs ${guest32_provider_outputs} ${guest32_provider_completion_outputs}
    "${guest32_provider_dir}/complete.stamp")
string(JSON count LENGTH "${guest_catalogue}" publication_extra_outputs)
if(count GREATER 0)
    math(EXPR last "${count}-1")
    foreach(i RANGE 0 ${last})
        string(JSON name GET "${guest_catalogue}" publication_extra_outputs ${i})
        list(APPEND guest32_publication_outputs "${guest32_provider_dir}/${name}")
    endforeach()
endif()
list(REMOVE_DUPLICATES guest32_publication_outputs)
string(JOIN "\n" guest32_publication_output_lines ${guest32_publication_outputs})
file(CONFIGURE OUTPUT "${PROJECT_BINARY_DIR}/guest32-publication-outputs.txt"
    CONTENT "${guest32_publication_output_lines}\n" @ONLY)
