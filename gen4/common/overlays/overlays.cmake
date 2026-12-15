# Each game declares its own overlay IDs, membership and initializers.
set(gen4_overlay_tool "${CMAKE_CURRENT_LIST_DIR}/native_overlay_link.py")
if(WIN32)
    set(gen4_image_kind MODULE)
    set(gen4_overlay_dir "${GEN4_GENERATED}/overlay-link")
else()
    set(gen4_image_kind SHARED)
    set(gen4_overlay_dir "${PROJECT_BINARY_DIR}/native-overlays")
endif()

# Build the contract and verify the resulting Mach-O bindings against the
# same set of images. Empty images still participate in binding checks.
function(gen4_overlay_contract game target)
    cmake_parse_arguments(PARSE_ARGV 2 link "" "INITIALIZERS" "MAIN;ARGS;DEPENDS;IMAGES")
    set(directory "${gen4_overlay_dir}")
    set(stamp "${directory}/contracts.stamp")
    set(exports "${directory}/main-exports.txt")
    set(imports "${directory}/imports.rsp")
    set(contracts "${directory}/providers.json")
    # The target that links an archive also describes it to the provider scan.
    # Verified empty slots keep their image but have no archive or link response.
    set(interfaces "${directory}/interfaces/main.tbd")
    set(archives "")
    foreach(image IN LISTS link_IMAGES)
        get_target_property(id ${image} GEN4_IMAGE_ID)
        list(APPEND binding_args --image "${id}=$<TARGET_FILE:${image}>")
        list(APPEND binding_inputs ${image} "$<TARGET_FILE:${image}>")
        get_target_property(archive ${image} GEN4_IMAGE_ARCHIVE)
        if(archive)
            string(APPEND archives "${id}\t${archive}\n")
            list(APPEND link_ARGS --overlay "${id}=${archive}")
            get_target_property(library ${image} GEN4_IMAGE_LIBRARY)
            list(APPEND link_DEPENDS ${library} "${archive}")
            list(APPEND interfaces "${directory}/interfaces/image_${id}.tbd"
                "${directory}/image_${id}.rsp" "${directory}/image_${id}.link.json")
        endif()
    endforeach()
    file(GENERATE OUTPUT "${directory}/archives.tsv" CONTENT "${archives}")
    set(artifacts ${interfaces} "${imports}" "${exports}" "${contracts}" "${directory}/provider-registry.json")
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
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --nm "${CMAKE_NM}"
            --lowerer $<TARGET_FILE:guest32-lower> --executable-name "${game}" ${link_ARGS}
            --imports "${imports}" --exports "${exports}" --contracts "${contracts}"
        COMMAND "${CMAKE_COMMAND}" -E touch ${touch}
        DEPENDS guest32-lower "${gen4_overlay_tool}" ${gen4_source_tools}
            ${link_DEPENDS} COMMAND_EXPAND_LISTS VERBATIM)
    add_custom_target(${target} DEPENDS "${stamp}")
    foreach(image IN LISTS link_IMAGES)
        add_dependencies(${image} ${target})
    endforeach()

    set(bindings "${directory}/bindings.inc")
    set(report "${directory}/bindings.json")
    add_custom_command(OUTPUT "${bindings}" "${report}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --task native_overlay_bindings
            --verify "${link_INITIALIZERS}" --contracts "${contracts}" ${binding_args}
            --output "${bindings}" --report "${report}"
        COMMAND "${CMAKE_COMMAND}" -E touch_nocreate "${bindings}"
        DEPENDS ${binding_inputs} "${contracts}" "${gen4_overlay_tool}" ${gen4_source_tools}
            "${link_INITIALIZERS}" VERBATIM)
    add_custom_target(${game}_overlay_bindings DEPENDS "${bindings}")
endfunction()

function(gen4_overlay_image target id)
    cmake_parse_arguments(PARSE_ARGV 2 image "" "ARCHIVE;OUTPUT_NAME" "")
    if(NOT id MATCHES "^[0-9]+$" OR NOT target MATCHES "_image_${id}$")
        message(FATAL_ERROR "Invalid overlay identity ${target} (${id})")
    endif()
    set(directory "${gen4_overlay_dir}")
    add_library(${target} ${gen4_image_kind} "${gen4_common}/overlays/image.c")
    target_compile_definitions(${target} PRIVATE HG_OVERLAY_ID=${id} HG_OVERLAY_ANCHOR=HG_NativeOverlay${id}_ID)
    if(WIN32)
        set_target_properties(${target} PROPERTIES PREFIX "" OUTPUT_NAME "${image_OUTPUT_NAME}"
            LINKER_LANGUAGE CXX
            LIBRARY_OUTPUT_DIRECTORY "${GEN4_BIN}" RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
        target_link_options(${target} PRIVATE -static -nostartfiles -nostdlib++ LINKER:--entry,HG_OverlayAttach
            LINKER:--error-limit=0 "LINKER:-Map,${CMAKE_CURRENT_BINARY_DIR}/${image_OUTPUT_NAME}.map"
            "@${gen4_overlay_dir}/${id}.rsp")
        return()
    endif()
    set(library "")
    set(archive "${image_ARCHIVE}")
    if(TARGET "${archive}")
        set(library "${archive}")
        set(archive "$<TARGET_FILE:${library}>")
    elseif(archive AND NOT IS_ABSOLUTE "${archive}")
        message(FATAL_ERROR "Missing overlay archive target ${archive}")
    endif()
    set_target_properties(${target} PROPERTIES GEN4_IMAGE_LIBRARY "${library}"
        GEN4_IMAGE_ID "${id}" GEN4_IMAGE_ARCHIVE "${archive}"
        LIBRARY_OUTPUT_DIRECTORY "${directory}"
        INSTALL_NAME_DIR "@rpath" BUILD_WITH_INSTALL_NAME_DIR TRUE
        INSTALL_RPATH "@loader_path" BUILD_WITH_INSTALL_RPATH TRUE)
    if(archive)
        set(response "${directory}/image_${id}.rsp")
        set_property(TARGET ${target} PROPERTY LINK_DEPENDS
            "${archive};${response};${directory}/image_${id}.link.json")
        target_link_options(${target} PRIVATE "LINKER:-force_load,${archive}" "@${response}")
    endif()
endfunction()

# Windows inspects the boot objects before linking the executable.
function(gen4_game game)
    set(entry "${gen4_entry}")
    if(WIN32)
        add_library(gen4_launcher_objects OBJECT "${entry}")
        target_compile_features(gen4_launcher_objects PRIVATE cxx_std_17)
        if(game MATCHES "^(heartgold|platinum)$")
            string(TOUPPER "${game}" layout)
            target_sources(gen4_launcher_objects PRIVATE "${gen4_common}/cartridge/cartridge.c")
            target_compile_definitions(gen4_launcher_objects PRIVATE HG_CARTRIDGE_${layout})
        endif()
        target_compile_definitions(gen4_launcher_objects PRIVATE HG_GAME_REVISION="${HEARTGOLD_COMMIT}"
            GEN4_GAME_NAME="${game}")
        target_link_libraries(gen4_launcher_objects PRIVATE nitro_sdk ntr_guest32)
        target_compile_definitions(gen4_launcher_objects PRIVATE GEN4_GAME_OVERLAYS)
        set(entry $<TARGET_OBJECTS:gen4_launcher_objects>)
    endif()
    add_executable(${game} ${entry})
    target_compile_definitions(${game} PRIVATE GEN4_GAME_OVERLAYS)
    target_compile_features(${game} PRIVATE cxx_std_17)
    target_sources(${game} PRIVATE "${gen4_common}/overlays/game_overlays.c")
    target_include_directories(${game} PRIVATE "${gen4_overlay_dir}")
endfunction()

function(gen4_link_macos game lsf inventory)
    set(directory "${gen4_overlay_dir}")
    # Both the runnable tree and the build-root links must survive relocation.
    set_target_properties(${game} PROPERTIES BUILD_WITH_INSTALL_RPATH TRUE
        INSTALL_RPATH "@executable_path/native-overlays")
    add_dependencies(${game} ${game}_overlay_bindings)
    set(stamp "${directory}/startup-ready.stamp")
    add_custom_command(OUTPUT "${stamp}"
        COMMAND "${CMAKE_COMMAND}" -E time "$<TARGET_FILE:${game}>" --check-startup
        COMMAND "${CMAKE_COMMAND}" -E touch "${stamp}"
        DEPENDS ${game}
        COMMENT "Validating first launch without opening runtime inputs or a window" VERBATIM)
    add_custom_target(${game}_startup_ready ALL DEPENDS "${stamp}")
    add_custom_target(gen4_desktop DEPENDS ${game}_startup_ready ${ARGN})
    add_dependencies(gen4_checks ${game}_startup_ready)
    # Keep build-root links for tools that inspect the final executable and overlays.
    # Ninja can reconfigure without inheriting build.sh's environment.
    set(GEN4_OUTPUT_ROOT "$ENV{GEN4_OUTPUT_ROOT}" CACHE PATH "Desktop build output directory")
    if(GEN4_OUTPUT_ROOT)
        set(bin "${GEN4_OUTPUT_ROOT}/bin")
        file(MAKE_DIRECTORY "${bin}")
        set_target_properties(${game} PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${bin}")
        file(RELATIVE_PATH executable "${PROJECT_BINARY_DIR}" "${bin}/${game}")
        file(RELATIVE_PATH overlays "${bin}" "${directory}")
        file(CREATE_LINK "${executable}" "${PROJECT_BINARY_DIR}/${game}" SYMBOLIC)
        file(CREATE_LINK "${overlays}" "${bin}/native-overlays" SYMBOLIC)
    endif()

    # Analyze the same link inputs for either game without extending the normal build.
    add_custom_target(${game}_image_report
        COMMAND "${Python3_EXECUTABLE}" -B "${inventory}" --task native_graph_report
            --game "${game_source}" --build "${PROJECT_BINARY_DIR}"
            --out "${PROJECT_BINARY_DIR}/native-graph/report" --nm "${CMAKE_NM}"
            --lowerer $<TARGET_FILE:guest32-lower>
        COMMENT "Inspect native objects and bindings against the original image graph"
        VERBATIM)
    add_custom_target(${game}_link_report
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --task native_link_evidence
            --target "${game}" --project "${gen4_root}" --build "${PROJECT_BINARY_DIR}" --lsf "${lsf}"
            --nm "${CMAKE_NM}" --out "${PROJECT_BINARY_DIR}/logs/link-report"
        DEPENDS ${game} VERBATIM)
    set(exports "${directory}/main-exports.txt")
    # DS records contain packed pointers that dyld chained fixups cannot encode.
    target_link_options(${game} PRIVATE "LINKER:-no_fixup_chains" "LINKER:-export_dynamic"
        "LINKER:-exported_symbols_list,${exports}")
    set_property(TARGET ${game} APPEND PROPERTY LINK_DEPENDS "${exports}" "${gen4_overlay_tool}")
    add_custom_command(TARGET ${game} POST_BUILD
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --task native_dynamic_closure
            "$<TARGET_FILE:${game}>" --report "${directory}/dynamic-closure.json"
        BYPRODUCTS "${directory}/dynamic-closure.json" VERBATIM)
endfunction()

# The overlay contracts map each strong symbol to an original image
# before linking. PE uses .def exports and import libraries instead of TBDs.
function(gen4_link_windows_overlays game)
    cmake_parse_arguments(PARSE_ARGV 1 pe "" "INITIALIZERS" "RESIDENT;IMAGES;UNREGISTERED")
    find_program(pe_nm llvm-nm REQUIRED)
    find_program(pe_dlltool llvm-dlltool REQUIRED)
    find_program(pe_readobj llvm-readobj REQUIRED)
    set(cxx_runtime_args)
    set(cxx_runtime_archives)
    foreach(library IN ITEMS libc++.a libunwind.a)
        execute_process(COMMAND "${CMAKE_CXX_COMPILER}" "-print-file-name=${library}"
            OUTPUT_VARIABLE archive OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
        if(NOT EXISTS "${archive}")
            message(FATAL_ERROR "Windows C++ runtime archive missing: ${archive}")
        endif()
        list(APPEND cxx_runtime_args --cxx-runtime "${archive}")
        list(APPEND cxx_runtime_archives "${archive}")
    endforeach()
    set(machine i386:x86-64)
    if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(ARM64|arm64|aarch64)$")
        set(machine arm64)
    endif()
    set(work "${gen4_overlay_dir}")
    set(manifest "${work}/archives.tsv")
    set(stamp "${work}/contracts.stamp")
    set(audit_stamp "${work}/audited.stamp")
    set(names main)
    set(registry "")
    set(boot_files "$<JOIN:$<TARGET_OBJECTS:gen4_launcher_objects>,\t>")
    set(archive_list "main\t${game}.exe\t${boot_files}")
    set(archives gen4_launcher_objects $<TARGET_OBJECTS:gen4_launcher_objects>)
    foreach(library IN LISTS pe_RESIDENT)
        string(APPEND archive_list "\t$<TARGET_FILE:${library}>")
        list(APPEND archives ${library} $<TARGET_FILE:${library}>)
    endforeach()
    string(APPEND archive_list "\n")

    foreach(record IN LISTS pe_IMAGES)
        if(NOT record MATCHES "^([0-9]+)=(.*)$")
            message(FATAL_ERROR "Invalid original overlay ${record}")
        endif()
        set(id "${CMAKE_MATCH_1}")
        string(REPLACE "," ";" parts "${CMAKE_MATCH_2}")
        set(target ${game}_pe_image_${id})
        set(filename "${game}-ov${id}")
        list(APPEND image_targets ${target})
        list(APPEND image_files "$<TARGET_FILE:${target}>")
        list(APPEND names "${id}")
        if(NOT id IN_LIST pe_UNREGISTERED)
            string(APPEND registry "HG_NATIVE_OVERLAY(${id})\n")
        endif()
        string(APPEND archive_list "${id}\t${filename}.dll")
        gen4_overlay_image(${target} "${id}" OUTPUT_NAME "${filename}")
        foreach(library IN LISTS parts)
            target_link_libraries(${target} PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,${library}>")
            string(APPEND archive_list "\t$<TARGET_FILE:${library}>")
            list(APPEND archives ${library} $<TARGET_FILE:${library}>)
        endforeach()
        string(APPEND archive_list "\n")
    endforeach()

    file(GENERATE OUTPUT "${work}/registry.inc" CONTENT "${registry}")
    file(GENERATE OUTPUT "${manifest}" CONTENT "${archive_list}")
    set(interfaces)
    foreach(name IN LISTS names)
        list(APPEND interfaces "${work}/${name}.def" "${work}/${name}.lib" "${work}/${name}.rsp")
    endforeach()
    add_custom_command(OUTPUT "${stamp}" BYPRODUCTS ${interfaces} "${work}/providers.json"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --task pe --manifest "${manifest}" --output "${work}"
            --nm "${pe_nm}" --dlltool "${pe_dlltool}" --machine "${machine}" ${cxx_runtime_args}
        COMMAND "${CMAKE_COMMAND}" -E touch "${stamp}"
        DEPENDS "${gen4_overlay_tool}" ${gen4_source_tools} "${manifest}" ${archives} ${cxx_runtime_archives} VERBATIM)
    add_custom_target(${game}_pe_contracts DEPENDS "${stamp}")
    foreach(target IN LISTS image_targets)
        add_dependencies(${target} ${game}_pe_contracts)
        set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS "${stamp}")
    endforeach()
    if(pe_INITIALIZERS)
        set(initializer_args --initializers "${pe_INITIALIZERS}")
    endif()
    add_custom_command(OUTPUT "${audit_stamp}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_overlay_tool}" --task pe --output "${work}"
            --bin "${GEN4_BIN}" --maps "${CMAKE_CURRENT_BINARY_DIR}" --readobj "${pe_readobj}"
            ${initializer_args}
        COMMAND "${CMAKE_COMMAND}" -E touch "${audit_stamp}"
        DEPENDS "${gen4_overlay_tool}" ${gen4_source_tools} "${work}/providers.json" ${image_targets} ${image_files}
            ${pe_INITIALIZERS} VERBATIM)
    add_custom_target(${game}_pe_audit DEPENDS "${audit_stamp}")
    target_link_libraries(${game} PRIVATE ${pe_RESIDENT})
    target_link_options(${game} PRIVATE "@${work}/main.rsp")
    set_property(TARGET ${game} APPEND PROPERTY LINK_DEPENDS "${stamp}")
    add_dependencies(${game} ${game}_pe_audit)
endfunction()
