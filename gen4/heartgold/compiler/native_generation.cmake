function(native_generate kind input output)
    if(kind STREQUAL "native")
        cmake_path(RELATIVE_PATH input BASE_DIRECTORY "${game_source}" OUTPUT_VARIABLE member)
        if(member IN_LIST sdk_members)
            gen4_source_job(sdk "" middleware "${input}" "${output}" ${ARGN})
            return()
        endif()
    endif()
    gen4_source_job(native "" "${kind}" "${input}" "${output}" ${ARGN})
endfunction()

function(native_finalize)
    file(GLOB_RECURSE recipes CONFIGURE_DEPENDS "${hg_compiler_dir}/*.py"
        "${hg_compiler_dir}/*.json" "${hg_compiler_dir}/*.json.gz")
    gen4_source_batch(native "${game_source}" "${native_binary}"
        DRIVER "${hg_compiler_dir}/native_sources.py" --task native_source_batch
        RECIPES ${recipes} "${gen4_assembly_script}"
        BARRIER heartgold_native_source_preparation)
    # Every root target can consume these generated headers, including custom
    # compilation commands. One owner completes before any consumer starts.
    get_property(targets DIRECTORY PROPERTY BUILDSYSTEM_TARGETS)
    foreach(target IN LISTS targets)
        if(NOT target STREQUAL "heartgold_native_source_preparation")
            add_dependencies("${target}" heartgold_native_source_preparation)
        endif()
    endforeach()
endfunction()
cmake_language(DEFER CALL native_finalize)

if(GEN4_STAGE STREQUAL "assets")
    set(native_binary "${GEN4_OUTPUT_ROOT}")
    return()
endif()

# One source graph owns ARM9 membership, boot IDs and data layout on both hosts.
set(overlay_selection)
if(WIN32)
    set(native_binary "${GEN4_GENERATED}")
    set(graph_dir "${native_binary}/engine")
    set(hg_native_overlay_header "${graph_dir}/heartgold_overlay_ids.h")
    set(object_format coff)
else()
    set(native_binary "${PROJECT_BINARY_DIR}")
    set(graph_dir "${native_binary}/native-graph")
    set(hg_native_overlay_header "${native_binary}/native/heartgold_overlay_ids.h")
    set(object_format macho)
    set(HEARTGOLD_NATIVE_EXTRA_OVERLAYS "" CACHE STRING "Explicit additional original overlay names")
    set(overlay_selection --select OVY_36 intro_title OVY_62 ds_protect OVY_39 OVY_40 OVY_41
        ${HEARTGOLD_NATIVE_EXTRA_OVERLAYS} OVY_72 OVY_38 OVY_70)
endif()
set(native_root "${native_binary}/native")
set(image_graph "${hg_compiler_dir}/native_image_graph.py")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${game_source}/main.lsf" "${game_source}/global.inc" "${game_source}/heartgold.us/main.sha1"
    "${game_source}/soulsilver.us/main.sha1" "${image_graph}" "${gen4_assembly_script}" "${gen4_nitro_wireless}" "${gen4_guest_link}"
    "${hg_compiler_dir}/native_sources.py" "${hg_compiler_dir}/native_data_ir.py"
    "${hg_compiler_dir}/data/catalogue.json" "${hg_compiler_dir}/guest32/catalogue.json" ${gen4_middleware_tools})
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${image_graph}"
    --game "${game_source}" --out "${graph_dir}" --object-format "${object_format}" ${overlay_selection}
    COMMAND_ERROR_IS_FATAL ANY)
include("${graph_dir}/sources.cmake")
enable_language(ASM)
include("${graph_dir}/main-data.cmake")
if(WIN32)
    include("${graph_dir}/overlay-data.cmake")
endif()

# Keep the lobby in its original overlay. Both hosts use the same validated
# pointer-sized iterator for the original C member and the C++ callers.
function(hg_lobby_abi target)
    foreach(member IN ITEMS lobby_chat_remove_channel.cpp ppw_lobby_get_work.c)
        get_target_property(inputs ${target} SOURCES)
        list(FILTER inputs INCLUDE REGEX "/src/lobby/${member}$")
        list(LENGTH inputs count)
        if(NOT count EQUAL 1)
            message(FATAL_ERROR "Expected one OVY_45 member for ${member}")
        endif()
    endforeach()
    target_compile_options(${target} PRIVATE
        "$<$<COMPILE_LANGUAGE:C,CXX>:-include${native_root}/lib/NitroDWC/src/tree-iterator4.h>")
endfunction()

function(hg_generate_member relative destination)
    set(kind native)
    if(relative IN_LIST windows_adaptations)
        set(kind windows-native)
    endif()
    # The serialized layout is derived from both files. The request source
    # also consumes the original alias map on both platforms.
    set(header include/application/pokewalker/pokewalker_ir_internal.h)
    set(request src/application/pokewalker/pokewalker_ir_requests)
    set(extra)
    if(relative STREQUAL header)
        list(APPEND extra "${game_source}/${request}.c")
    elseif(relative STREQUAL "${request}.c")
        list(APPEND extra "${game_source}/${header}" "${game_source}/${request}.alias-map.json")
    endif()
    native_generate(${kind} "${game_source}/${relative}" "${destination}/${relative}" ${extra})
endfunction()

foreach(relative IN LISTS native_headers)
    hg_generate_member("${relative}" "${native_root}")
endforeach()
list(TRANSFORM native_headers PREPEND "${native_root}/" OUTPUT_VARIABLE header_outputs)
add_custom_target(heartgold_native_headers DEPENDS ${header_outputs})

# Redirect quoted includes that would otherwise bypass the adapted headers.
set(hg_pokemon_vfs "${native_root}/pokemon-abi-vfs.json")
set(roots)
foreach(header pokemon_types_def.h mystery_gift.h field/field_fog.h)
    list(APPEND roots
        "{\"type\":\"file\",\"name\":\"${game_source}/include/${header}\",\"external-contents\":\"${native_root}/include/${header}\"}")
endforeach()
list(JOIN roots "," roots)
file(GENERATE OUTPUT "${hg_pokemon_vfs}" CONTENT
    "{\"version\":0,\"use-external-names\":false,\"roots\":[${roots}]}\n")

# Prepare each native member once, including the ones shared by resident and
# overlay archives. Only the requested archive determines where it is linked.
set(hg_wm_requests lib/NitroSDK/src/wm_requests.c)
set(members ${native_sources} ${overlay_adaptations})
if(WIN32)
    # The complete WM request audit is a separate Mach-O target.
    list(REMOVE_ITEM members "${hg_wm_requests}")
    list(APPEND members ${windows_members})
endif()
list(APPEND members src/poke_overlay.c)
list(REMOVE_DUPLICATES members)
foreach(relative IN LISTS members)
    hg_generate_member("${relative}" "${native_root}")
    set(source "${game_source}/${relative}")
    set(output "${native_root}/${relative}")
    if(NOT WIN32 AND relative STREQUAL "src/poke_overlay.c")
        gen4_replace_member(game_sources "${source}" "${output}")
    elseif(source IN_LIST game_sources)
        list(REMOVE_ITEM game_sources "${source}")
        list(APPEND game_sources "${output}")
    elseif(relative IN_LIST native_sources OR relative STREQUAL "src/poke_overlay.c")
        message(FATAL_ERROR "Adapted source missing from main.lsf: ${relative}")
    endif()
    if((WIN32 AND output IN_LIST game_sources) OR
       (NOT WIN32 AND (relative IN_LIST overlay_adaptations OR relative STREQUAL "src/poke_overlay.c")))
        cmake_path(GET source PARENT_PATH original_dir)
        set_property(SOURCE "${output}" APPEND PROPERTY COMPILE_OPTIONS "-iquote${original_dir}")
    endif()
endforeach()
if(NOT WIN32)
    list(TRANSFORM overlay_adaptations PREPEND "${native_root}/" OUTPUT_VARIABLE overlay_outputs)
    add_custom_target(heartgold_overlay_native_sources ALL DEPENDS ${overlay_outputs})
endif()

# Both hosts use the same MSL parsing, arithmetic, crypto and CARD providers.
# PE keeps the character tables and string helpers in the main archive.
function(hg_resident_runtime target)
    gen4_msl_sources(msl_sources "${native_root}")
    list(POP_BACK msl_sources ctype)
    set(strings "${game_source}/lib/MSL_C/src/msl_string_extras.c")
    if(WIN32)
        set(storage coff-card-spi-storage)
        set(extras "${native_root}/msl_string_extras.c")
        native_generate(windows-native "${strings}" "${extras}")
        target_sources(heartgold_main PRIVATE "${ctype}" "${extras}")
    else()
        set(storage native-card-spi-storage)
        target_sources(${target} PRIVATE "${ctype}" "${strings}")
        set(msl_runtime ${msl_sources} "${ctype}" PARENT_SCOPE)
    endif()
    target_sources(${target} PRIVATE ${msl_sources}
        "${game_source}/lib/MSL_C/src/msl_assert.c"
        "${game_source}/lib/src/nitrocrypto_rc4_init.c")
    foreach(member lib/src/nitrocrypto_rc4_fast lib/NitroSDK/src/card/card_spi_wait
            lib/NitroSDK/src/card/card_spi_wait_cycles lib/NitroSDK/src/card/card_spi_wait_init)
        native_generate(native "${game_source}/${member}.c" "${native_root}/${member}.c")
        target_sources(${target} PRIVATE "${native_root}/${member}.c")
    endforeach()
    set(card "${native_root}/lib/asm/card_spi_storage.c")
    gen4_source_job(sdk "" ${storage} "${game_source}/lib/asm/nitro_sdk_data.s" "${card}")
    target_sources(${target} PRIVATE "${card}")
    add_dependencies(${target} heartgold_native_headers)
endfunction()

# Review the OVY_0 providers once for both native formats. The HTTP providers
# remain in their own overlay, outside this subset.
set(dwc_root lib/NitroDWC/src)
set(dwc_members dwc_main ap_connect_control ap_connect auth_client auth_netcheck
    auth_http auth_request friend_manager match_setup transport gs_platform gp_api
    available_check_poll dwc_login friend_callback friend_list gp_buffer gp_connect
    gp_main gp_operation gp_peer gp_search gp_utility gt_buffer gt_connection gt_socket
    match_browse match_command match_connect match_join match_sync nat_negotiate
    query_report_init sb_query_engine sb_server sb_serverlist server_report persist_data net_common)
set(hg_dwc_sources)
foreach(member IN LISTS dwc_members)
    set(relative "${dwc_root}/${member}.c")
    if(NOT relative IN_LIST overlay_adaptations OR NOT "${game_source}/${relative}" IN_LIST hg_original_image_OVY_0_inputs)
        message(FATAL_ERROR "Unknown OVY_0 provider ${relative}")
    endif()
    list(APPEND hg_dwc_sources "${relative}")
endforeach()

# ABI layout is measured with the target compiler before emitting any assembly.
function(hg_dwc_storage directory abi_target)
    set(driver "${hg_compiler_dir}/native_data_ir.py")
    set(inputs "${driver}" "${gen4_assembly_script}" "${hg_compiler_dir}/data/catalogue.json"
        "${gen4_nitro_wireless}" "${gen4_guest_link}" ${gen4_middleware_tools})
    set(command "${Python3_EXECUTABLE}" -B "${driver}" --task dwc_native_data
        --game "${game_source}" --out "${directory}")
    set(original)
    set(parts main OVY_0 OVY_0_status OVY_0_wireless OVY_0_download OVY_0_qr OVY_0_bulk OVY_0_frontier)
    if(WIN32)
        list(APPEND parts OVY_0_ssid)
        list(APPEND command --coff)
        file(GLOB original CONFIGURE_DEPENDS "${game_source}/lib/NitroDWC/asm/*.s")
    endif()
    set(abi "${directory}/abi.c")
    add_custom_command(OUTPUT "${abi}"
        COMMAND ${command}
        DEPENDS ${inputs} ${hg_dwc_data_inputs} "${hg_compiler_dir}/native_sources.py"
        VERBATIM)
    add_library(${abi_target} OBJECT "${abi}")
    hg_compile_member(${abi_target})
    set(outputs "${directory}/manifest.json")
    foreach(part IN LISTS parts)
        list(APPEND outputs "${directory}/${part}.S")
    endforeach()
    list(APPEND command --abi-object "$<TARGET_OBJECTS:${abi_target}>")
    add_custom_command(OUTPUT ${outputs}
        COMMAND ${command}
        DEPENDS ${abi_target} $<TARGET_OBJECTS:${abi_target}>
            ${inputs} ${hg_dwc_data_inputs} ${original} "${game_source}/main.lsf"
        VERBATIM)
    if(WIN32)
        list(REMOVE_ITEM outputs "${directory}/main.S" "${directory}/OVY_0.S" "${directory}/manifest.json")
        set(dwc_selected "${outputs}" PARENT_SCOPE)
        return()
    endif()
    add_custom_target(heartgold_dwc_data_sources DEPENDS ${outputs})
    set(reports)
    set(objects)
    foreach(part IN LISTS parts)
        set(member heartgold_dwc_data_${part})
        add_library(${member} OBJECT "${directory}/${part}.S")
        add_dependencies(${member} heartgold_dwc_data_sources)
        list(APPEND objects $<TARGET_OBJECTS:${member}>)
        list(APPEND reports "${directory}/${part}-validated.json")
        if(part STREQUAL "main")
            set_property(TARGET ${member} PROPERTY HG_ORIGINAL_OWNER main)
            set(consumer heartgold_main)
        else()
            set_property(TARGET ${member} PROPERTY HG_ORIGINAL_OWNER OVY_0)
            if(part STREQUAL "OVY_0")
                continue()
            endif()
            set(consumer hg_dwc_main)
        endif()
        target_sources(${consumer} PRIVATE $<TARGET_OBJECTS:${member}>)
    endforeach()
    # Measure the ABI and decode the source regions once for all image owners.
    add_custom_command(OUTPUT ${reports}
        COMMAND ${command} --validate ${objects} --owner ${parts}
        DEPENDS ${objects} $<TARGET_OBJECTS:${abi_target}> ${outputs} ${inputs} "${gen4_overlay_tool}"
        VERBATIM)
    add_custom_target(heartgold_dwc_native_data DEPENDS ${reports})
    add_dependencies(heartgold_main heartgold_dwc_native_data)
    add_dependencies(hg_dwc_main heartgold_dwc_native_data)
endfunction()
