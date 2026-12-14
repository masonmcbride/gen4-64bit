# One guarded transformation, one output per original input. Headers retain their
# original include names; sources retain their original relative path and #line.
set(native_script "${hg_compiler_dir}/native_sources.py")
function(native_generate kind input output)
    set(job "{}")
    foreach(field IN ITEMS kind input output)
        string(JSON job SET "${job}" "${field}" "\"${${field}}\"")
    endforeach()
    set(dependencies "[]")
    set(index 0)
    foreach(dependency IN LISTS ARGN)
        string(JSON dependencies SET "${dependencies}" ${index} "\"${dependency}\"")
        math(EXPR index "${index}+1")
    endforeach()
    string(JSON job SET "${job}" dependencies "${dependencies}")
    set_property(GLOBAL APPEND PROPERTY HG_NATIVE_SOURCE_JOBS "${job}")
    set_property(GLOBAL APPEND PROPERTY HG_NATIVE_SOURCE_OUTPUTS "${output}")
    set_property(GLOBAL APPEND PROPERTY HG_NATIVE_SOURCE_INPUTS "${input}" ${ARGN})
    set_source_files_properties("${output}" PROPERTIES GENERATED TRUE)
endfunction()

function(native_finalize)
    get_property(jobs GLOBAL PROPERTY HG_NATIVE_SOURCE_JOBS)
    get_property(outputs GLOBAL PROPERTY HG_NATIVE_SOURCE_OUTPUTS)
    get_property(inputs GLOBAL PROPERTY HG_NATIVE_SOURCE_INPUTS)
    list(REMOVE_DUPLICATES outputs)
    list(REMOVE_DUPLICATES inputs)
    list(JOIN jobs ",\n" records)
    set(records "[${records}]")
    # Recipe files are source inputs, never generated objects. New helpers
    # invalidate the manifest; unchanged configuration preserves its timestamp.
    file(GLOB_RECURSE recipes CONFIGURE_DEPENDS "${hg_compiler_dir}/*.py"
        "${hg_compiler_dir}/*.json" "${hg_compiler_dir}/*.json.gz")
    list(APPEND recipes "${hg_host_source}/compiler/guest32/catalogue.json"
        ${gen4_middleware_tools} "${gen4_assembly_script}")
    set(recipe_json "[]")
    set(index 0)
    foreach(recipe IN LISTS recipes)
        string(JSON recipe_json SET "${recipe_json}" ${index} "\"${recipe}\"")
        math(EXPR index "${index}+1")
    endforeach()
    set(manifest "${native_binary}/native-source-batch/jobs.json")
    file(GENERATE OUTPUT "${manifest}" CONTENT
        "{\"root\":\"${game_source}\",\"binary\":\"${native_binary}\",\"recipes\":${recipe_json},\"jobs\":${records}}\n")
    # Ninja owns the generated files, not a permanently-dirty phony command.
    # The depfile records auxiliary headers read by guarded transformations.
    set(stamp "${native_binary}/native-source-batch/complete.stamp")
    set(depfile "${native_binary}/native-source-batch/inputs.d")
    add_custom_command(OUTPUT "${stamp}" ${outputs}
        COMMAND "${Python3_EXECUTABLE}" -B "${hg_compiler_dir}/native_sources.py" --task native_source_batch
            --manifest "${manifest}" --stamp "${stamp}" --depfile "${depfile}"
        DEPENDS "${manifest}" "${hg_compiler_dir}/native_sources.py"
            ${recipes} ${inputs}
        DEPFILE "${depfile}"
        COMMENT "Preparing changed native sources"
        VERBATIM)
    add_custom_target(heartgold_native_source_preparation DEPENDS "${stamp}" ${outputs})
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
