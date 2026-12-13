# Original host tools and asset recipes.
if(NOT DEFINED hg_asset_aux)
    set(hg_asset_aux "${hg_asset_build}")
endif()
find_program(HG_ASSET_OBJCOPY NAMES llvm-objcopy)
find_program(HG_ASSET_READELF NAMES llvm-readelf)
if(NOT HG_ASSET_OBJCOPY OR NOT HG_ASSET_READELF)
    # Keg-only LLVM need not be on PATH. Query its installed prefix, never assume it.
    find_program(HOMEBREW_EXECUTABLE NAMES brew)
    if(HOMEBREW_EXECUTABLE)
        execute_process(COMMAND "${HOMEBREW_EXECUTABLE}" --prefix llvm
            OUTPUT_VARIABLE llvm_prefix OUTPUT_STRIP_TRAILING_WHITESPACE
            RESULT_VARIABLE failed ERROR_QUIET)
        if(NOT failed)
            find_program(HG_ASSET_OBJCOPY NAMES llvm-objcopy HINTS "${llvm_prefix}/bin")
            find_program(HG_ASSET_READELF NAMES llvm-readelf HINTS "${llvm_prefix}/bin")
        endif()
    endif()
    if(NOT HG_ASSET_OBJCOPY OR NOT HG_ASSET_READELF)
        message(FATAL_ERROR "Game assets require llvm-objcopy and llvm-readelf. Install LLVM and expose its bin directory through PATH or CMAKE_PROGRAM_PATH.")
    endif()
endif()
find_package(PNG REQUIRED)
find_package(ZLIB REQUIRED)
set(hg_tools "${game_source}/tools")

file(GLOB nitroarc_sources CONFIGURE_DEPENDS "${hg_tools}/nitroarc/src/*.c")
add_executable(hg_nitroarc "${hg_tools}/nitroarc/lib/nitroarc.c" ${nitroarc_sources})
target_include_directories(hg_nitroarc PRIVATE "${hg_tools}/nitroarc/lib/include")
set_target_properties(hg_nitroarc PROPERTIES OUTPUT_NAME nitroarc)
add_executable(hg_nitroarc_index "${hg_asset_source}/compiler/assets/tool.c"
    "${hg_tools}/nitroarc/src/common.c" "${hg_tools}/nitroarc/lib/nitroarc.c")
target_compile_definitions(hg_nitroarc_index PRIVATE HG_ASSET_NITROARC_INDEX)
target_include_directories(hg_nitroarc_index PRIVATE "${hg_tools}"
    "${hg_tools}/nitroarc/lib/include")
set_target_properties(hg_nitroarc_index PROPERTIES OUTPUT_NAME nitroarc-index)
add_library(hg_msgenc_core OBJECT
    "${hg_tools}/msgenc/Options.cpp" "${hg_tools}/msgenc/MessagesConverter.cpp"
    "${hg_tools}/msgenc/MessagesDecoder.cpp" "${hg_tools}/msgenc/MessagesEncoder.cpp"
    "${hg_tools}/msgenc/Gmm.cpp" "${hg_tools}/msgenc/pugixml.cpp")
target_compile_features(hg_msgenc_core PRIVATE cxx_std_17)
target_compile_options(hg_msgenc_core PRIVATE -O2)
target_compile_definitions(hg_msgenc_core PRIVATE NDEBUG)
add_executable(hg_msgenc "${hg_tools}/msgenc/msgenc.cpp" $<TARGET_OBJECTS:hg_msgenc_core>)
target_compile_features(hg_msgenc PRIVATE cxx_std_17)
target_compile_definitions(hg_msgenc PRIVATE NDEBUG)
set_target_properties(hg_msgenc PROPERTIES OUTPUT_NAME msgenc)
add_executable(hg_jsonproc "${hg_tools}/jsonproc/jsonproc.cpp")
target_compile_features(hg_jsonproc PRIVATE cxx_std_11)
target_include_directories(hg_jsonproc PRIVATE "${hg_tools}/jsonproc")
set_target_properties(hg_jsonproc PROPERTIES OUTPUT_NAME jsonproc)
set(gfx "${hg_tools}/nitrogfx")
add_library(hg_nitrogfx_core OBJECT
    "${gfx}/main.c" "${gfx}/convert_png.c" "${gfx}/gfx.c" "${gfx}/jasc_pal.c"
    "${gfx}/lz.c" "${gfx}/rl.c" "${gfx}/util.c" "${gfx}/font.c"
    "${gfx}/huff.c" "${gfx}/json.c" "${gfx}/cJSON.c")
target_compile_features(hg_nitrogfx_core PRIVATE c_std_17)
target_compile_definitions(hg_nitrogfx_core PRIVATE PNG_SKIP_SETJMP_CHECK main=hg_nitrogfx_entry)
target_compile_options(hg_nitrogfx_core PRIVATE -O2)
target_link_libraries(hg_nitrogfx_core PRIVATE PNG::PNG ZLIB::ZLIB)
add_executable(hg_nitrogfx "${hg_asset_source}/compiler/assets/tool.c" $<TARGET_OBJECTS:hg_nitrogfx_core>)
target_link_libraries(hg_nitrogfx PRIVATE PNG::PNG ZLIB::ZLIB)
set_target_properties(hg_nitrogfx PROPERTIES OUTPUT_NAME nitrogfx)
add_executable(hg_asset_compiler "${hg_asset_source}/compiler/assets/compiler.cpp"
    $<TARGET_OBJECTS:hg_nitrogfx_core>
    $<TARGET_OBJECTS:hg_msgenc_core>)
target_compile_features(hg_asset_compiler PRIVATE cxx_std_17)
target_compile_options(hg_asset_compiler PRIVATE -O2)
target_compile_definitions(hg_asset_compiler PRIVATE NDEBUG)
target_include_directories(hg_asset_compiler PRIVATE "${hg_tools}/jsonproc" "${hg_tools}/msgenc")
target_link_libraries(hg_asset_compiler PRIVATE PNG::PNG ZLIB::ZLIB)
if(NOT APPLE)
    find_package(OpenSSL REQUIRED COMPONENTS Crypto)
    target_link_libraries(hg_asset_compiler PRIVATE OpenSSL::Crypto)
endif()
# Bound recipe groups to 32 members; an edit rebuilds at most one group.
function(hg_asset_json_string result value)
    # Most manifest fields are ordinary paths/flags. Their bytes need no JSON
    # escaping, so avoid five string-copy operations per field.
    if("${value}" MATCHES "^[A-Za-z0-9_./:+ =@,()<>-]*$")
        set(${result} "\"${value}\"" PARENT_SCOPE)
        return()
    endif()

    string(REPLACE "\\" "\\\\" value "${value}")
    string(REPLACE "\"" "\\\"" value "${value}")
    string(REPLACE "\n" "\\n" value "${value}")
    string(REPLACE "\r" "\\r" value "${value}")
    string(REPLACE "\t" "\\t" value "${value}")
    set(${result} "\"${value}\"" PARENT_SCOPE)
endfunction()

function(hg_asset_batches target kind work output_dir sources)
    set(common)
    foreach(argument IN LISTS ARGN)
        hg_asset_json_string(quoted "${argument}")
        list(APPEND common "${quoted}")
    endforeach()
    list(JOIN common "," common)
    hg_asset_json_string(work_json "${work}")
    hg_asset_json_string(output_json "${output_dir}")
    list(LENGTH sources total)
    set(index 0)
    set(batch 0)
    set(inputs)
    set(outputs)
    set(byproducts)
    set(source_json)
    foreach(source IN LISTS sources)
        get_filename_component(stem "${source}" NAME_WE)
        list(APPEND inputs "${source}")
        list(APPEND outputs "${output_dir}/${stem}.bin")
        list(APPEND byproducts "${work}/${stem}.o" "${work}/${stem}.d")
        if(kind STREQUAL "zone")
            list(APPEND byproducts "${work}/${stem}.s")
        endif()
        hg_asset_json_string(quoted "${source}")
        list(APPEND source_json "${quoted}")
        math(EXPR index "${index}+1")
        list(LENGTH inputs count)
        if(count EQUAL 32 OR index EQUAL total)
            set(manifest "${work}/batch-${batch}.json")
            set(batch_dep "${work}/batch-${batch}.d")
            list(JOIN source_json "," source_json)
            file(GENERATE OUTPUT "${manifest}" CONTENT
                "{\"kind\":\"${kind}\",\"work\":${work_json},\"output\":${output_json},\"common\":[${common}],\"sources\":[${source_json}]}\n")
            add_custom_command(OUTPUT ${outputs}
                BYPRODUCTS ${byproducts} "${batch_dep}"
                COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/assets/asset_manifest.py" --task build_asset_batch
                    --manifest "${manifest}" --depfile "${batch_dep}"
                DEPENDS ${inputs} "${manifest}" ${hg_asset_batch_dependencies}
                    "${hg_cmake_dir}/assets/asset_manifest.py"
                    "${hg_cmake_dir}/assets/asset_manifest.py"
                    "${hg_cmake_dir}/assets/asset_manifest.py"
                DEPFILE "${batch_dep}"
                COMMENT "Generating ${target}: batch ${batch} (${count} original recipes)"
                VERBATIM)
            math(EXPR batch "${batch}+1")
            set(inputs)
            set(outputs)
            set(byproducts)
            set(source_json)
        endif()
    endforeach()
endfunction()

# native_assets.cmake
# Source-owned asset plans. Every output has one producer; no per-member shells.
function(hg_asset_array output)
    set(items)
    foreach(value IN LISTS ARGN)
        hg_asset_json_string(quoted "${value}")
        list(APPEND items "${quoted}")
    endforeach()
    list(JOIN items "," items)
    set(${output} "[${items}]" PARENT_SCOPE)
endfunction()

function(hg_asset_host_job group kind inputs outputs)
    hg_asset_array(input_json ${inputs})
    hg_asset_array(output_json ${outputs})
    hg_asset_array(arguments ${ARGN})
    set(job "{\"kind\":\"${kind}\",\"inputs\":${input_json},\"outputs\":${output_json},\"args\":${arguments}}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_${group}_JOBS "${job}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_${group}_OUTPUTS ${outputs})
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_${group}_INPUTS ${inputs})
    set_source_files_properties(${outputs} PROPERTIES GENERATED TRUE)
endfunction()

function(hg_asset_gfx input output)
    set(inputs "${input}")
    if(EXISTS "${input}.key")
        list(APPEND inputs "${input}.key")
    endif()
    hg_asset_host_job(graphics gfx "${inputs}" "${output}" nitrogfx "${input}" "${output}" ${ARGN})
endfunction()

function(hg_native_asset_data target kind work output_dir sources)
    foreach(source IN LISTS sources)
        get_filename_component(stem "${source}" NAME_WE)
        file(RELATIVE_PATH relative "${game_source}" "${source}")
        set(output "${output_dir}/${stem}.bin")
        hg_asset_json_string(source_json "${relative}")
        hg_asset_json_string(output_json "${output}")
        set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_JOBS "{\"source\":${source_json},\"output\":${output_json}}")
        set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_OUTPUTS "${output}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_INPUTS "${source}")
        set_source_files_properties("${output}" PROPERTIES GENERATED TRUE)
    endforeach()
endfunction()

function(hg_native_assets_finalize)
    foreach(group messages graphics data)
        get_property(jobs GLOBAL PROPERTY HG_ASSET_${group}_JOBS)
        get_property(outputs GLOBAL PROPERTY HG_ASSET_${group}_OUTPUTS)
        get_property(inputs GLOBAL PROPERTY HG_ASSET_${group}_INPUTS)
        list(REMOVE_DUPLICATES outputs)
        list(REMOVE_DUPLICATES inputs)
        # Internal outputs are scheduled by the batch compiler itself.
        # Ninja tracks only dependencies external to this batch.
        set(external_inputs ${inputs})
        list(REMOVE_ITEM external_inputs ${outputs})
        list(JOIN jobs ",\n" jobs)
        set(raw "${hg_asset_aux}/asset-plans/${group}.source.json")
        file(CONFIGURE OUTPUT "${raw}" CONTENT "{\"mode\":\"${group}\",\"jobs\":[${jobs}]}\n" @ONLY)
        if(NOT group STREQUAL "data")
            execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${hg_asset_source}/compiler/guest32/closure.py" --task plan
                --plan "${raw}" --prepare COMMAND_ERROR_IS_FATAL ANY)
            file(READ "${hg_asset_aux}/asset-plans/${group}.source.ordered.json" ordered)
            string(JSON jobs GET "${ordered}" jobs)
        else()
            set(jobs "[${jobs}]")
        endif()
        set(plan "${hg_asset_aux}/asset-plans/${group}.json")
        set(receipt "${hg_asset_aux}/asset-plans/${group}-receipt.json")
        set(report "${hg_asset_aux}/asset-plans/${group}-profile.json")
        set(mode "host")
        if(group STREQUAL "data")
            set(mode "data")
        endif()
        file(GENERATE OUTPUT "${plan}" CONTENT
            "{\"mode\":\"${mode}\",\"binary\":\"${hg_asset_build}\",\"game\":\"${game_source}\",\"ntr\":\"${ntr_source}\",\"generated\":\"${hg_asset_build}/generated/files\",\"catalogue\":\"${hg_asset_source}/compiler/assets/constants.json.gz\",\"receipt\":\"${receipt}\",\"workers\":4,\"common\":[\"$<TARGET_FILE:PNG::PNG>\",\"$<TARGET_FILE:ZLIB::ZLIB>\"],\"jobs\":${jobs}}\n")
        add_custom_command(
            OUTPUT ${outputs}
            COMMAND $<TARGET_FILE:hg_asset_compiler> "${plan}" "${report}"
            DEPENDS hg_asset_compiler
                $<TARGET_FILE:hg_asset_compiler>
                "${plan}"
                "${hg_asset_source}/compiler/assets/constants.json.gz"
                ${external_inputs}
            WORKING_DIRECTORY "${hg_asset_build}"
            COMMENT "Generating declared ${group} assets"
            VERBATIM)
        add_custom_target(heartgold_asset_${group} DEPENDS ${outputs})
    endforeach()
    add_dependencies(heartgold_asset_messages hg_asset_trainer_gmm)
    add_dependencies(heartgold_msg_assets heartgold_asset_messages)
    add_dependencies(heartgold_asset_data heartgold_msg_assets)
    foreach(target heartgold_scr_seq_assets heartgold_move_script_assets heartgold_subscript_assets heartgold_zone_event_assets)
        add_dependencies(${target} heartgold_asset_data)
    endforeach()
    get_property(archives GLOBAL PROPERTY HG_ASSET_ARCHIVE_TARGETS)
    foreach(target IN LISTS archives)
        if(NOT target MATCHES "heartgold_(scr_seq|move_script|subscript|zone_event)_assets")
            add_dependencies(${target} heartgold_asset_graphics heartgold_asset_data)
        endif()
    endforeach()
    add_dependencies(heartgold_sound_archive_assets heartgold_asset_graphics)
endfunction()
cmake_language(DEFER CALL hg_native_assets_finalize)

function(hg_native_asset_record source output)
    file(RELATIVE_PATH relative "${game_source}" "${source}")
    hg_asset_json_string(source_json "${relative}")
    hg_asset_json_string(output_json "${output}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_JOBS "{\"source\":${source_json},\"output\":${output_json}}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_OUTPUTS "${output}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_data_INPUTS "${source}")
    set_source_files_properties("${output}" PROPERTIES GENERATED TRUE)
endfunction()


set(elf_reader "${hg_asset_aux}/native-tools/o2narc/RelocElfReader.cpp")
native_generate(o2narc-reader "${hg_tools}/o2narc/RelocElfReader.cpp" "${elf_reader}")
add_executable(hg_o2narc
    "${hg_tools}/o2narc/o2narc.cpp" "${hg_tools}/o2narc/Options.cpp" "${elf_reader}")
target_compile_features(hg_o2narc PRIVATE cxx_std_17)
target_include_directories(hg_o2narc PRIVATE "${hg_tools}/o2narc")
set_target_properties(hg_o2narc PROPERTIES OUTPUT_NAME o2narc)

# A NARC always has explicit member inputs and original ordering/exclusions.
function(hg_narc target relative directory)
    if(NOT ARGN)
        message(FATAL_ERROR "Empty original archive recipe: ${relative}")
    endif()
    set(original "${game_source}/files/${relative}")
    set(metadata)
    foreach(name .narcorder .narcignore)
        if(EXISTS "${original}/${name}")
            if(NOT "${directory}" STREQUAL "${original}")
                configure_file("${original}/${name}" "${directory}/${name}" COPYONLY)
            endif()
            list(APPEND metadata "${directory}/${name}")
        endif()
    endforeach()
    set(archive "${hg_asset_build}/generated/files/${relative}.narc")
    set(index "${hg_asset_build}/generated/files/${relative}.naix")
    get_filename_component(parent "${archive}" DIRECTORY)
    add_custom_command(OUTPUT "${archive}" "${index}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND $<TARGET_FILE:hg_nitroarc> -cf "${archive}" --index-namespace "${directory}"
        DEPENDS hg_nitroarc ${ARGN} ${metadata}
        VERBATIM)
    add_custom_target(${target} DEPENDS "${archive}" "${index}")
    set_property(GLOBAL APPEND PROPERTY HG_ASSET_ARCHIVE_TARGETS "${target}")
endfunction()

# Script/event indices depend on original member names, not payload bytes.
# Both phases use one declared order and Nintendo's existing tool algorithms.
function(hg_ordered_archive target relative directory)
    if(NOT ARGN)
        message(FATAL_ERROR "Empty original archive recipe: ${relative}")
    endif()
    set(order "${hg_asset_build}/generated/${target}-order.txt")
    set(contents "")
    foreach(member IN LISTS ARGN)
        get_filename_component(name "${member}" NAME)
        string(APPEND contents "${name}\n")
    endforeach()
    file(GENERATE OUTPUT "${order}" CONTENT "${contents}")
    set(archive "${hg_asset_build}/generated/files/${relative}.narc")
    set(index "${hg_asset_build}/generated/files/${relative}.naix")
    get_filename_component(parent "${archive}" DIRECTORY)
    add_custom_command(OUTPUT "${index}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND $<TARGET_FILE:hg_nitroarc_index> "${archive}" "${order}"
        DEPENDS hg_nitroarc_index "${order}" VERBATIM)
    add_custom_target(${target}_index DEPENDS "${index}")
    add_custom_command(OUTPUT "${archive}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND $<TARGET_FILE:hg_nitroarc> -cf "${archive}" -T "${order}" -E "*" "${directory}"
        DEPENDS hg_nitroarc "${order}" ${ARGN} VERBATIM)
    add_custom_target(${target} DEPENDS "${archive}")
    add_dependencies(${target} ${target}_index)
endfunction()

set(matrix "${game_source}/files/fielddata/mapmatrix/map_matrix")
file(GLOB matrix_members CONFIGURE_DEPENDS "${matrix}/map_matrix_*.bin")
hg_narc(heartgold_mapmatrix_assets "fielddata/mapmatrix/map_matrix" "${matrix}" ${matrix_members})
# heartgold_messages.cmake
# Original message encoding rules from pinned pokeheartgold/msg.mk.
set(hg_msg_source "${game_source}/files/msgdata/msg")
set(hg_msg_dir "${hg_asset_build}/generated/files/msgdata/msg")
set(hg_msg_mk "${game_source}/files/msgdata/msg.mk")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_msg_mk}")

file(GLOB hg_gmms CONFIGURE_DEPENDS "${hg_msg_source}/*.gmm")

set(hg_trainer_gmm "${hg_msg_dir}/msg_0729.gmm")
add_custom_command(
    OUTPUT "${hg_trainer_gmm}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_msg_dir}"
    COMMAND $<TARGET_FILE:hg_jsonproc>
        "${game_source}/files/poketool/trainer/trainers.json"
        "${game_source}/files/poketool/trainer/trname.json.txt"
        "${hg_trainer_gmm}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/assets/asset_manifest.py"
        --task escape_gmm --input "${hg_trainer_gmm}"
    DEPENDS hg_jsonproc
        "${game_source}/files/poketool/trainer/trainers.json"
        "${game_source}/files/poketool/trainer/trname.json.txt"
        "${hg_cmake_dir}/assets/asset_manifest.py"
    VERBATIM)

add_custom_target(hg_asset_trainer_gmm DEPENDS "${hg_trainer_gmm}")

list(APPEND hg_gmms "${hg_trainer_gmm}")

# Sort by message filename, not absolute source path.
# The generated trainer message must occupy its original archive index.
set(hg_named_gmms)
foreach(gmm IN LISTS hg_gmms)
    get_filename_component(name "${gmm}" NAME)
    list(APPEND hg_named_gmms "${name}|${gmm}")
endforeach()
list(SORT hg_named_gmms)

set(hg_gmms)
foreach(entry IN LISTS hg_named_gmms)
    string(REGEX REPLACE "^[^|]*\\|" "" gmm "${entry}")
    list(APPEND hg_gmms "${gmm}")
endforeach()
file(READ "${hg_msg_mk}" hg_msg_rules)

set(hg_bins)
set(hg_archive_order "")
foreach(gmm IN LISTS hg_gmms)
    get_filename_component(stem "${gmm}" NAME_WE)
    set(bin "${hg_msg_dir}/${stem}.bin")
    set(header "${hg_msg_dir}/${stem}.h")

    string(REGEX MATCH
        "files/msgdata/msg/${stem}\\.bin: MSGENCFLAGS \\+= -k (0x[0-9A-Fa-f]+)"
        found "${hg_msg_rules}")

    set(key_args)
    if(found)
        list(APPEND key_args -k "${CMAKE_MATCH_1}")
    endif()

    hg_asset_host_job(messages message "${gmm};${game_source}/charmap.txt;${hg_msg_mk}" "${bin};${header}"
        msgenc -e -c "${game_source}/charmap.txt" --gmm
        -H "generated/files/msgdata/msg/${stem}.h" ${key_args} "${gmm}" "${bin}")

    list(APPEND hg_bins "${bin}")
    string(APPEND hg_archive_order "${stem}.bin\n")
endforeach()

set(hg_order "${hg_asset_build}/generated/message-order.txt")
file(GENERATE OUTPUT "${hg_order}" CONTENT "${hg_archive_order}")

set(hg_narc "${hg_asset_build}/generated/files/msgdata/msg.narc")
set(hg_naix "${hg_asset_build}/generated/files/msgdata/msg.naix")

add_custom_command(
    OUTPUT "${hg_narc}" "${hg_naix}"
    COMMAND $<TARGET_FILE:hg_nitroarc>
        -cf "${hg_narc}" --index-namespace
        -T "${hg_order}" -E "*"
        "${hg_msg_dir}"
    DEPENDS hg_nitroarc ${hg_bins} "${hg_order}"
    VERBATIM)

add_custom_target(heartgold_msg_assets DEPENDS "${hg_narc}" "${hg_naix}")

list(LENGTH hg_gmms hg_count)
message(STATUS "HeartGold: Dialogue & interface - ${hg_count} text banks configured (NPC conversations, battle messages, menus, Pokedex and item descriptions)")

# graphics.cmake
# --- otherpoke ---
# Build the original HeartGold otherpoke archive from its conversion manifest.
set(hg_other_source "${game_source}/files/poketool/pokegra")
set(hg_other_manifest "${hg_other_source}/otherpoke.txt")
set(hg_other_build
    "${hg_asset_build}/generated/files/poketool/pokegra/build-otherpoke")

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_other_manifest}")

file(STRINGS "${hg_other_manifest}" hg_other_lines)

set(hg_other_outputs)
foreach(instruction IN LISTS hg_other_lines)
    string(STRIP "${instruction}" instruction)
    if(instruction STREQUAL "" OR instruction MATCHES "^#")
        continue()
    endif()

    separate_arguments(parts UNIX_COMMAND "${instruction}")
    list(LENGTH parts count)
    if(count LESS 3)
        message(FATAL_ERROR "Invalid otherpoke instruction: ${instruction}")
    endif()

    list(GET parts 0 relative_input)
    list(GET parts 1 relative_output)
    list(REMOVE_AT parts 0 1)

    set(input "${game_source}/${relative_input}")
    set(output "${relative_output}")
    set(expected_prefix "files/poketool/pokegra/build-otherpoke/")

    string(FIND "${relative_output}" "${expected_prefix}" prefix_pos)
    if(NOT prefix_pos EQUAL 0)
        message(FATAL_ERROR "Unexpected otherpoke output: ${relative_output}")
    endif()

    string(REPLACE "${expected_prefix}" "${hg_other_build}/"
        output "${relative_output}")

    if(NOT EXISTS "${input}")
        message(FATAL_ERROR "Missing original sprite: ${input}")
    endif()

    set(inputs "${input}" "${hg_other_manifest}")
    if(EXISTS "${input}.key")
        list(APPEND inputs "${input}.key")
    endif()

    hg_asset_gfx("${input}" "${output}" ${parts})

    list(APPEND hg_other_outputs "${output}")
endforeach()

list(LENGTH hg_other_outputs hg_other_count)
if(NOT hg_other_count EQUAL 261)
    message(FATAL_ERROR
        "Expected 261 original otherpoke conversions, found ${hg_other_count}")
endif()

hg_narc(heartgold_otherpoke_assets "poketool/pokegra/otherpoke"
    "${hg_other_build}" ${hg_other_outputs})

# --- graphics ---
# Original Nitro graphics conversions. Each specification is input|output|flags.
function(hg_graphics_archive target relative_archive)
    set(source "${game_source}/files/${relative_archive}")
    set(output "${hg_asset_build}/generated/files/${relative_archive}")
    set(members)
    foreach(spec IN LISTS ARGN)
        string(REPLACE "|" ";" fields "${spec}")
        list(LENGTH fields count)
        if(NOT count EQUAL 3)
            message(FATAL_ERROR "Invalid original graphics conversion: ${spec}")
        endif()
        list(GET fields 0 input_name)
        list(GET fields 1 output_name)
        list(GET fields 2 options)
        separate_arguments(flags UNIX_COMMAND "${options}")
        set(input "${source}/${input_name}")
        if(NOT EXISTS "${input}")
            message(FATAL_ERROR "Missing original graphics source: ${input}")
        endif()
        set(inputs "${input}")
        if(EXISTS "${input}.key")
            list(APPEND inputs "${input}.key")
        endif()
        set(member "${output}/${output_name}")
        hg_asset_gfx("${input}" "${member}" ${flags})
        list(APPEND members "${member}")
    endforeach()
    hg_narc(${target} "${relative_archive}" "${output}" ${members})
endfunction()

# Original files/data/sbox_gra.mk and graphics_files_rules.mk.
hg_graphics_archive(heartgold_sbox_assets "data/sbox_gra"
    "sbox_gra.png|sbox_gra.NCLR|-bitdepth 4 -nopad -pcmp"
    "sbox_gra.png|sbox_gra.NCGR|-version101 -sopc")
hg_graphics_archive(heartgold_camera_assets "graphic/camera_viewfinder"
    "camera_viewfinder.png|camera_viewfinder.NCLR|"
    "camera_viewfinder.png|camera_viewfinder.NCGR.lz|-version101 -sopc"
    "camera_viewfinder.NSCR|camera_viewfinder.NSCR.lz|")

# Original preview_graphic recipes: paired PNG palettes/characters and NSCR data.
set(hg_preview_source "${game_source}/files/fielddata/graphic/preview_graphic/preview_graphic")
foreach(metadata .narcorder .narcignore)
    if(NOT EXISTS "${hg_preview_source}/${metadata}")
        message(FATAL_ERROR "Missing original preview metadata: ${metadata}")
    endif()
endforeach()
file(GLOB hg_preview_pngs CONFIGURE_DEPENDS "${hg_preview_source}/*.png")
file(GLOB hg_preview_screens CONFIGURE_DEPENDS "${hg_preview_source}/*.NSCR")
list(LENGTH hg_preview_pngs hg_preview_png_count)
list(LENGTH hg_preview_screens hg_preview_screen_count)
if(hg_preview_png_count EQUAL 0 OR NOT hg_preview_png_count EQUAL hg_preview_screen_count)
    message(FATAL_ERROR "Unexpected original map preview asset counts")
endif()
set(hg_preview_conversions)
foreach(png IN LISTS hg_preview_pngs)
    get_filename_component(stem "${png}" NAME_WE)
    list(APPEND hg_preview_conversions
        "${stem}.png|${stem}.NCLR|-bitdepth 8 -nopad"
        "${stem}.png|${stem}.NCGR.lz|-bitdepth 8 -version101 -sopc")
endforeach()
foreach(screen IN LISTS hg_preview_screens)
    get_filename_component(name "${screen}" NAME)
    list(APPEND hg_preview_conversions "${name}|${name}.lz|")
endforeach()
hg_graphics_archive(heartgold_preview_assets
    "fielddata/graphic/preview_graphic/preview_graphic" ${hg_preview_conversions})

# These archives already contain original Nintendo binary graphics. Packing their
# read-only directories directly avoids a second copied resource tree.
set(hg_graphics_root "${game_source}/files")
file(GLOB hg_record_members CONFIGURE_DEPENDS
    "${hg_graphics_root}/application/record/record/*.bin"
    "${hg_graphics_root}/application/record/record/*.NCLR")
hg_narc(heartgold_record_assets "application/record/record"
    "${hg_graphics_root}/application/record/record" ${hg_record_members})
file(GLOB hg_plist_members CONFIGURE_DEPENDS
    "${hg_graphics_root}/graphic/plist_gra/*.NANR"
    "${hg_graphics_root}/graphic/plist_gra/*.NCER"
    "${hg_graphics_root}/graphic/plist_gra/*.NCGR"
    "${hg_graphics_root}/graphic/plist_gra/*.NCLR"
    "${hg_graphics_root}/graphic/plist_gra/*.NSCR")
hg_narc(heartgold_plist_assets "graphic/plist_gra"
    "${hg_graphics_root}/graphic/plist_gra" ${hg_plist_members})
file(GLOB hg_item_icon_members CONFIGURE_DEPENDS
    "${hg_graphics_root}/itemtool/itemdata/item_icon/*.NANR"
    "${hg_graphics_root}/itemtool/itemdata/item_icon/*.NCLR"
    "${hg_graphics_root}/itemtool/itemdata/item_icon/*.NCGR"
    "${hg_graphics_root}/itemtool/itemdata/item_icon/*.NCER")
hg_narc(heartgold_item_icon_assets "itemtool/itemdata/item_icon"
    "${hg_graphics_root}/itemtool/itemdata/item_icon" ${hg_item_icon_members})

# Original Name Entry assets: palettes are copied, other binary graphics compressed.
set(hg_namein_source "${hg_graphics_root}/data/namein")
set(hg_namein_output "${hg_asset_build}/generated/files/data/namein")
file(GLOB hg_namein_sources CONFIGURE_DEPENDS "${hg_namein_source}/namein_*")
list(LENGTH hg_namein_sources hg_namein_count)
if(NOT hg_namein_count EQUAL 19)
    message(FATAL_ERROR "Expected 19 original namein assets, found ${hg_namein_count}")
endif()
set(hg_namein_members)
foreach(input IN LISTS hg_namein_sources)
    get_filename_component(name "${input}" NAME)
    if(name MATCHES "\\.NCLR$")
        set(output "${hg_namein_output}/${name}")
        hg_asset_host_job(graphics copy "${input}" "${output}")
    else()
        set(output "${hg_namein_output}/${name}.lz")
        hg_asset_gfx("${input}" "${output}")
    endif()
    list(APPEND hg_namein_members "${output}")
endforeach()
hg_narc(heartgold_namein_assets "data/namein" "${hg_namein_output}" ${hg_namein_members})

# --- ppark ---
# Original Pal Park JSON and C records; no runtime header overrides or copies.
set(hg_ppark_source "${game_source}/files/arc")
set(hg_ppark_work "${hg_asset_build}/generated/ppark")
set(hg_ppark_members "${hg_asset_build}/generated/files/arc/ppark")
set(hg_ppark_types "${hg_ppark_work}/ppark_data.h")
native_generate(ppark-types "${game_source}/include/catching_show.h" "${hg_ppark_types}")
set(hg_ppark_c "${hg_ppark_work}/ppark.c")
set(hg_ppark_obj "${hg_ppark_work}/ppark.o")
set(hg_ppark_bin "${hg_ppark_members}/000.bin")
set(hg_ppark_dep "${hg_ppark_work}/ppark.d")
hg_native_asset_record("${hg_ppark_source}/ppark.json" "${hg_ppark_bin}")
hg_narc(heartgold_ppark_assets "arc/ppark" "${hg_ppark_members}" "${hg_ppark_bin}")


# scripts.cmake
# --- zone event ---
# Original HeartGold zone-event archive, compiled for DS data layout.

set(hg_zone_source
    "${game_source}/files/fielddata/eventdata/zone_event")
set(hg_zone_template
    "${game_source}/files/fielddata/eventdata/zone_event.json.txt")
set(hg_zone_build
    "${hg_asset_build}/generated/zone_event")

file(GLOB hg_zone_jsons CONFIGURE_DEPENDS
    "${hg_zone_source}/*.json")
list(SORT hg_zone_jsons)

list(LENGTH hg_zone_jsons hg_zone_count)

# Original archive member numbers must be contiguous.
set(hg_zone_expected_id 0)

foreach(json IN LISTS hg_zone_jsons)
    get_filename_component(stem "${json}" NAME_WE)

    if(NOT stem MATCHES "^[0-9][0-9][0-9]_")
        message(FATAL_ERROR "Invalid zone-event filename: ${stem}")
    endif()

    string(SUBSTRING "${stem}" 0 3 member_id)
    string(REGEX REPLACE "^0+" "" member_id "${member_id}")

    if(member_id STREQUAL "")
        set(member_id 0)
    endif()

    if(NOT member_id EQUAL hg_zone_expected_id)
        message(FATAL_ERROR
            "Zone-event archive member mismatch at ${stem}; "
            "expected ${hg_zone_expected_id}")
    endif()

    math(EXPR hg_zone_expected_id "${hg_zone_expected_id} + 1")
endforeach()

set(hg_zone_binaries)

set(hg_asset_batch_dependencies hg_jsonproc "${hg_zone_template}")
hg_native_asset_data("Map interactions" zone "${hg_zone_build}" "${hg_zone_build}" "${hg_zone_jsons}"
    --template "${hg_zone_template}" --jsonproc "$<TARGET_FILE:hg_jsonproc>"
    --clang "${CMAKE_C_COMPILER}" --objcopy "${HG_ASSET_OBJCOPY}" --readelf "${HG_ASSET_READELF}"
    --game "${game_source}" --libntr "${ntr_source}")
foreach(json IN LISTS hg_zone_jsons)
    get_filename_component(stem "${json}" NAME_WE)
    list(APPEND hg_zone_binaries "${hg_zone_build}/${stem}.bin")
endforeach()

hg_ordered_archive(heartgold_zone_event_assets "fielddata/eventdata/zone_event"
    "${hg_zone_build}" ${hg_zone_binaries})

message(STATUS
    "HeartGold: Map interactions - ${hg_zone_count} map-event layouts configured (NPC/object placement, door and stair warps, signs and coordinate triggers)")

# --- scripts ---
# Original field and battle script bytecode, using one assembler pipeline.
foreach(hg_script_archive fielddata/script/scr_seq battledata/script/move_script battledata/script/subscript)
get_filename_component(hg_script_name "${hg_script_archive}" NAME)
if(hg_script_name STREQUAL "scr_seq")
    set(hg_script_label "World & story")
    set(hg_script_description "NPC interactions, cutscenes, map events and story progression")
elseif(hg_script_name STREQUAL "move_script")
    set(hg_script_label "Pokemon battle moves")
    set(hg_script_description "attack execution, damage and move-specific effects")
elseif(hg_script_name STREQUAL "subscript")
    set(hg_script_label "Shared battle mechanics")
    set(hg_script_description "status conditions, abilities, held items, healing and battle messages")
endif()

set(hg_script_source
    "${game_source}/files/${hg_script_archive}")
set(hg_script_stage
    "${hg_asset_build}/generated/${hg_script_name}_archive")
set(hg_script_work
    "${hg_asset_build}/generated/${hg_script_name}_work")

file(GLOB hg_script_sources CONFIGURE_DEPENDS
    "${hg_script_source}/*.s")
list(SORT hg_script_sources)

list(LENGTH hg_script_sources hg_script_count)
set(expected_script_id 0)

foreach(source IN LISTS hg_script_sources)
    get_filename_component(stem "${source}" NAME_WE)

    if(NOT stem MATCHES "^${hg_script_name}_([0-9][0-9][0-9][0-9])(_[A-Za-z0-9_]+)?$")
        message(FATAL_ERROR "Unexpected script source: ${stem}")
    endif()

    string(REGEX REPLACE "^0+" "" id "${CMAKE_MATCH_1}")
    if(id STREQUAL "")
        set(id 0)
    endif()

    if(NOT id EQUAL expected_script_id)
        message(FATAL_ERROR
            "Script ID mismatch: expected ${expected_script_id}, "
            "found ${stem}. Verify the original NARC member order.")
    endif()

    math(EXPR expected_script_id "${expected_script_id} + 1")
endforeach()

set(hg_script_bins)

set(hg_asset_batch_dependencies)
hg_native_asset_data("${hg_script_label}" script "${hg_script_work}" "${hg_script_stage}" "${hg_script_sources}"
    --game "${game_source}" --libntr "${ntr_source}"
    --generated-files "${hg_asset_build}/generated/files"
    --clang "${CMAKE_C_COMPILER}" --objcopy "${HG_ASSET_OBJCOPY}" --readelf "${HG_ASSET_READELF}")
foreach(source IN LISTS hg_script_sources)
    get_filename_component(stem "${source}" NAME_WE)
    list(APPEND hg_script_bins "${hg_script_stage}/${stem}.bin")
endforeach()

hg_ordered_archive(heartgold_${hg_script_name}_assets "${hg_script_archive}"
    "${hg_script_stage}" ${hg_script_bins})

add_dependencies(heartgold_${hg_script_name}_assets heartgold_msg_assets)

message(STATUS
    "HeartGold: ${hg_script_label} - ${hg_script_count} scripts configured (${hg_script_description})")

endforeach()
add_custom_target(heartgold_script_assets DEPENDS heartgold_scr_seq_assets heartgold_move_script_assets heartgold_subscript_assets)


# records.cmake
# --- encounters ---
# Original JSONPROC data, native layout-checked emission, original Nitroarc.

set(hg_encounter_source "${game_source}/files/fielddata/encountdata")
set(hg_encounter_json "${hg_encounter_source}/gs_enc_data.json")
set(hg_encounter_template "${hg_encounter_source}/gs_enc_data.json.txt")
set(hg_encounter_build "${hg_asset_build}/generated/encountdata")
set(hg_encounter_archive_dir "${hg_asset_build}/generated/files/fielddata/encountdata")
set(hg_encounter_c "${hg_encounter_build}/gs_enc_data.c")
set(hg_encounter_emitter "${hg_asset_source}/compiler/assets/tool.c")
set(hg_encounter_validator "${hg_cmake_dir}/assets/asset_manifest.py")

add_custom_command(
    OUTPUT "${hg_encounter_c}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_encounter_build}"
    COMMAND $<TARGET_FILE:hg_jsonproc>
        "${hg_encounter_json}" "${hg_encounter_template}" "${hg_encounter_c}"
    DEPENDS hg_jsonproc "${hg_encounter_json}" "${hg_encounter_template}"
    VERBATIM)

add_custom_target(hg_encounter_data DEPENDS "${hg_encounter_c}")

set(hg_encounter_archives)
foreach(version IN ITEMS g s)
    if(version STREQUAL "g")
        set(variant ENC_HEARTGOLD)
    else()
        set(variant ENC_SOULSILVER)
    endif()

    set(emitter hg_encounters_${version})
    set(stage "${hg_encounter_build}/${version}")
    add_executable(${emitter} "${hg_encounter_emitter}")
    add_dependencies(${emitter} hg_encounter_data)
    target_link_libraries(${emitter} PRIVATE nitro_config)
    target_compile_definitions(${emitter} PRIVATE SDK_DATA_ONLY HG_ASSET_ENCOUNTERS ${variant})
    target_include_directories(${emitter} PRIVATE "${game_source}/include" "${hg_encounter_build}")
    set(narc "${hg_encounter_archive_dir}/${version}_enc_data.narc")
    set(naix "${hg_encounter_archive_dir}/${version}_enc_data.naix")

    add_custom_command(
        OUTPUT "${narc}" "${naix}"

        COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_encounter_archive_dir}"
        COMMAND "${CMAKE_COMMAND}" -E rm -rf "${stage}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${stage}"
        COMMAND $<TARGET_FILE:${emitter}> "${stage}" "${version}_enc_data"
        COMMAND $<TARGET_FILE:hg_nitroarc> -cf "${narc}" --index-namespace "${stage}"
        COMMAND "${Python3_EXECUTABLE}" "${hg_encounter_validator}" --task validate_heartgold_encounters
            --json "${hg_encounter_json}"
            --species "${game_source}/include/constants/species.h"
            --encounter-header "${game_source}/include/encounter_tables_narc.h"
            --map-headers "${game_source}/src/data/map_headers.h"
            --variant "${variant}"
            --narc "${narc}" --naix "${naix}"
        DEPENDS
            ${emitter} hg_nitroarc "${hg_encounter_c}"
            "${hg_encounter_emitter}" "${hg_encounter_validator}"
            "${game_source}/include/wild_encounter.h"
            "${game_source}/include/constants/species.h"
            "${game_source}/include/constants/maps.h"
            "${game_source}/include/encounter_tables_narc.h"
            "${game_source}/src/data/map_headers.h"
        VERBATIM)
    list(APPEND hg_encounter_archives "${narc}" "${naix}")
endforeach()

add_custom_target(heartgold_encounter_assets ALL DEPENDS ${hg_encounter_archives})

# CTest invokes the validator again even when the archive hasn't rebuilt.
# (Building the archive target is a prerequisite to running this test.)
foreach(version IN ITEMS g s)
    if(version STREQUAL "g")
        set(variant ENC_HEARTGOLD)
    else()
        set(variant ENC_SOULSILVER)
    endif()
    add_test(NAME "encounters_${version}" COMMAND "${Python3_EXECUTABLE}"
        "${hg_encounter_validator}" --task validate_heartgold_encounters
        --json "${hg_encounter_json}"
        --species "${game_source}/include/constants/species.h"
        --encounter-header "${game_source}/include/encounter_tables_narc.h"
        --map-headers "${game_source}/src/data/map_headers.h"
        --variant "${variant}"
        --narc "${hg_encounter_archive_dir}/${version}_enc_data.narc"
        --naix "${hg_encounter_archive_dir}/${version}_enc_data.naix")
endforeach()

# --- item data ---
# Original HeartGold item-data CSV -> NARC/NAIX pipeline.

file(GLOB hg_csv2bin_sources CONFIGURE_DEPENDS
    "${hg_tools}/csv2bin/*.cpp"
    "${hg_tools}/csv2bin/*.c")

if(NOT hg_csv2bin_sources)
    message(FATAL_ERROR "Original csv2bin sources not found")
endif()

add_executable(hg_csv2bin ${hg_csv2bin_sources})
target_compile_features(hg_csv2bin PRIVATE cxx_std_17)

set(hg_item_source "${game_source}/files/itemtool/itemdata")
set(hg_item_output "${hg_asset_build}/generated/files/itemtool/itemdata")

set(hg_item_csv "${hg_item_source}/item_data.csv")
set(hg_item_manifest "${hg_item_source}/item_data.txt")
set(hg_item_narc "${hg_item_output}/item_data.narc")
set(hg_item_naix "${hg_item_output}/item_data.naix")

# The original manifest names the constants that csv2bin actually reads.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_item_manifest}")
file(STRINGS "${hg_item_manifest}" hg_item_columns REGEX "^[^:]+:[^:]+:[^:]+\\.h:")
set(hg_item_constants)
foreach(column IN LISTS hg_item_columns)
    string(REPLACE ":" ";" fields "${column}")
    list(GET fields 2 header)
    list(APPEND hg_item_constants "${game_source}/include/${header}")
endforeach()
list(REMOVE_DUPLICATES hg_item_constants)

add_custom_command(
    OUTPUT "${hg_item_narc}" "${hg_item_naix}"

    COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_item_output}"

    COMMAND $<TARGET_FILE:hg_csv2bin>
        compile
        "${hg_item_csv}"
        "${hg_item_narc}"
        "${hg_item_manifest}"
        -i "${game_source}/include"
        --pad 0xFF
        --naix

    DEPENDS
        hg_csv2bin
        "${hg_item_csv}"
        "${hg_item_manifest}"
        ${hg_item_constants}

    VERBATIM
)

add_custom_target(heartgold_item_data_assets
    DEPENDS "${hg_item_narc}" "${hg_item_naix}")

# --- mushi ---
# Original HeartGold Bug-Catching Contest data.
# Source CSV + manifest -> original csv2bin -> NitroFS binary.

set(hg_mushi_outputs)

foreach(stem IN ITEMS mushi_trainer mushi_encount)
    set(source "${game_source}/files/data/mushi/${stem}.csv")
    set(schema "${game_source}/files/data/mushi/${stem}.txt")
    set(output "${hg_asset_build}/generated/files/data/mushi/${stem}.bin")

    add_custom_command(
        OUTPUT "${output}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory
            "${hg_asset_build}/generated/files/data/mushi"
        COMMAND $<TARGET_FILE:hg_csv2bin>
            compile "${source}" "${output}" "${schema}"
            -i "${game_source}/include"
        DEPENDS hg_csv2bin "${source}" "${schema}"
        VERBATIM)

    list(APPEND hg_mushi_outputs "${output}")
endforeach()

add_custom_target(heartgold_mushi_assets
    DEPENDS ${hg_mushi_outputs})

list(APPEND heartgold_asset_targets heartgold_mushi_assets)

# --- json binaries ---
# Original HeartGold JSON -> ARM assembly -> NitroFS binaries.

set(hg_json_binary_outputs)

function(hg_add_json_binary relative expected_sha1)
    set(source "${game_source}/${relative}.json")
    set(template "${game_source}/${relative}.json.txt")
    set(output "${hg_asset_build}/generated/${relative}")

    if(relative MATCHES "pmtel_book$")
        set(output "${output}.dat")
    else()
        set(output "${output}.bin")
    endif()

    get_filename_component(output_dir "${output}" DIRECTORY)

    add_custom_command(
        OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}"
            "${hg_cmake_dir}/assets/asset_manifest.py" --task build_heartgold_json_binary
            --jsonproc "$<TARGET_FILE:hg_jsonproc>"
            --clang "${CMAKE_C_COMPILER}"
            --objcopy "${HG_ASSET_OBJCOPY}"
            --readelf "${HG_ASSET_READELF}"
            --source "${source}"
            --template "${template}"
            --output "${output}"
            --work-dir "${hg_asset_build}/generated/json-binary-work"
            --game "${game_source}"
            --sha1 "${expected_sha1}"
        DEPENDS hg_jsonproc "${source}" "${template}"
            "${hg_cmake_dir}/assets/asset_manifest.py"
        VERBATIM)

    set(hg_json_binary_outputs
        ${hg_json_binary_outputs} "${output}"
        PARENT_SCOPE)
endfunction()

hg_add_json_binary(
    "files/tel/pmtel_book"
    "d3c4e790e1b02b3a905478a83aa3d2cd5fb13a57")

hg_add_json_binary(
    "files/fielddata/wazaoshie/waza_oshie"
    "2f72b525f5b1cbc7415fc6d055a469bd3a84dbc4")

add_custom_target(heartgold_json_binary_assets
    DEPENDS ${hg_json_binary_outputs})

list(APPEND heartgold_asset_targets heartgold_json_binary_assets)

# --- resdat ---
# Original sprite resource JSON/C data, compiled with its fixed DS record layout.
set(hg_resdat_source "${game_source}/files/data/resdat")
set(hg_resdat_template "${game_source}/files/data/resdat.json.txt")
set(hg_resdat_work "${hg_asset_build}/generated/resdat")
set(hg_resdat_members "${hg_asset_build}/generated/files/data/resdat")
set(hg_resdat_types "${hg_resdat_work}/resdat_types.h")
native_generate(resdat-types "${game_source}/include/sprite_resource.h" "${hg_resdat_types}"
    "${game_source}/include/sprite_resource_header.h")

file(GLOB hg_resdat_jsons CONFIGURE_DEPENDS "${hg_resdat_source}/*.json")
list(SORT hg_resdat_jsons)
list(LENGTH hg_resdat_jsons hg_resdat_count)
if(NOT hg_resdat_count EQUAL 90)
    message(FATAL_ERROR "Expected 90 original Resdat files, found ${hg_resdat_count}")
endif()
set(hg_resdat_bins)
set(hg_resdat_expected 0)
foreach(json IN LISTS hg_resdat_jsons)
    get_filename_component(stem "${json}" NAME_WE)
    if(NOT stem MATCHES "^resdat_[0-9]+$")
        message(FATAL_ERROR "Unexpected Resdat filename: ${stem}")
    endif()
    string(REGEX REPLACE "^resdat_0*" "" id "${stem}")
    if(id STREQUAL "")
        set(id 0)
    endif()
    if(NOT id EQUAL hg_resdat_expected)
        message(FATAL_ERROR "Non-contiguous Resdat member: ${stem}")
    endif()
    math(EXPR hg_resdat_expected "${hg_resdat_expected} + 1")
    set(c "${hg_resdat_work}/${stem}.c")
    set(obj "${hg_resdat_work}/${stem}.o")
    set(bin "${hg_resdat_members}/${stem}.bin")
    set(dep "${hg_resdat_work}/${stem}.d")
    hg_native_asset_record("${json}" "${bin}")
    list(APPEND hg_resdat_bins "${bin}")
endforeach()
hg_narc(heartgold_resdat_assets "data/resdat" "${hg_resdat_members}" ${hg_resdat_bins})

# --- zukan data ---
# Original Pokédex assembly data and original O2NARC for normal/Giratina forms.
set(hg_zukan_source "${game_source}/files/application/zukanlist/zkn_data/zukan_data")
set(hg_zukan_output "${hg_asset_build}/generated/files/application/zukanlist/zkn_data")
set(hg_zukan_work "${hg_asset_build}/generated/zukan_data")
set(hg_zukan_template "${hg_zukan_work}/zukan_data.json.txt")
native_generate(zukan-template "${hg_zukan_source}.json.txt" "${hg_zukan_template}")
set(hg_zukan_asm "${hg_zukan_work}/zukan_data.s")
add_custom_command(OUTPUT "${hg_zukan_asm}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_zukan_work}" "${hg_zukan_output}"
    COMMAND $<TARGET_FILE:hg_jsonproc> "${hg_zukan_source}.json" "${hg_zukan_template}" "${hg_zukan_asm}"
    DEPENDS hg_jsonproc "${hg_zukan_source}.json" "${hg_zukan_template}"
    VERBATIM)
set(hg_zukan_archives)
foreach(form normal gira)
    set(flags -DPM_ASM)
    set(name zukan_data)
    if(form STREQUAL "gira")
        list(APPEND flags -DGIRA)
        set(name zukan_data_gira)
    endif()
    set(obj "${hg_zukan_work}/${name}.o")
    set(dep "${hg_zukan_work}/${name}.d")
    set(narc "${hg_zukan_output}/${name}.narc")
    set(naix "${hg_zukan_output}/${name}.naix")
    add_custom_command(OUTPUT "${narc}" "${naix}"
        BYPRODUCTS "${obj}"
        COMMAND "${CMAKE_C_COMPILER}" --target=armv5te-none-eabi -x assembler-with-cpp
            ${flags} -I "${game_source}/include" -I "${hg_asset_aux}/include"
            -MMD -MF "${dep}" -MQ "${narc}" -c "${hg_zukan_asm}" -o "${obj}"
        COMMAND $<TARGET_FILE:hg_o2narc> "${obj}" "${narc}" -N -p 0xFF
        DEPENDS "${hg_zukan_asm}" hg_o2narc
        DEPFILE "${dep}"
        VERBATIM)
    list(APPEND hg_zukan_archives "${narc}" "${naix}")
endforeach()
add_custom_target(heartgold_zukan_data_assets DEPENDS ${hg_zukan_archives})

# Original encounter JSON/template and O2NARC, including the original version-
# neutral NAIX spelling rule from zukan_enc.mk (HeartGold is the selected game).
set(hg_enc_source "${game_source}/files/application/zukanlist/zkn_data/zukan_enc")
set(hg_enc_work "${hg_asset_build}/generated/zukan_enc")
set(hg_enc_template "${hg_enc_work}/zukan_enc.json.txt")
native_generate(zukan-enc-template "${hg_enc_source}.json.txt" "${hg_enc_template}" "${hg_enc_source}.mk")
set(hg_enc_asm "${hg_enc_work}/zukan_enc.s")
set(hg_enc_obj "${hg_enc_work}/zukan_enc_gold.o")
set(hg_enc_narc "${hg_zukan_output}/zukan_enc_gold.narc")
set(hg_enc_index "${hg_zukan_output}/zukan_enc_gold.naix")
set(hg_enc_neutral "${hg_zukan_output}/zukan_enc.naix")
add_custom_command(OUTPUT "${hg_enc_narc}" "${hg_enc_index}" "${hg_enc_neutral}"
    BYPRODUCTS "${hg_enc_asm}" "${hg_enc_obj}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_enc_work}" "${hg_zukan_output}"
    COMMAND $<TARGET_FILE:hg_jsonproc> "${hg_enc_source}.json" "${hg_enc_template}" "${hg_enc_asm}"
    COMMAND "${CMAKE_C_COMPILER}" --target=armv5te-none-eabi -x assembler-with-cpp
        -DPM_ASM -c "${hg_enc_asm}" -o "${hg_enc_obj}"
    COMMAND $<TARGET_FILE:hg_o2narc> "${hg_enc_obj}" "${hg_enc_narc}" -n -p 0x00
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/assets/asset_manifest.py" --task neutral_naix --input "${hg_enc_index}" --output "${hg_enc_neutral}"
    DEPENDS hg_jsonproc hg_o2narc "${hg_enc_source}.json" "${hg_enc_template}"
        "${hg_cmake_dir}/assets/asset_manifest.py" "${hg_enc_source}.mk"
    VERBATIM)
add_custom_target(heartgold_zukan_enc_assets DEPENDS "${hg_enc_narc}" "${hg_enc_index}" "${hg_enc_neutral}")

# --- manifest graphics ---
# Build original graphics archives from their original Makefile manifests.
# All conversions and staging happen in build/, never in the source tree.

function(hg_read_make_members result manifest variable)
    # Read the original Makefile manifest without modifying it.
    file(READ "${manifest}" contents)

    # Normalize CRLF and Makefile backslash-newline continuations.
    string(REPLACE "\r\n" "\n" contents "${contents}")
    string(REPLACE "\\\n" " " contents "${contents}")

    # Match one complete assignment, stopping at the next newline.
    string(REGEX MATCH
        "(^|\n)${variable}[ \t]*:=[ \t]*([^\n]*)"
        assignment "${contents}")

    if(NOT assignment)
        message(FATAL_ERROR
            "Missing original manifest variable ${variable}: ${manifest}")
    endif()

    set(values "${CMAKE_MATCH_2}")
    separate_arguments(paths UNIX_COMMAND "${values}")

    if(NOT paths)
        message(FATAL_ERROR
            "Empty original manifest variable ${variable}: ${manifest}")
    endif()

    set(members)
    foreach(member IN LISTS paths)
        get_filename_component(filename "${member}" NAME)
        if(filename STREQUAL "")
            message(FATAL_ERROR
                "Invalid original manifest entry: ${member}")
        endif()
        list(APPEND members "${filename}")
    endforeach()

    set(${result} "${members}" PARENT_SCOPE)
endfunction()

function(hg_manifest_graphics_archive
         target relative manifest member_variable expected_count
         eight_bit_variable four_bit_variable)

    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${manifest}")

    hg_read_make_members(members "${manifest}" "${member_variable}")

    list(LENGTH members count)
    if(NOT count EQUAL expected_count)
        message(FATAL_ERROR
            "${relative}: expected ${expected_count} resources, found ${count}")
    endif()

    set(sorted_members "${members}")
    list(SORT sorted_members)
    if(NOT "${members}" STREQUAL "${sorted_members}")
        message(FATAL_ERROR
            "${relative}: original resource order is not lexical")
    endif()

    set(eight_bit)
    set(four_bit)
    if(NOT "${eight_bit_variable}" STREQUAL "")
        hg_read_make_members(eight_bit "${manifest}" "${eight_bit_variable}")
    endif()
    if(NOT "${four_bit_variable}" STREQUAL "")
        hg_read_make_members(four_bit "${manifest}" "${four_bit_variable}")
    endif()

    set(source "${game_source}/files/${relative}")
    set(stage "${hg_asset_build}/generated/files/${relative}")
    set(outputs)

    foreach(name IN LISTS members)
        set(input "${source}/${name}")
        set(output "${stage}/${name}")

        if(EXISTS "${input}")
            # Preserve original binary resources without re-encoding.
            hg_asset_host_job(graphics copy "${input}" "${output}")

        elseif(name MATCHES "\\.lz$")
            # Original graphics_files_rules.mk: %.lz: %
            string(REGEX REPLACE "\\.lz$" "" raw_name "${name}")
            set(raw "${source}/${raw_name}")
            if(NOT EXISTS "${raw}")
                message(FATAL_ERROR "Missing LZ source: ${raw}")
            endif()

            hg_asset_gfx("${raw}" "${output}")

        elseif(name MATCHES "\\.NCGR$")
            # PNG -> NCGR flags come from graphics_files_rules.mk,
            # with bit depth selected by the original archive manifest.
            string(REGEX REPLACE "\\.NCGR$" ".png" png_name "${name}")
            set(png "${source}/${png_name}")

            list(FIND eight_bit "${png_name}" index8)
            list(FIND four_bit "${png_name}" index4)

            if(NOT EXISTS "${png}")
                message(FATAL_ERROR "Missing original PNG: ${png}")
            endif()
            if((index8 EQUAL -1 AND index4 EQUAL -1)
               OR (NOT index8 EQUAL -1 AND NOT index4 EQUAL -1))
                message(FATAL_ERROR
                    "${name}: ambiguous original graphics conversion")
            endif()

            set(flags -version101 -sopc)
            if(NOT index8 EQUAL -1)
                list(APPEND flags -bitdepth 8)
            endif()

            hg_asset_gfx("${png}" "${output}" ${flags})

        else()
            message(FATAL_ERROR
                "${relative}: unsupported original member ${name}")
        endif()

        list(APPEND outputs "${output}")
    endforeach()

    # Existing implementation handles original .narcignore/.narcorder
    # metadata and emits both NARC and NAIX.
    hg_narc(${target} "${relative}" "${stage}" ${outputs})
endfunction()

# Original files/demo/opening/gs_opening.mk.
hg_manifest_graphics_archive(
    heartgold_gs_opening_assets
    "demo/opening/gs_opening"
    "${game_source}/files/demo/opening/gs_opening.mk"
    GSOPENING_FILES 106 "" "")

# Original files/demo/title/titledemo.mk.
hg_manifest_graphics_archive(
    heartgold_titledemo_assets
    "demo/title/titledemo"
    "${game_source}/files/demo/title/titledemo.mk"
    TITLEDEMO_DEPS 44
    TITLEDEMO_8BPP_PNGS TITLEDEMO_4BPP_PNGS)

# Extend the same staging/packing pipeline to the remaining overlay manifests.
# Python only reads the inspected Make expressions; original tools emit resources
# and their index headers. There is no independent index-header writer.
set(hg_manifest_reader "${hg_cmake_dir}/assets/asset_manifest.py")
set(hg_manifest_cmake "${hg_asset_build}/generated/overlay-asset-plan.cmake")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${hg_manifest_reader}"
    --root "${game_source}" --cmake "${hg_manifest_cmake}"
    OUTPUT_VARIABLE hg_manifest_plan COMMAND_ERROR_IS_FATAL ANY)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_manifest_reader}" "${game_source}/graphics_files_rules.mk")
file(CONFIGURE OUTPUT "${hg_asset_build}/generated/overlay-asset-plan.json"
    CONTENT "${hg_manifest_plan}" @ONLY)
include("${hg_manifest_cmake}")
math(EXPR hg_archive_last "${hg_archive_count} - 1")
set(heartgold_overlay_index_targets)
foreach(a RANGE ${hg_archive_last})
    set(plan "${hg_manifest_header_${a}}")
    string(JSON relative GET "${plan}" relative)
    string(JSON manifest GET "${plan}" manifest)
    set(manifest "${game_source}/${manifest}")
    set(stage "${hg_asset_build}/generated/files/${relative}")
    set(work "${hg_asset_build}/generated/asset-work/${relative}")
    # Original Nitroarc excludes .*keep. Keep directory creation out of the
    # per-member conversion path while retaining missing-directory recovery.
    set(stage_ready "${stage}/.buildkeep")
    set(work_ready "${work}/.buildkeep")
    add_custom_command(OUTPUT "${stage_ready}" "${work_ready}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${stage}" "${work}"
        COMMAND "${CMAKE_COMMAND}" -E touch "${stage_ready}" "${work_ready}"
        VERBATIM)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest}")
    # Track wildcard inventory changes without running Make or writing upstream.
    file(GLOB original_inventory CONFIGURE_DEPENDS "${game_source}/files/${relative}/*")
    set(recipe_deps "${manifest}" "${game_source}/graphics_files_rules.mk" "${hg_manifest_reader}")
    set(count "${hg_manifest_step_count_${a}}")
    math(EXPR last "${count} - 1")
    foreach(i RANGE ${last})
        set(step "${hg_manifest_step_${a}_${i}}")
        string(JSON name GET "${step}" name)
        string(JSON kind GET "${step}" kind)
        string(JSON input GET "${step}" input)
        string(JSON generated ERROR_VARIABLE no_generated GET "${step}" generated)
        if(NOT no_generated)
            set(input "${stage}/${input}")
        endif()
        set(output "${stage}/${name}")
        set(flags)
        string(JSON nflags LENGTH "${step}" flags)
        if(nflags GREATER 0)
            math(EXPR flag_last "${nflags} - 1")
            foreach(f RANGE ${flag_last})
                string(JSON flag GET "${step}" flags ${f})
                list(APPEND flags "${flag}")
            endforeach()
        endif()
        if(kind STREQUAL "copy")
            hg_asset_host_job(graphics copy "${input}" "${output}")
        elseif(kind STREQUAL "gfx")
            hg_asset_gfx("${input}" "${output}" ${flags})
        elseif(kind STREQUAL "json-asm")
            hg_native_asset_record("${input}" "${output}")
        else()
            message(FATAL_ERROR "Unsupported original resource kind: ${kind}")
        endif()
    endforeach()
    set(members)
    foreach(name IN LISTS hg_manifest_members_${a})
        list(APPEND members "${stage}/${name}")
    endforeach()
    string(MAKE_C_IDENTIFIER "heartgold_${relative}_assets" target)
    string(JSON archive_relative ERROR_VARIABLE unversioned GET "${plan}" archive_relative)
    if(unversioned)
        set(archive_relative "${relative}")
    endif()
    hg_narc(${target} "${archive_relative}" "${stage}" ${members} ${recipe_deps})
    list(APPEND heartgold_overlay_index_targets ${target})
    if(NOT archive_relative STREQUAL relative)
        set(versioned "${hg_asset_build}/generated/files/${archive_relative}.naix")
        set(neutral "${hg_asset_build}/generated/files/${relative}.naix")
        add_custom_command(OUTPUT "${neutral}"
            COMMAND "${Python3_EXECUTABLE}" -B "${hg_cmake_dir}/assets/asset_manifest.py" --task neutral_naix --input "${versioned}" --output "${neutral}"
            DEPENDS "${versioned}" "${hg_cmake_dir}/assets/asset_manifest.py"
            VERBATIM)
        add_custom_target(${target}_neutral DEPENDS "${neutral}")
        # File dependencies alone duplicate producer rules across Make targets.
        add_dependencies(${target}_neutral ${target})
        list(APPEND heartgold_overlay_index_targets ${target}_neutral)
    endif()
endforeach()


# The original sound manifest identifies an existing SDAT; it is not generated
# from playback code or dependent on the historical DS linker.
set(sound_manifest "${game_source}/files/data/sound/sound_data.mk")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${sound_manifest}")
file(STRINGS "${sound_manifest}" sound_declaration REGEX "^SDAT := files/[^ ]+\\.sdat$")
if(NOT sound_declaration)
    message(FATAL_ERROR "Original sound archive manifest changed")
endif()
string(REGEX REPLACE "^SDAT := files/" "" sound_relative "${sound_declaration}")
set(sound_output "${hg_asset_build}/generated/files/${sound_relative}")
get_filename_component(sound_parent "${sound_output}" DIRECTORY)
hg_asset_host_job(graphics copy "${game_source}/files/${sound_relative};${sound_manifest}" "${sound_output}")
add_custom_target(heartgold_sound_archive_assets DEPENDS "${sound_output}")
list(APPEND heartgold_asset_targets
    heartgold_sound_archive_assets
    heartgold_mapmatrix_assets heartgold_msg_assets heartgold_otherpoke_assets
    heartgold_sbox_assets heartgold_camera_assets heartgold_preview_assets
    heartgold_record_assets heartgold_plist_assets heartgold_item_icon_assets
    heartgold_namein_assets heartgold_ppark_assets heartgold_zone_event_assets
    heartgold_script_assets heartgold_encounter_assets heartgold_item_data_assets
    heartgold_resdat_assets heartgold_zukan_data_assets
    heartgold_gs_opening_assets heartgold_titledemo_assets
    heartgold_zukan_enc_assets ${heartgold_overlay_index_targets})
add_custom_target(heartgold_overlay_index_assets
    DEPENDS heartgold_zukan_enc_assets ${heartgold_overlay_index_targets})
add_custom_target(assets DEPENDS ${heartgold_asset_targets})
set(heartgold_compile_asset_targets ${heartgold_asset_targets})
list(REMOVE_ITEM heartgold_compile_asset_targets heartgold_script_assets
    heartgold_zone_event_assets heartgold_sound_archive_assets)
list(APPEND heartgold_compile_asset_targets heartgold_scr_seq_assets_index
    heartgold_move_script_assets_index heartgold_subscript_assets_index
    heartgold_zone_event_assets_index)

# Recover the proven native CARD image from original resource names and the
# declared asset outputs. No checkpoint manifest or compiled input participates.
set(HEARTGOLD_ARM9_OVERLAY_SPEC "" CACHE FILEPATH
    "Validated original ARM9 overlay table specification")
set(hg_cartridge_overlay_args)
if(HEARTGOLD_ARM9_OVERLAY_SPEC)
    if(NOT EXISTS "${HEARTGOLD_ARM9_OVERLAY_SPEC}")
        message(FATAL_ERROR
            "ARM9 overlay specification does not exist: ${HEARTGOLD_ARM9_OVERLAY_SPEC}")
    endif()
    list(APPEND hg_cartridge_overlay_args
        --arm9-overlay-spec "${HEARTGOLD_ARM9_OVERLAY_SPEC}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${HEARTGOLD_ARM9_OVERLAY_SPEC}")
endif()
set(hg_cartridge_script "${hg_cmake_dir}/source_cartridge.py")
include("${hg_cmake_dir}/heartgold_cartridge_assets.cmake")
set(hg_cartridge "${hg_asset_aux}/cartridge/heartgold-source-cartridge.nds")
set(hg_cartridge_manifest "${hg_asset_aux}/cartridge/cartridge-manifest.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_cartridge_script}" "${game_source}/filesystem.mk")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${hg_cartridge_script}"
    ${hg_cartridge_overlay_args}
    --game "${game_source}" --generated "${hg_asset_build}/generated/files"
    --output "${hg_cartridge}" --manifest "${hg_cartridge_manifest}" --plan
    OUTPUT_VARIABLE hg_cartridge_plan COMMAND_ERROR_IS_FATAL ANY)
string(JSON hg_cartridge_count LENGTH "${hg_cartridge_plan}")
math(EXPR hg_cartridge_last "${hg_cartridge_count} - 1")
set(hg_cartridge_inputs)
foreach(i RANGE ${hg_cartridge_last})
    string(JSON input GET "${hg_cartridge_plan}" ${i} source)
    list(APPEND hg_cartridge_inputs "${input}")
endforeach()
add_custom_command(OUTPUT "${hg_cartridge}" "${hg_cartridge_manifest}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_cartridge_script}"
        --game "${game_source}" --generated "${hg_asset_build}/generated/files"
        --output "${hg_cartridge}" --manifest "${hg_cartridge_manifest}"
    DEPENDS "${hg_cartridge_script}" "${game_source}/filesystem.mk" ${hg_cartridge_inputs}
    VERBATIM)
add_custom_target(heartgold_cartridge DEPENDS "${hg_cartridge}" "${hg_cartridge_manifest}")
# Resource targets own their producer rules. Keep the file dependencies above
# for invalidation, but do not copy every conversion into the cartridge target.
add_dependencies(heartgold_cartridge ${heartgold_asset_targets} heartgold_runtime_cartridge_assets)
