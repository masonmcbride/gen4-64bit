function(ntr_generate kind input output)
    set(adapter "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/native_sources.py")
    set(catalogue "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/data/sdk_patches.json")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --kind "${kind}"
            --input "${input}" --output "${output}"
        DEPENDS "${adapter}" "${catalogue}" "${input}"
        VERBATIM)
endfunction()
