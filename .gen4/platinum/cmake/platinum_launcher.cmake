# Keep original overlays in separately audited Mach-O images.
set(launcher_dir "${PROJECT_BINARY_DIR}/native-overlays")
set(launcher_tool "${launcher_dir}/native_overlay_link.py")
ntr_generate(platinum-overlay-link "${heartgold_reference}/cmake/native_overlay_link.py" "${launcher_tool}")
set(launcher_overlays ${platinum_overlay_names})
set(launcher_main ${platinum_image_targets} ${platinum_middleware_targets})
list(REMOVE_ITEM launcher_main platinum_wfc_setup_archive platinum_libmb)

# The settings wrapper, utility, and child-download SDK belong to overlay 18.
set(settings_archive "${launcher_dir}/libplatinum_wfc_settings_image.a")
set(settings_parts platinum_wfc_settings platinum_wfc_setup_sources platinum_wfc_setup_archive platinum_libmb)
set(settings_inputs)
foreach(target IN LISTS settings_parts)
    list(APPEND settings_inputs "$<TARGET_FILE:${target}>")
endforeach()
add_custom_command(OUTPUT "${settings_archive}"
    COMMAND xcrun libtool -static -o "${settings_archive}" ${settings_inputs}
    DEPENDS ${settings_parts} ${settings_inputs} VERBATIM)

set(registry "")
set(contract_args)
set(contract_depends)
set(binding_args)
set(launcher_images)
set(launcher_interfaces "${launcher_dir}/interfaces/main.tbd")
foreach(name IN LISTS launcher_overlays)
    file(STRINGS "${game_compile_dir}/overlay_ids.h" declaration
        REGEX "^#define PLATINUM_OVERLAY_ID_${name} [0-9]+$")
    if(NOT declaration MATCHES " ([0-9]+)$")
        message(FATAL_ERROR "Missing DS overlay ID for ${name}")
    endif()
    set(id "${CMAKE_MATCH_1}")
    string(APPEND registry "HG_NATIVE_OVERLAY(${id})\n")
    list(REMOVE_ITEM launcher_main "platinum_${name}")
    if(name STREQUAL "wfc_settings")
        set(archive "${settings_archive}")
        list(APPEND contract_depends "${settings_archive}")
    elseif(TARGET "platinum_${name}")
        set(archive "$<TARGET_FILE:platinum_${name}>")
        list(APPEND contract_depends "platinum_${name}" "${archive}")
    else()
        # The matching ROM verifies that these slots carry no code or data.
        unset(archive)
    endif()

    set(anchor "${launcher_dir}/image_${id}.c")
    file(GENERATE OUTPUT "${anchor}" CONTENT "const unsigned HG_NativeOverlay${id}_ID = ${id};\n")
    set(image "platinum_image_${id}")
    add_library(${image} SHARED "${anchor}")
    set_target_properties(${image} PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${launcher_dir}" INSTALL_NAME_DIR "@rpath"
        BUILD_WITH_INSTALL_NAME_DIR TRUE)
    target_link_options(${image} PRIVATE "LINKER:-dead_strip" "LINKER:-rpath,@loader_path")
    if(DEFINED archive)
        set(response "${launcher_dir}/image_${id}.rsp")
        list(APPEND launcher_interfaces "${response}" "${launcher_dir}/interfaces/image_${id}.tbd"
            "${launcher_dir}/image_${id}.link.json")
        list(APPEND contract_args --overlay "${id}=${archive}")
        set_property(TARGET ${image} PROPERTY LINK_DEPENDS "${archive};${response};${launcher_dir}/image_${id}.link.json")
        target_link_options(${image} PRIVATE "LINKER:-force_load,${archive}" "@${response}")
    endif()
    if(name STREQUAL "wfc_settings")
        # The DS overlay uses the Download Play parent path. Keep the SDK's
        # unused child entry points private so they are stripped by ld64.
        target_link_options(${image} PRIVATE "LINKER:-exported_symbol,_HG_NativeOverlay${id}_ID"
            "LINKER:-exported_symbol,_WFCSettings_StartApplication")
    endif()
    list(APPEND launcher_images ${image})
    list(APPEND binding_args --image "${id}=$<TARGET_FILE:${image}>")
endforeach()
file(GENERATE OUTPUT "${launcher_dir}/registry.inc" CONTENT "${registry}")

get_target_property(launcher_sdk nitro_sdk INTERFACE_LINK_LIBRARIES)
list(APPEND launcher_main platinum_shared_runtime platinum_dwc_backup overlay_native
    ${launcher_sdk} hg_g3_metal hg_desktop native_host guest32)
list(REMOVE_DUPLICATES launcher_main)
foreach(target IN LISTS launcher_main)
    list(APPEND contract_args --main "$<TARGET_FILE:${target}>")
    list(APPEND contract_depends ${target} "$<TARGET_FILE:${target}>")
endforeach()
list(APPEND contract_args "$<LIST:TRANSFORM,$<TARGET_OBJECTS:platinum_boot>,PREPEND,--main=>")
list(APPEND contract_depends platinum_boot $<TARGET_OBJECTS:platinum_boot>)

set(exports "${launcher_dir}/main-exports.txt")
set(contracts "${launcher_dir}/providers.json")
set(contract_stamp "${launcher_dir}/contracts.stamp")
add_custom_command(OUTPUT "${contract_stamp}" BYPRODUCTS ${launcher_interfaces} "${exports}" "${contracts}"
        "${launcher_dir}/imports.rsp" "${launcher_dir}/provider-registry.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${launcher_tool}"
        --nm /usr/bin/nm --executable-name platinum ${contract_args}
        --imports "${launcher_dir}/imports.rsp" --exports "${exports}" --contracts "${contracts}"
    COMMAND "${CMAKE_COMMAND}" -E touch "${contract_stamp}"
    DEPENDS "${launcher_tool}" ${contract_depends} COMMAND_EXPAND_LISTS VERBATIM)
add_custom_target(platinum_overlay_contracts DEPENDS "${contract_stamp}")
foreach(image IN LISTS launcher_images)
    add_dependencies(${image} platinum_overlay_contracts)
endforeach()

set(bindings "${launcher_dir}/bindings.inc")
add_custom_command(OUTPUT "${bindings}" "${launcher_dir}/bindings.json"
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/verify_overlay_initializers.py"
        "${game_compile_dir}/overlay-initializers.json" ${binding_args}
    COMMAND "${Python3_EXECUTABLE}" -B "${launcher_tool}" --task native_overlay_bindings
        --contracts "${contracts}" ${binding_args} --output "${bindings}"
        --report "${launcher_dir}/bindings.json"
    DEPENDS "${launcher_tool}" "${contracts}" "${PROJECT_SOURCE_DIR}/cmake/verify_overlay_initializers.py"
        "${game_compile_dir}/overlay-initializers.json" ${launcher_images} VERBATIM)
add_executable(platinum hardware_drivers/boot/main.c hardware_drivers/boot/svc_sqrt.c
    "${gen4_shared}/macos/game_overlays.c" "${bindings}")
set_target_properties(platinum PROPERTIES LINKER_LANGUAGE CXX LINK_DEPENDS "${exports}")
target_compile_definitions(platinum PRIVATE PLATINUM_GAME_OVERLAYS)
target_include_directories(platinum PRIVATE "${launcher_dir}" "${PROJECT_SOURCE_DIR}/hardware_drivers/os")
target_link_libraries(platinum PRIVATE ${launcher_main} ${launcher_images} nitro_sdk)
target_link_options(platinum PRIVATE "LINKER:-no_fixup_chains" "LINKER:-export_dynamic"
    "LINKER:-exported_symbols_list,${exports}" "LINKER:-rpath,@executable_path/native-overlays")
add_custom_command(TARGET platinum POST_BUILD
    COMMAND "${Python3_EXECUTABLE}" -B "${launcher_tool}" --task native_dynamic_closure
        "$<TARGET_FILE:platinum>" --report "${launcher_dir}/dynamic-closure.json" VERBATIM)
add_test(NAME platinum_native_startup COMMAND platinum --check-startup)
set_tests_properties(platinum_native_startup PROPERTIES TIMEOUT 30)
