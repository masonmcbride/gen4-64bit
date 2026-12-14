# The two cartridges have separate image graphs. Both use the same Mach-O
# layout, provider discovery, binding preflight and post-link closure check.
function(gen4_overlay_contract target directory tool)
    cmake_parse_arguments(PARSE_ARGV 3 link "" "NM" "MAIN;ARGS;DEPENDS;INTERFACES")
    set(stamp "${directory}/contracts.stamp")
    set(exports "${directory}/main-exports.txt")
    set(imports "${directory}/imports.rsp")
    set(contracts "${directory}/providers.json")
    set(artifacts ${link_INTERFACES} "${imports}" "${exports}" "${contracts}" "${directory}/provider-registry.json")
    set(outputs OUTPUT "${stamp}" BYPRODUCTS ${artifacts})
    set(touch "${stamp}")
    if(NOT CMAKE_GENERATOR MATCHES "^Ninja")
        # Make needs explicit outputs to recover a deleted interface file.
        set(outputs OUTPUT "${stamp}" ${artifacts})
        list(APPEND touch ${artifacts})
    endif()
    foreach(library IN LISTS link_MAIN)
        list(APPEND link_ARGS --main "$<TARGET_FILE:${library}>")
        list(APPEND link_DEPENDS ${library} "$<TARGET_FILE:${library}>")
    endforeach()
    add_custom_command(${outputs}
        COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --nm "${link_NM}" ${link_ARGS}
            --imports "${imports}" --exports "${exports}" --contracts "${contracts}"
        COMMAND "${CMAKE_COMMAND}" -E touch ${touch}
        DEPENDS "${tool}" ${link_DEPENDS} COMMAND_EXPAND_LISTS VERBATIM)
    add_custom_target(${target} DEPENDS "${stamp}")
endfunction()

function(gen4_overlay_image target id directory archive)
    set(anchor "${directory}/image_${id}.c")
    file(GENERATE OUTPUT "${anchor}" CONTENT "const unsigned HG_NativeOverlay${id}_ID = ${id};\n")
    add_library(${target} SHARED "${anchor}")
    set_target_properties(${target} PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${directory}"
        INSTALL_NAME_DIR "@rpath" BUILD_WITH_INSTALL_NAME_DIR TRUE)
    target_link_options(${target} PRIVATE "LINKER:-rpath,@loader_path")
    if(archive)
        set(response "${directory}/image_${id}.rsp")
        set_property(TARGET ${target} PROPERTY LINK_DEPENDS
            "${archive};${response};${directory}/image_${id}.link.json")
        target_link_options(${target} PRIVATE "LINKER:-force_load,${archive}" "@${response}")
    endif()
endfunction()

function(gen4_overlay_bindings directory tool images initializers)
    set(bindings "${directory}/bindings.inc")
    set(report "${directory}/bindings.json")
    set(contracts "${directory}/providers.json")
    foreach(image IN LISTS images)
        if(NOT image MATCHES "_image_([0-9]+)$")
            message(FATAL_ERROR "Missing native image ID for ${image}")
        endif()
        list(APPEND args --image "${CMAKE_MATCH_1}=$<TARGET_FILE:${image}>")
        list(APPEND dependencies ${image} "$<TARGET_FILE:${image}>")
    endforeach()
    set(adapter "${gen4_common}/compiler/source_rules.py")
    list(APPEND dependencies "${adapter}" "${initializers}")
    add_custom_command(OUTPUT "${bindings}" "${report}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --verify "${initializers}" ${args}
        COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --task native_overlay_bindings
            --contracts "${contracts}" ${args} --output "${bindings}" --report "${report}"
        COMMAND "${CMAKE_COMMAND}" -E touch_nocreate "${bindings}"
        DEPENDS ${dependencies} "${contracts}" "${tool}" VERBATIM)
endfunction()

function(gen4_link_macos game directory tool)
    # Keep build-root links for tools that inspect the final executable and overlays.
    if(DEFINED ENV{GEN4_OUTPUT_ROOT})
        set(bin "$ENV{GEN4_OUTPUT_ROOT}/bin")
        file(MAKE_DIRECTORY "${bin}")
        set_target_properties(${game} PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${bin}")
        file(CREATE_LINK "${bin}/${game}" "${PROJECT_BINARY_DIR}/${game}" SYMBOLIC)
        file(CREATE_LINK "${PROJECT_BINARY_DIR}/native-overlays" "${bin}/native-overlays" SYMBOLIC)
    endif()

    set(exports "${directory}/main-exports.txt")
    # DS records contain packed pointers that dyld chained fixups cannot encode.
    target_link_options(${game} PRIVATE "LINKER:-no_fixup_chains" "LINKER:-export_dynamic"
        "LINKER:-exported_symbols_list,${exports}")
    target_include_directories(${game} PRIVATE "${directory}")
    set_property(TARGET ${game} APPEND PROPERTY LINK_DEPENDS "${exports}" "${tool}")
    add_custom_command(TARGET ${game} POST_BUILD
        COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --task native_dynamic_closure
            "$<TARGET_FILE:${game}>" --report "${directory}/dynamic-closure.json"
        BYPRODUCTS "${directory}/dynamic-closure.json" VERBATIM)
endfunction()
