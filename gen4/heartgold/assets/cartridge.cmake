# Original runtime-only NitroFS producers absent from the compile asset graph.
set(cartridge_files "${hg_asset_build}/generated/files")
set(cartridge_work "${hg_asset_build}/generated/cartridge/assets")
set(cartridge_hashes "${game_source}/heartgold.us/filesystem.sha1")
if(NOT DEFINED hg_cartridge_fx_include)
    set(hg_cartridge_fx_include "${hg_asset_build}/include")
endif()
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
    set(tool "${gen4_common}/compiler/source_rules.py")
    set(fx "${hg_cartridge_fx_include}/nitro/fx/fx_const.h")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --archive
            --game "${game_source}" --include "${hg_cartridge_fx_include}"
            --generated-files "${cartridge_files}" --clang "${CMAKE_C_COMPILER}"
            --jsonproc "$<TARGET_FILE:hg_jsonproc>" --o2narc "$<TARGET_FILE:hg_o2narc>"
            --json "${game_source}/files/${source}" --template "${game_source}/files/${template}"
            --output "${output}" --work "${work}" --depfile "${work}/records.d"
            --sha1 "${sha1}" ${mode}
        DEPENDS hg_jsonproc hg_o2narc "${tool}" "${fx}"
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

function(hg_cartridge_csv relative schema constants)
    set(csv "${game_source}/files/${relative}.csv")
    set(schema "${game_source}/files/${schema}")
    set(output "${cartridge_files}/${relative}.narc")
    get_filename_component(parent "${output}" DIRECTORY)
    add_custom_command(OUTPUT "${output}" "${cartridge_files}/${relative}.naix"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${parent}"
        COMMAND "$<TARGET_FILE:hg_csv2bin>" compile "${csv}" "${output}" "${schema}"
            -i "${game_source}/include" --naix
        DEPENDS hg_csv2bin "${csv}" "${schema}" "${game_source}/include/constants/${constants}" VERBATIM)
    set(cartridge_extra_outputs ${cartridge_extra_outputs} "${output}" PARENT_SCOPE)
endfunction()
hg_cartridge_csv(poketool/personal/growtbl poketool/personal/growtbl.txt pokemon.h)
hg_cartridge_csv(fielddata/tsurepoke/tp_param fielddata/tsurepoke/tp_param.csv.txt follow_mon_idx.h)

function(hg_cartridge_script input output)
    get_filename_component(stem "${input}" NAME_WE)
    set(work "${cartridge_work}/asm")
    set(tool "${hg_asset_source}/assets/asset_manifest.py")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --task build_heartgold_script
            --source "${input}" --binary "${output}" --work-dir "${work}"
            --game "${game_source}" --libntr "${ntr_source}" --generated-files "${cartridge_files}"
            --clang "${CMAKE_C_COMPILER}" --objcopy "${HG_ASSET_OBJCOPY}" --readelf "${HG_ASSET_READELF}"
        DEPENDS "${tool}" "${input}" heartgold_msg_assets
        DEPFILE "${work}/${stem}.d" VERBATIM)
endfunction()

set(effect battledata/script/effect_script)
set(effect_members)
file(GLOB effect_sources CONFIGURE_DEPENDS "${game_source}/files/${effect}/*.s")
foreach(source IN LISTS effect_sources)
    get_filename_component(stem "${source}" NAME_WE)
    set(member "${cartridge_work}/effect/${stem}.bin")
    hg_cartridge_script("${source}" "${member}")
    list(APPEND effect_members "${member}")
endforeach()
hg_ordered_archive(heartgold_runtime_effect_assets "${effect}" "${cartridge_work}/effect" ${effect_members})

set(easy_chat resource/eng/pms_aikotoba/pms_aikotoba)
set(easy_chat_member "${cartridge_work}/easy-chat/tmp.bin")
hg_cartridge_script("${game_source}/files/${easy_chat}.s" "${easy_chat_member}")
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
foreach(metadata .narcorder .narcignore)
    if(EXISTS "${icon_source}/${metadata}")
        configure_file("${icon_source}/${metadata}" "${cartridge_work}/icon/${metadata}" COPYONLY)
        list(APPEND icon_members "${cartridge_work}/icon/${metadata}")
    endif()
endforeach()
hg_narc(heartgold_runtime_icon_assets "${icon}/poke_icon" "${cartridge_work}/icon" ${icon_members})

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
