# Original host tools and asset recipes.
if(GEN4_STAGE STREQUAL "assets")
    # Standalone host tools for a cross build. The native SDK project already
    # supplies these settings when the game and tools share a toolchain.
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    set(hg_asset_source "${GEN4_GAME_SOURCE}")
    set(hg_asset_build "${GEN4_OUTPUT_ROOT}")
    set(hg_asset_aux "${GEN4_OUTPUT_ROOT}/generated")
    set(hg_compiler_dir "${hg_asset_source}/compiler")
    file(REAL_PATH "${gen4_upstream}/pokeheartgold" game_source)
    add_library(nitro_config INTERFACE)
    target_include_directories(nitro_config INTERFACE "${ntr_source}/include")
    if(APPLE)
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_MACOS)
    elseif(WIN32)
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_WIN64)
    else()
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_LINUX)
    endif()

    include("${hg_compiler_dir}/native_generation.cmake")
else()
    set(hg_asset_aux "${hg_asset_build}")
endif()

# Prefer the compiler's own LLVM tools, including keg-only Homebrew installs.
get_filename_component(hg_llvm_bin "${CMAKE_C_COMPILER}" DIRECTORY)
if(APPLE AND (NOT EXISTS "${hg_llvm_bin}/llvm-readelf" OR NOT EXISTS "${hg_llvm_bin}/llvm-objcopy"))
    find_program(HOMEBREW_EXECUTABLE NAMES brew)
    if(HOMEBREW_EXECUTABLE)
        execute_process(COMMAND "${HOMEBREW_EXECUTABLE}" --prefix llvm
            OUTPUT_VARIABLE hg_llvm_prefix OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    endif()
endif()
foreach(tool IN ITEMS objcopy readelf)
    string(TOUPPER "${tool}" key)
    find_program(HG_ASSET_${key} NAMES llvm-${tool} HINTS "${hg_llvm_bin}" "${hg_llvm_prefix}/bin" REQUIRED)
endforeach()
find_package(PNG REQUIRED)
find_package(ZLIB REQUIRED)
set(hg_tools "${game_source}/tools")
set(cartridge_files "${hg_asset_build}/generated/files")
set(hg_manifest_reader "${hg_asset_source}/assets/asset_manifest.py")
set(hg_assets_cli "${Python3_EXECUTABLE}" -B "${hg_manifest_reader}")
set(hg_assembler --game "${game_source}" --clang "${CMAKE_C_COMPILER}"
    --objcopy "${HG_ASSET_OBJCOPY}" --readelf "${HG_ASSET_READELF}")

file(GLOB nitroarc_sources CONFIGURE_DEPENDS "${hg_tools}/nitroarc/src/*.c")
add_executable(hg_nitroarc "${hg_tools}/nitroarc/lib/nitroarc.c" ${nitroarc_sources})
target_include_directories(hg_nitroarc PRIVATE "${hg_tools}/nitroarc/lib/include")
set_target_properties(hg_nitroarc PROPERTIES OUTPUT_NAME nitroarc)
add_executable(hg_nitroarc_index "${hg_asset_source}/assets/tool.c"
    "${hg_tools}/nitroarc/src/common.c" "${hg_tools}/nitroarc/lib/nitroarc.c")
target_compile_definitions(hg_nitroarc_index PRIVATE HG_ASSET_NITROARC_INDEX)
target_include_directories(hg_nitroarc_index PRIVATE "${hg_tools}"
    "${hg_tools}/nitroarc/lib/include")
set_target_properties(hg_nitroarc_index PROPERTIES OUTPUT_NAME nitroarc-index)
if(WIN32)
    target_link_libraries(hg_nitroarc PRIVATE shlwapi)
    target_link_libraries(hg_nitroarc_index PRIVATE shlwapi)
endif()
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
add_executable(hg_nitrogfx "${hg_asset_source}/assets/tool.c" $<TARGET_OBJECTS:hg_nitrogfx_core>)
target_link_libraries(hg_nitrogfx PRIVATE PNG::PNG ZLIB::ZLIB)
set_target_properties(hg_nitrogfx PROPERTIES OUTPUT_NAME nitrogfx)
add_executable(hg_asset_compiler "${hg_asset_source}/assets/compiler.cpp"
    $<TARGET_OBJECTS:hg_nitrogfx_core>
    $<TARGET_OBJECTS:hg_msgenc_core>)
target_compile_features(hg_asset_compiler PRIVATE cxx_std_17)
target_compile_options(hg_asset_compiler PRIVATE -O2)
target_compile_definitions(hg_asset_compiler PRIVATE NDEBUG)
target_include_directories(hg_asset_compiler PRIVATE "${hg_tools}/jsonproc" "${hg_tools}/msgenc")
target_link_libraries(hg_asset_compiler PRIVATE PNG::PNG ZLIB::ZLIB)
if(WIN32)
    target_compile_definitions(hg_asset_compiler PRIVATE _WIN32_WINNT=0x0A00)
    target_link_libraries(hg_asset_compiler PRIVATE bcrypt)
elseif(NOT APPLE)
    find_package(OpenSSL REQUIRED COMPONENTS Crypto)
    target_link_libraries(hg_asset_compiler PRIVATE OpenSSL::Crypto)
endif()
# Bound recipe groups to 32 members; an edit rebuilds at most one group.
function(hg_asset_batches target kind work output_dir sources)
    cmake_parse_arguments(PARSE_ARGV 5 batch "" "BINARY" "")
    list(LENGTH sources total)
    if(batch_BINARY AND NOT (kind STREQUAL "script" AND total EQUAL 1))
        message(FATAL_ERROR "An explicit binary name requires one script")
    endif()
    gen4_json_array(common ${batch_UNPARSED_ARGUMENTS})
    gen4_json_string(work_json "${work}")
    gen4_json_string(output_json "${output_dir}")
    set(batch 0)
    set(offset 0)
    while(offset LESS total)
        list(SUBLIST sources ${offset} 32 inputs)
        list(LENGTH inputs count)
        gen4_json_array(source_json ${inputs})
        set(outputs)
        set(byproducts)
        foreach(source IN LISTS inputs)
            get_filename_component(stem "${source}" NAME_WE)
            list(APPEND outputs "${output_dir}/${stem}.bin")
            list(APPEND byproducts "${work}/${stem}.o" "${work}/${stem}.d")
            if(kind STREQUAL "zone")
                list(APPEND byproducts "${work}/${stem}.s")
            endif()
        endforeach()
        if(batch_BINARY)
            set(outputs "${batch_BINARY}")
        endif()
        gen4_json_array(binaries ${outputs})
        set(manifest "${work}/batch-${batch}.json")
        set(batch_dep "${work}/batch-${batch}.d")
        file(GENERATE OUTPUT "${manifest}" CONTENT
            "{\"kind\":\"${kind}\",\"work\":${work_json},\"output\":${output_json},\"common\":${common},\"sources\":${source_json},\"binaries\":${binaries}}\n")
        set(tool "${hg_asset_source}/assets/asset_manifest.py")
        add_custom_command(OUTPUT ${outputs} BYPRODUCTS ${byproducts} "${batch_dep}"
            COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --task build_asset_batch
                --manifest "${manifest}" --depfile "${batch_dep}"
            DEPENDS ${inputs} "${manifest}" ${hg_asset_batch_dependencies} "${tool}"
            DEPFILE "${batch_dep}"
            COMMENT "Generating ${target}: batch ${batch} (${count} original recipes)" VERBATIM)
        math(EXPR batch "${batch}+1")
        math(EXPR offset "${offset}+${count}")
    endwhile()
endfunction()

# Source-owned asset plans. Every output has one producer; no per-member shells.
function(hg_asset_host_job group kind inputs outputs)
    gen4_json_array(input_json ${inputs})
    gen4_json_array(output_json ${outputs})
    gen4_json_array(arguments ${ARGN})
    set(job "{\"kind\":\"${kind}\",\"inputs\":${input_json},\"outputs\":${output_json},\"args\":${arguments}}")
    gen4_add_job("${group}" "${inputs}" "${outputs}" "${job}")
endfunction()

function(hg_asset_gfx input output)
    set(inputs "${input}")
    if(EXISTS "${input}.key")
        list(APPEND inputs "${input}.key")
    endif()
    hg_asset_host_job(graphics gfx "${inputs}" "${output}" nitrogfx "${input}" "${output}" ${ARGN})
endfunction()

function(hg_native_assets_finalize)
    # Constants depend on generated message headers. Only the data batch needs them.
    set(plans "${hg_asset_aux}/asset-plans")
    set(constants "${plans}/constants.json")
    add_custom_command(OUTPUT "${constants}"
        COMMAND ${hg_assets_cli} --task catalogue
            --game "${game_source}" --ntr "${ntr_source}" --build "${hg_asset_build}"
            --clang "${CMAKE_C_COMPILER}" --output "${constants}" --depfile "${constants}.d"
            --sha256 d68815f500d3166b5071eafca35e45d9e48e1b77d5508f15bdb5e76d6851c248
        DEPENDS "${hg_manifest_reader}" ${gen4_source_tools}
            "${CMAKE_C_COMPILER}" heartgold_msg_assets
        DEPFILE "${constants}.d" VERBATIM)
    foreach(group messages graphics data)
        gen4_batch("${group}" jobs external_inputs outputs)
        # Intermediate members are scheduled by the batch compiler itself.
        list(REMOVE_ITEM external_inputs ${outputs})
        set(plan "${plans}/${group}.json")
        set(report "${plans}/${group}-profile.json")
        string(CONCAT fields
            "\"binary\":\"${hg_asset_build}\",\"game\":\"${game_source}\",\"ntr\":\"${ntr_source}\","
            "\"generated\":\"${cartridge_files}\",\"catalogue\":\"${constants}\","
            "\"receipt\":\"${plans}/${group}-receipt.json\",\"workers\":4,"
            "\"common\":[\"$<TARGET_FILE:PNG::PNG>\",\"$<TARGET_FILE:ZLIB::ZLIB>\"],\"jobs\":[${jobs}]")
        if(group STREQUAL "data")
            list(APPEND external_inputs "${constants}")
            file(GENERATE OUTPUT "${plan}" CONTENT "{\"mode\":\"data\",${fields}}\n")
        else()
            # Resolve member dependencies once, then expand the host library paths.
            set(source "${plans}/${group}.source.json")
            file(CONFIGURE OUTPUT "${source}" CONTENT "{\"mode\":\"host\",@fields@}\n" @ONLY)
            execute_process(COMMAND ${hg_assets_cli} --task plan --prepare --plan "${source}"
                COMMAND_ERROR_IS_FATAL ANY)
            file(GENERATE OUTPUT "${plan}" INPUT "${plans}/${group}.source.ordered.json")
        endif()
        add_custom_command(OUTPUT ${outputs}
            COMMAND $<TARGET_FILE:hg_asset_compiler> "${plan}" "${report}"
            DEPENDS hg_asset_compiler $<TARGET_FILE:hg_asset_compiler> "${plan}" ${external_inputs}
            WORKING_DIRECTORY "${hg_asset_build}"
            COMMENT "Generating declared ${group} assets"
            VERBATIM)
        add_custom_target(heartgold_asset_${group} DEPENDS ${outputs})
    endforeach()
    add_dependencies(heartgold_asset_messages hg_asset_trainer_gmm)
    add_dependencies(heartgold_msg_assets heartgold_asset_messages)
    add_dependencies(heartgold_asset_data heartgold_msg_assets)
    get_property(archives GLOBAL PROPERTY HG_ASSET_ARCHIVE_TARGETS)
    foreach(target IN LISTS archives)
        add_dependencies(${target} heartgold_asset_graphics heartgold_asset_data)
    endforeach()
    add_dependencies(heartgold_sound_archive_assets heartgold_asset_graphics)
endfunction()
cmake_language(DEFER CALL hg_native_assets_finalize)

function(hg_native_asset_record source output)
    file(RELATIVE_PATH relative "${game_source}" "${source}")
    gen4_json_string(source_json "${relative}")
    gen4_json_string(output_json "${output}")
    gen4_add_job(data "${source}" "${output}" "{\"source\":${source_json},\"output\":${output_json}}")
endfunction()


set(elf_reader "${hg_asset_aux}/native-tools/o2narc/RelocElfReader.cpp")
native_generate(o2narc-reader "${hg_tools}/o2narc/RelocElfReader.cpp" "${elf_reader}")
add_executable(hg_o2narc
    "${hg_tools}/o2narc/o2narc.cpp" "${hg_tools}/o2narc/Options.cpp" "${elf_reader}")
target_compile_features(hg_o2narc PRIVATE cxx_std_17)
target_include_directories(hg_o2narc PRIVATE "${hg_tools}/o2narc")
set_target_properties(hg_o2narc PROPERTIES OUTPUT_NAME o2narc)

# Explicit lists supply script, event and message order. Early indices depend
# only on names. Other archives preserve the source directory's Nitroarc metadata.
function(hg_narc target relative directory)
    cmake_parse_arguments(PARSE_ARGV 3 pack "EARLY_INDEX" "ORDER;METADATA" "")
    set(members ${pack_UNPARSED_ARGUMENTS})
    if(NOT members OR pack_KEYWORDS_MISSING_VALUES)
        message(FATAL_ERROR "Incomplete original archive recipe: ${relative}")
    endif()
    set(archive "${cartridge_files}/${relative}.narc")
    set(index "${cartridge_files}/${relative}.naix")
    get_filename_component(parent "${archive}" DIRECTORY)
    set(outputs "${archive}")
    set(flags)
    if(pack_EARLY_INDEX)
        set(pack_ORDER "${target}")
    else()
        list(APPEND outputs "${index}")
        list(APPEND flags --index-namespace)
    endif()
    if(pack_ORDER)
        set(order "${hg_asset_build}/generated/${pack_ORDER}-order.txt")
        list(TRANSFORM members REPLACE "^.*/" "" OUTPUT_VARIABLE names)
        list(JOIN names "\n" contents)
        # Both Nitroarc readers split binary order files on LF.
        file(GENERATE OUTPUT "${order}" CONTENT "${contents}\n" NEWLINE_STYLE UNIX)
        list(APPEND flags -T "${order}" -E "*")
        list(APPEND members "${order}")
    else()
        if(NOT pack_METADATA)
            set(pack_METADATA "${game_source}/files/${relative}")
        endif()
        foreach(name .narcorder .narcignore)
            if(EXISTS "${pack_METADATA}/${name}")
                if(NOT directory STREQUAL pack_METADATA)
                    configure_file("${pack_METADATA}/${name}" "${directory}/${name}" COPYONLY)
                endif()
                list(APPEND members "${directory}/${name}")
            endif()
        endforeach()
        set_property(GLOBAL APPEND PROPERTY HG_ASSET_ARCHIVE_TARGETS "${target}")
    endif()
    add_custom_command(OUTPUT ${outputs}
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND $<TARGET_FILE:hg_nitroarc> -cf "${archive}" ${flags} "${directory}"
        DEPENDS hg_nitroarc ${members} VERBATIM)
    add_custom_target(${target} DEPENDS ${outputs})
    if(pack_EARLY_INDEX)
        add_custom_command(OUTPUT "${index}"
            COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
            COMMAND $<TARGET_FILE:hg_nitroarc_index> "${archive}" "${order}"
            DEPENDS hg_nitroarc_index "${order}" VERBATIM)
        add_custom_target(${target}_index DEPENDS "${index}")
        add_dependencies(${target} ${target}_index heartgold_asset_data)
    endif()
endfunction()

set(matrix "${game_source}/files/fielddata/mapmatrix/map_matrix")
file(GLOB matrix_members CONFIGURE_DEPENDS "${matrix}/map_matrix_*.bin")
hg_narc(heartgold_mapmatrix_assets "fielddata/mapmatrix/map_matrix" "${matrix}" ${matrix_members})
# Original message encoding rules from pinned pokeheartgold/msg.mk.
set(hg_msg_source "${game_source}/files/msgdata/msg")
set(hg_msg_dir "${cartridge_files}/msgdata/msg")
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
    COMMAND ${hg_assets_cli} --task escape_gmm --input "${hg_trainer_gmm}"
    DEPENDS hg_jsonproc
        "${game_source}/files/poketool/trainer/trainers.json"
        "${game_source}/files/poketool/trainer/trname.json.txt"
        "${hg_manifest_reader}"
    VERBATIM)

add_custom_target(hg_asset_trainer_gmm DEPENDS "${hg_trainer_gmm}")

list(APPEND hg_gmms "${hg_trainer_gmm}")

# Insert the generated trainer bank at its original index.
list(SORT hg_gmms COMPARE FILE_BASENAME)
file(READ "${hg_msg_mk}" hg_msg_rules)

set(hg_bins)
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
endforeach()

hg_narc(heartgold_msg_assets msgdata/msg "${hg_msg_dir}" ORDER message ${hg_bins})

list(LENGTH hg_gmms hg_count)
message(STATUS "HeartGold: Dialogue & interface - ${hg_count} text banks configured (NPC conversations, battle messages, menus, Pokedex and item descriptions)")

# The original alternate-form manifest supplies paths and conversion flags.
set(hg_other_manifest "${game_source}/files/poketool/pokegra/otherpoke.txt")
set(hg_other_build "${cartridge_files}/poketool/pokegra/build-otherpoke")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${hg_other_manifest}")
file(STRINGS "${hg_other_manifest}" hg_other_lines REGEX "^[ \t]*[^# \t]")
set(hg_other_outputs)
foreach(instruction IN LISTS hg_other_lines)
    separate_arguments(parts UNIX_COMMAND "${instruction}")
    list(POP_FRONT parts source target)
    if(NOT parts OR NOT EXISTS "${game_source}/${source}" OR
       NOT target MATCHES "^files/poketool/pokegra/build-otherpoke/([^/]+)$")
        message(FATAL_ERROR "Invalid otherpoke instruction: ${instruction}")
    endif()
    set(output "${hg_other_build}/${CMAKE_MATCH_1}")
    hg_asset_gfx("${game_source}/${source}" "${output}" ${parts})
    list(APPEND hg_other_outputs "${output}")
endforeach()
list(LENGTH hg_other_outputs hg_other_count)
if(NOT hg_other_count EQUAL 261)
    message(FATAL_ERROR "Expected 261 original otherpoke conversions, found ${hg_other_count}")
endif()
hg_narc(heartgold_otherpoke_assets "poketool/pokegra/otherpoke" "${hg_other_build}" ${hg_other_outputs})

# These archives already contain original Nintendo binary graphics. Packing their
# read-only directories directly avoids a second copied resource tree.
function(hg_binary_graphics name relative)
    set(directory "${game_source}/files/${relative}")
    list(TRANSFORM ARGN PREPEND "${directory}/*.")
    file(GLOB members CONFIGURE_DEPENDS ${ARGN})
    hg_narc(heartgold_${name}_assets "${relative}" "${directory}" ${members})
endfunction()

hg_binary_graphics(record application/record/record bin NCLR)
hg_binary_graphics(plist graphic/plist_gra NANR NCER NCGR NCLR NSCR)
hg_binary_graphics(item_icon itemtool/itemdata/item_icon NANR NCLR NCGR NCER)

set(hg_namein_source "${game_source}/files/data/namein")
set(hg_namein_output "${cartridge_files}/data/namein")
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
set(hg_ppark_members "${cartridge_files}/arc/ppark")
set(hg_ppark_types "${hg_ppark_work}/ppark_data.h")
native_generate(ppark-types "${game_source}/include/catching_show.h" "${hg_ppark_types}")
set(hg_ppark_bin "${hg_ppark_members}/000.bin")
hg_native_asset_record("${hg_ppark_source}/ppark.json" "${hg_ppark_bin}")
hg_narc(heartgold_ppark_assets "arc/ppark" "${hg_ppark_members}" "${hg_ppark_bin}")


# Zone records, scripts and sprite resources use the same indexed data plan.
# Check the source IDs before declaring any original archive order.
function(hg_numbered_archive relative extension pattern stage label description)
    get_filename_component(name "${relative}" NAME)
    file(GLOB sources CONFIGURE_DEPENDS "${game_source}/files/${relative}/*.${extension}")
    list(SORT sources)
    set(index 0)
    set(members)
    foreach(source IN LISTS sources)
        get_filename_component(stem "${source}" NAME_WE)
        if(NOT stem MATCHES "${pattern}")
            message(FATAL_ERROR "Unexpected ${name} source: ${stem}")
        endif()
        string(REGEX REPLACE "^0+" "" member_id "${CMAKE_MATCH_1}")
        if(member_id STREQUAL "")
            set(member_id 0)
        endif()
        if(NOT member_id EQUAL index)
            message(FATAL_ERROR "Expected ${name} member ${index}, found ${stem}")
        endif()
        set(output "${hg_asset_build}/generated/${stage}/${stem}.bin")
        hg_native_asset_record("${source}" "${output}")
        list(APPEND members "${output}")
        math(EXPR index "${index}+1")
    endforeach()
    set(target heartgold_${name}_assets)
    if(ARGC GREATER 6)
        set(target "${ARGV6}")
    endif()
    set(directory "${hg_asset_build}/generated/${stage}")
    if(name STREQUAL "resdat")
        if(NOT index EQUAL 90)
            message(FATAL_ERROR "Expected 90 original Resdat files, found ${index}")
        endif()
        hg_narc(${target} "${relative}" "${directory}" ${members})
    else()
        hg_narc(${target} "${relative}" "${directory}" EARLY_INDEX ${members})
    endif()
    message(STATUS "HeartGold: ${label} - ${index} ${description}")
endfunction()

function(hg_script_archive relative label description)
    get_filename_component(name "${relative}" NAME)
    set(stage "${name}_archive")
    if(ARGC GREATER 3)
        set(stage "${ARGV3}")
    endif()
    hg_numbered_archive("${relative}" s "^${name}_([0-9][0-9][0-9][0-9])(_[A-Za-z0-9_]+)?$"
        "${stage}" "${label}" "scripts configured (${description})" ${ARGV4})
endfunction()

hg_numbered_archive(fielddata/eventdata/zone_event json "^([0-9][0-9][0-9])_" zone_event
    "Map interactions" "map-event layouts configured (NPC/object placement, door and stair warps, signs and coordinate triggers)")
hg_script_archive(fielddata/script/scr_seq "World & story"
    "NPC interactions, cutscenes, map events and story progression")
hg_script_archive(battledata/script/move_script "Pokemon battle moves"
    "attack execution, damage and move-specific effects")
hg_script_archive(battledata/script/subscript "Shared battle mechanics"
    "status conditions, abilities, held items, healing and battle messages")
add_custom_target(heartgold_script_assets DEPENDS heartgold_scr_seq_assets heartgold_move_script_assets heartgold_subscript_assets)

# --- encounters ---
# Original JSONPROC data, native layout-checked emission, original Nitroarc.

set(hg_encounter_source "${game_source}/files/fielddata/encountdata")
set(hg_encounter_json "${hg_encounter_source}/gs_enc_data.json")
set(hg_encounter_template "${hg_encounter_source}/gs_enc_data.json.txt")
set(hg_encounter_build "${hg_asset_build}/generated/encountdata")
set(hg_encounter_archive_dir "${cartridge_files}/fielddata/encountdata")
set(hg_encounter_c "${hg_encounter_build}/gs_enc_data.c")
set(hg_encounter_emitter "${hg_asset_source}/assets/tool.c")
set(hg_encounter_validator "${hg_asset_source}/assets/source_cartridge.py")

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

    set(validate_encounters "${Python3_EXECUTABLE}" "${hg_encounter_validator}" --task validate_heartgold_encounters
        --json "${hg_encounter_json}"
        --species "${game_source}/include/constants/species.h"
        --encounter-header "${game_source}/include/encounter_tables_narc.h"
        --map-headers "${game_source}/src/data/map_headers.h"
        --variant "${variant}"
        --narc "${narc}" --naix "${naix}")
    gen4_check(build "encounters_${version}" COMMAND ${validate_encounters})
    add_custom_command(
        OUTPUT "${narc}" "${naix}"

        COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_encounter_archive_dir}"
        COMMAND "${CMAKE_COMMAND}" -E rm -rf "${stage}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${stage}"
        COMMAND $<TARGET_FILE:${emitter}> "${stage}" "${version}_enc_data"
        COMMAND $<TARGET_FILE:hg_nitroarc> -cf "${narc}" --index-namespace "${stage}"
        COMMAND ${validate_encounters}
        DEPENDS
            ${emitter} hg_nitroarc "${hg_encounter_c}"
            "${hg_encounter_emitter}" "${hg_encounter_validator}" "${gen4_nitrofs}" ${gen4_source_tools}
            "${game_source}/include/wild_encounter.h"
            "${game_source}/include/constants/species.h"
            "${game_source}/include/constants/maps.h"
            "${game_source}/include/encounter_tables_narc.h"
            "${game_source}/src/data/map_headers.h"
        VERBATIM)
    list(APPEND hg_encounter_archives "${narc}" "${naix}")
endforeach()

add_custom_target(heartgold_encounter_assets ALL DEPENDS ${hg_encounter_archives})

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


# Every CSV schema names its own enum and constant headers.
function(hg_csv target relative suffix schema)
    set(source "${game_source}/files/${relative}.csv")
    set(schema "${game_source}/files/${relative}${schema}")
    set(output "${cartridge_files}/${relative}.${suffix}")
    get_filename_component(parent "${output}" DIRECTORY)
    set(outputs "${output}")
    set(flags ${ARGN})
    if(suffix STREQUAL "narc")
        list(APPEND outputs "${cartridge_files}/${relative}.naix")
        list(APPEND flags --naix)
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${schema}")
    file(STRINGS "${schema}" columns REGEX "^[^:]+:[^:]+:[^:]+\\.h(:|$)")
    set(headers)
    foreach(column IN LISTS columns)
        string(REPLACE ":" ";" fields "${column}")
        list(GET fields 2 header)
        list(APPEND headers "${game_source}/include/${header}")
    endforeach()
    list(REMOVE_DUPLICATES headers)
    add_custom_command(OUTPUT ${outputs}
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND $<TARGET_FILE:hg_csv2bin> compile "${source}" "${output}" "${schema}" -i "${game_source}/include" ${flags}
        DEPENDS hg_csv2bin "${source}" "${schema}" ${headers} VERBATIM)
    set(${target} ${${target}} ${outputs} PARENT_SCOPE)
endfunction()

hg_csv(item_data itemtool/itemdata/item_data narc .txt --pad 0xFF)
hg_csv(mushi data/mushi/mushi_trainer bin .txt)
hg_csv(mushi data/mushi/mushi_encount bin .txt)
add_custom_target(heartgold_item_data_assets DEPENDS ${item_data})
add_custom_target(heartgold_mushi_assets DEPENDS ${mushi})
list(APPEND heartgold_asset_targets heartgold_mushi_assets)

# JSON records compiled through the original assembly templates.
function(hg_json_binary relative extension sha1)
    set(source "${game_source}/files/${relative}.json")
    set(output "${cartridge_files}/${relative}.${extension}")
    add_custom_command(OUTPUT "${output}"
        COMMAND ${hg_assets_cli} --task build_heartgold_json_binary ${hg_assembler}
            --jsonproc "$<TARGET_FILE:hg_jsonproc>" --source "${source}" --template "${source}.txt"
            --output "${output}" --work-dir "${hg_asset_build}/generated/json-binary-work" --sha1 "${sha1}"
        DEPENDS hg_jsonproc "${source}" "${source}.txt" "${hg_manifest_reader}"
            ${gen4_source_tools} VERBATIM)
    set(hg_json_binary_outputs ${hg_json_binary_outputs} "${output}" PARENT_SCOPE)
endfunction()

hg_json_binary(tel/pmtel_book dat d3c4e790e1b02b3a905478a83aa3d2cd5fb13a57)
hg_json_binary(fielddata/wazaoshie/waza_oshie bin 2f72b525f5b1cbc7415fc6d055a469bd3a84dbc4)
add_custom_target(heartgold_json_binary_assets DEPENDS ${hg_json_binary_outputs})
list(APPEND heartgold_asset_targets heartgold_json_binary_assets)

# --- resdat ---
# Original sprite resource JSON/C data, compiled with its fixed DS record layout.
set(hg_resdat_work "${hg_asset_build}/generated/resdat")
set(hg_resdat_types "${hg_resdat_work}/resdat_types.h")
native_generate(resdat-types "${game_source}/include/sprite_resource.h" "${hg_resdat_types}"
    "${game_source}/include/sprite_resource_header.h")

hg_numbered_archive(data/resdat json "^resdat_([0-9]+)$" files/data/resdat
    "Sprite resources" "resource layouts configured")

# The encounter bank has different index names and padding from the two lists.
set(hg_zukan application/zukanlist/zkn_data)
function(hg_zukan_source stem generator)
    set(source "${game_source}/files/${hg_zukan}/${stem}")
    set(work "${hg_asset_build}/generated/${stem}")
    set(template "${work}/${stem}.json.txt")
    native_generate(${generator} "${source}.json.txt" "${template}" ${ARGN})
    add_custom_command(OUTPUT "${work}/${stem}.s"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${work}" "${cartridge_files}/${hg_zukan}"
        COMMAND $<TARGET_FILE:hg_jsonproc> "${source}.json" "${template}" "${work}/${stem}.s"
        DEPENDS hg_jsonproc "${source}.json" "${template}" ${ARGN} VERBATIM)
endfunction()

function(hg_zukan_archive stem name index padding)
    set(work "${hg_asset_build}/generated/${stem}")
    set(archive "${cartridge_files}/${hg_zukan}/${name}")
    set(obj "${work}/${name}.o")
    set(dep "${work}/${name}.d")
    add_custom_command(OUTPUT "${archive}.narc" "${archive}.naix" BYPRODUCTS "${obj}"
        COMMAND "${CMAKE_C_COMPILER}" --target=armv5te-none-eabi -x assembler-with-cpp
            -DPM_ASM ${ARGN} -MMD -MF "${dep}" -MQ "${archive}.narc" -c "${work}/${stem}.s" -o "${obj}"
        COMMAND $<TARGET_FILE:hg_o2narc> "${obj}" "${archive}.narc" ${index} -p ${padding}
        DEPENDS "${work}/${stem}.s" hg_o2narc DEPFILE "${dep}" VERBATIM)
    set(${stem}_outputs ${${stem}_outputs} "${archive}.narc" "${archive}.naix" PARENT_SCOPE)
endfunction()

function(hg_neutral_index relative versioned)
    add_custom_command(OUTPUT "${cartridge_files}/${relative}.naix"
        COMMAND ${hg_assets_cli} --task neutral_naix --input "${cartridge_files}/${versioned}.naix"
            --output "${cartridge_files}/${relative}.naix"
        DEPENDS "${cartridge_files}/${versioned}.naix" "${hg_manifest_reader}" VERBATIM)
endfunction()

hg_zukan_source(zukan_data zukan-template)
set(zukan_headers -I "${game_source}/include" -I "${hg_asset_aux}/include")
hg_zukan_archive(zukan_data zukan_data -N 0xFF ${zukan_headers})
hg_zukan_archive(zukan_data zukan_data_gira -N 0xFF -DGIRA ${zukan_headers})
add_custom_target(heartgold_zukan_data_assets DEPENDS ${zukan_data_outputs})

hg_zukan_source(zukan_enc zukan-enc-template "${game_source}/files/${hg_zukan}/zukan_enc.mk")
hg_zukan_archive(zukan_enc zukan_enc_gold -n 0x00)
hg_neutral_index("${hg_zukan}/zukan_enc" "${hg_zukan}/zukan_enc_gold")
add_custom_target(heartgold_zukan_enc_assets DEPENDS ${zukan_enc_outputs} "${cartridge_files}/${hg_zukan}/zukan_enc.naix")

# Original Make manifests specify the files, flags and order. Opening, title
# and overlay assets go through the same graphics jobs and archive packer.
function(hg_manifest_archive relative archive_relative manifest standalone)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${game_source}/${manifest}")
    file(GLOB inventory CONFIGURE_DEPENDS "${game_source}/files/${relative}/*")
    set(stage "${cartridge_files}/${relative}")
    list(TRANSFORM ARGN PREPEND "${stage}/" OUTPUT_VARIABLE members)
    string(MAKE_C_IDENTIFIER "heartgold_${relative}_assets" target)
    if(standalone)
        set(target heartgold_${standalone}_assets)
    elseif(relative MATCHES "^demo/(opening|title)/")
        get_filename_component(name "${relative}" NAME)
        set(target heartgold_${name}_assets)
    else()
        list(APPEND heartgold_overlay_index_targets ${target})
    endif()
    hg_narc(${target} "${archive_relative}" "${stage}" ${members}
        "${game_source}/${manifest}" "${game_source}/graphics_files_rules.mk" "${hg_manifest_reader}")
    if(NOT archive_relative STREQUAL relative)
        hg_neutral_index("${relative}" "${archive_relative}")
        add_custom_target(${target}_neutral DEPENDS "${cartridge_files}/${relative}.naix")
        # File dependencies alone duplicate producer rules across Make targets.
        add_dependencies(${target}_neutral ${target})
        list(APPEND heartgold_overlay_index_targets ${target}_neutral)
    endif()
    set(heartgold_overlay_index_targets "${heartgold_overlay_index_targets}" PARENT_SCOPE)
endfunction()

set(hg_manifest_cmake "${hg_asset_build}/generated/overlay-asset-plan.cmake")
execute_process(COMMAND ${hg_assets_cli}
    --root "${game_source}" --cmake "${hg_manifest_cmake}"
    OUTPUT_VARIABLE hg_manifest_plan COMMAND_ERROR_IS_FATAL ANY)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${hg_manifest_reader}" "${game_source}/graphics_files_rules.mk")
file(CONFIGURE OUTPUT "${hg_asset_build}/generated/overlay-asset-plan.json"
    CONTENT "${hg_manifest_plan}" @ONLY)
set(heartgold_overlay_index_targets)
include("${hg_manifest_cmake}")

# The original sound manifest identifies an existing SDAT; it is not generated
# from playback code or dependent on the historical DS linker.
set(sound_manifest "${game_source}/files/data/sound/sound_data.mk")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${sound_manifest}")
file(STRINGS "${sound_manifest}" sound_declaration REGEX "^SDAT := files/[^ ]+\\.sdat$")
if(NOT sound_declaration)
    message(FATAL_ERROR "Original sound archive manifest changed")
endif()
string(REGEX REPLACE "^SDAT := files/" "" sound_relative "${sound_declaration}")
set(sound_output "${cartridge_files}/${sound_relative}")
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

add_custom_target(heartgold_compile_assets DEPENDS ${heartgold_compile_asset_targets})

# Original runtime-only NitroFS producers absent from the compile asset graph.
set(cartridge_work "${hg_asset_build}/generated/cartridge/assets")
set(cartridge_hashes "${game_source}/heartgold.us/filesystem.sha1")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${cartridge_hashes}")
file(STRINGS "${cartridge_hashes}" cartridge_checksums)
set(cartridge_extra_outputs)

function(hg_cartridge_record relative original_id source template)
    cmake_parse_arguments(PARSE_ARGV 4 record "ASSEMBLY" "PADDING" "")
    set(mode)
    if(record_ASSEMBLY)
        list(APPEND mode --assembly)
    endif()
    if(DEFINED record_PADDING)
        list(APPEND mode --padding "${record_PADDING}")
    endif()
    set(expected "${cartridge_checksums}")
    list(FILTER expected INCLUDE REGEX "^[0-9a-f]+ [*]files/${original_id}$")
    if(NOT expected MATCHES "^([0-9a-f]+) ")
        message(FATAL_ERROR "Missing original checksum for ${original_id}")
    endif()
    set(sha1 "${CMAKE_MATCH_1}")
    get_filename_component(name "${relative}" NAME_WE)
    set(work "${cartridge_work}/${name}")
    set(output "${cartridge_files}/${relative}")
    set(fx "${hg_asset_aux}/include/nitro/fx/fx_const.h")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_source_rules}" --archive
            --game "${game_source}" --include "${hg_asset_aux}/include"
            --generated-files "${cartridge_files}" --clang "${CMAKE_C_COMPILER}"
            --jsonproc "$<TARGET_FILE:hg_jsonproc>" --o2narc "$<TARGET_FILE:hg_o2narc>"
            --json "${game_source}/files/${source}" --template "${game_source}/files/${template}"
            --output "${output}" --work "${work}" --depfile "${work}/records.d"
            --sha1 "${sha1}" ${mode}
        DEPENDS hg_jsonproc hg_o2narc ${gen4_source_tools} "${fx}"
            "${game_source}/files/${source}" "${game_source}/files/${template}"
        DEPFILE "${work}/records.d" VERBATIM)
    set(cartridge_extra_outputs ${cartridge_extra_outputs} "${output}" PARENT_SCOPE)
endfunction()

hg_cartridge_record(poketool/personal/personal.narc a/0/0/2
    poketool/personal/personal.json poketool/personal/personal.json.txt PADDING 0)
hg_cartridge_record(poketool/personal/evo.narc a/0/3/4
    poketool/personal/evo.json poketool/personal/evo.json.txt PADDING 0)
hg_cartridge_record(poketool/trainer/trdata.narc a/0/5/5
    poketool/trainer/trainers.json poketool/trainer/trdata.json.txt)
hg_cartridge_record(poketool/trainer/trpoke.narc a/0/5/6
    poketool/trainer/trainers.json poketool/trainer/trpoke.json.txt ASSEMBLY PADDING 0)
hg_cartridge_record(arc/headbutt.heartgold.us.narc a/2/5/2
    arc/headbutt.json arc/headbutt.json.txt ASSEMBLY)
hg_cartridge_record(data/photo_data.narc a/2/5/4
    data/photo_data.json data/photo_data.json.txt PADDING 0)

hg_csv(cartridge_extra_outputs poketool/personal/growtbl narc .txt)
hg_csv(cartridge_extra_outputs fielddata/tsurepoke/tp_param narc .csv.txt)

hg_script_archive(battledata/script/effect_script "Battle effects" "move effects"
    cartridge/assets/effect heartgold_runtime_effect_assets)

set(easy_chat resource/eng/pms_aikotoba/pms_aikotoba)
set(easy_chat_member "${cartridge_work}/easy-chat/tmp.bin")
set(hg_asset_batch_dependencies heartgold_msg_assets "${gen4_assembly_script}" ${gen4_source_tools})
hg_asset_batches(easy_chat script "${cartridge_work}/asm" "${cartridge_work}/easy-chat"
    "${game_source}/files/${easy_chat}.s" BINARY "${easy_chat_member}"
    ${hg_assembler} --libntr "${ntr_source}" --generated-files "${cartridge_files}")
hg_narc(heartgold_runtime_easy_chat_assets "${easy_chat}" "${cartridge_work}/easy-chat" "${easy_chat_member}")

set(area data/gs_areawindow)
set(area_members)
file(GLOB area_images CONFIGURE_DEPENDS "${game_source}/files/${area}/*.png")
foreach(source IN LISTS area_images)
    get_filename_component(stem "${source}" NAME_WE)
    set(tile "${cartridge_work}/area/${stem}.NCGR")
    set(palette "${cartridge_work}/area/${stem}.NCLR")
    hg_asset_gfx("${source}" "${tile}" -version101 -sopc)
    hg_asset_gfx("${source}" "${palette}")
    list(APPEND area_members "${tile}" "${palette}")
endforeach()
hg_narc(heartgold_runtime_area_assets "${area}" "${cartridge_work}/area" ${area_members})

set(icon poketool/icongra/poke_icon)
set(icon_source "${game_source}/files/${icon}")
set(icon_members)
file(GLOB icon_inputs CONFIGURE_DEPENDS "${icon_source}/*.pal" "${icon_source}/*.png" "${icon_source}/*.json")
foreach(source IN LISTS icon_inputs)
    get_filename_component(stem "${source}" NAME_WE)
    get_filename_component(extension "${source}" EXT)
    set(flags)
    if(extension STREQUAL ".png")
        set(type NCGR)
        set(flags -clobbersize -version101)
    elseif(extension STREQUAL ".pal")
        set(type NCLR)
        set(flags -bitdepth 4)
    elseif(stem MATCHES "0000000[135]$")
        set(type NANR)
    elseif(stem MATCHES "0000000[246]$")
        set(type NCER)
    else()
        message(FATAL_ERROR "Unrecognized original icon member ${source}")
    endif()
    set(member "${cartridge_work}/icon/${stem}.${type}")
    hg_asset_gfx("${source}" "${member}" ${flags})
    list(APPEND icon_members "${member}")
endforeach()
hg_narc(heartgold_runtime_icon_assets "${icon}/poke_icon" "${cartridge_work}/icon"
    METADATA "${icon_source}" ${icon_members})

set(sprite poketool/pokegra/pokegra)
set(sprite_source "${game_source}/files/${sprite}")
set(sprite_members)
file(GLOB female_back CONFIGURE_DEPENDS "${sprite_source}/*/female/back.png")
foreach(source IN LISTS female_back)
    get_filename_component(female_dir "${source}" DIRECTORY)
    get_filename_component(dir "${female_dir}" DIRECTORY)
    get_filename_component(number "${dir}" NAME)
    set(id 0)
    foreach(image female/back male/back female/front male/front)
        set(member "${cartridge_work}/sprites/${number}-0${id}.NCGR")
        hg_asset_gfx("${dir}/${image}.png" "${member}" -scanfronttoback -handleempty)
        list(APPEND sprite_members "${member}")
        math(EXPR id "${id}+1")
    endforeach()
    foreach(pose front back)
        set(member "${cartridge_work}/sprites/${number}-0${id}.NCLR")
        if(number STREQUAL "0000")
            hg_asset_host_job(graphics copy "${dir}/4_000${id}.NCLR" "${member}")
        else()
            set(source "${dir}/male/${pose}.png")
            set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
            file(SIZE "${source}" size)
            if(size EQUAL 0)
                set(source "${dir}/female/${pose}.png")
            endif()
            hg_asset_gfx("${source}" "${member}" -bitdepth 8 -nopad -comp 10)
        endif()
        list(APPEND sprite_members "${member}")
        math(EXPR id "${id}+1")
    endforeach()
endforeach()
hg_narc(heartgold_runtime_sprite_assets "${sprite}" "${cartridge_work}/sprites" ${sprite_members})

add_custom_target(heartgold_runtime_cartridge_assets DEPENDS ${cartridge_extra_outputs}
    heartgold_runtime_effect_assets heartgold_runtime_easy_chat_assets
    heartgold_runtime_area_assets heartgold_runtime_icon_assets heartgold_runtime_sprite_assets)

# One command line owns both dependency discovery and serialization.
set(HEARTGOLD_ARM9_OVERLAY_SPEC "" CACHE FILEPATH "Validated original ARM9 overlay table specification")
set(hg_cartridge_script "${hg_asset_source}/assets/source_cartridge.py")
set(hg_cartridge "${hg_asset_aux}/cartridge/heartgold-source-cartridge.nds")
set(hg_cartridge_manifest "${hg_asset_aux}/cartridge/cartridge-manifest.json")
set(hg_card_command "${Python3_EXECUTABLE}" -B "${hg_cartridge_script}"
    --game "${game_source}" --generated "${cartridge_files}" --output "${hg_cartridge}"
    --manifest "${hg_cartridge_manifest}")
if(HEARTGOLD_ARM9_OVERLAY_SPEC)
    list(APPEND hg_card_command --arm9-overlay-spec "${HEARTGOLD_ARM9_OVERLAY_SPEC}")
endif()
get_filename_component(hg_card_tools "${hg_asset_source}/../common" ABSOLUTE)
set(hg_card_recipe "${hg_cartridge_script}" "${hg_card_tools}/cartridge/nitrofs.py"
    "${hg_card_tools}/compiler/source_rules.py" "${hg_card_tools}/compiler/compilation.py"
    "${game_source}/filesystem.mk" ${HEARTGOLD_ARM9_OVERLAY_SPEC})
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${hg_card_recipe})
execute_process(COMMAND ${hg_card_command} --inputs OUTPUT_VARIABLE hg_cartridge_inputs
    OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
string(REPLACE "\n" ";" hg_cartridge_inputs "${hg_cartridge_inputs}")
add_custom_command(OUTPUT "${hg_cartridge}" "${hg_cartridge_manifest}"
    COMMAND ${hg_card_command}
    DEPENDS ${hg_card_recipe} ${hg_cartridge_inputs} VERBATIM)
add_custom_target(heartgold_cartridge DEPENDS "${hg_cartridge}" "${hg_cartridge_manifest}")
add_dependencies(heartgold_cartridge ${heartgold_asset_targets} heartgold_runtime_cartridge_assets)
