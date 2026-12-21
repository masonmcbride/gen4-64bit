if(CMAKE_HOST_WIN32)
    set(gen4_host_suffix ".exe")
endif()
include_guard(DIRECTORY)
get_filename_component(gen4_common "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)
get_filename_component(gen4_root "${gen4_common}/../.." ABSOLUTE)
file(REAL_PATH "${gen4_root}/upstream" gen4_upstream)
file(REAL_PATH "${gen4_upstream}/libntr" ntr_source)
set(gen4_tests "${gen4_root}/gen4/tests")
set(gen4_entry "${gen4_common}/runtime/start_game.cpp")

# Both ports use the matching SDK and wireless code from this upstream checkout.
file(REAL_PATH "${gen4_upstream}/pokeheartgold" gen4_middleware_root)
set(gen4_compilation "${gen4_common}/compiler/compilation.py")
set(gen4_sdk_rules "${CMAKE_CURRENT_LIST_DIR}/data/sdk.json")
set(gen4_source_rules "${CMAKE_CURRENT_LIST_DIR}/source_rules.py")
set(gen4_source_tools "${gen4_source_rules}" "${gen4_compilation}")
set(gen4_middleware_tools "${gen4_sdk_rules}" ${gen4_source_tools})
set(gen4_guest_link "${gen4_common}/compiler/guest_link.py")
set(gen4_nitro_wireless "${gen4_common}/compiler/nitro_wireless.py")
set(gen4_nitrofs "${gen4_common}/cartridge/nitrofs.py")
set(gen4_assembly_script "${gen4_common}/compiler/assembly.py")

set(gen4_lock "${gen4_root}/gen4/build/sources.lock.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${gen4_lock}")
file(READ "${gen4_lock}" gen4_pins)
string(JSON LIBNTR_COMMIT GET "${gen4_pins}" repositories upstream/libntr revision)
string(JSON HEARTGOLD_COMMIT GET "${gen4_pins}" repositories upstream/pokeheartgold revision)
string(JSON PLATINUM_COMMIT GET "${gen4_pins}" repositories upstream/pokeplatinum revision)

function(gen4_compiler_tool target source)
    add_executable(${target} "${source}")
    target_compile_features(${target} PRIVATE cxx_std_17)
    if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
        target_compile_options(${target} PRIVATE -O2)
    endif()
endfunction()

macro(gen4_find_llvm)
    if(NOT LLVM_FOUND)
        get_filename_component(bin "${CMAKE_CXX_COMPILER}" DIRECTORY)
        find_package(LLVM REQUIRED CONFIG HINTS "${bin}/../lib/cmake/llvm"
            /opt/homebrew/opt/llvm/lib/cmake/llvm /usr/local/opt/llvm/lib/cmake/llvm)
    endif()
    if(NOT LLVM_VERSION_MAJOR EQUAL 23)
        message(FATAL_ERROR "Use the reference LLVM 23 compiler libraries")
    endif()
endmacro()

function(gen4_guest_runtime target)
    set(source "${gen4_common}/guest32")
    add_library(${target} STATIC "${source}/guest32.c" "${source}/guest32_overlay.c")
    target_compile_features(${target} PUBLIC c_std_11)
    if(WIN32)
        target_link_libraries(${target} PUBLIC ntr_windows_host)
    else()
        # Native continuations use the Apple ARM64 calling convention. Keep
        # both services lazy so a guest with no scheduler needs no dispatcher.
        get_filename_component(game "${PROJECT_SOURCE_DIR}" NAME)
        set(prefix "${game}_guest32")
        add_library(${prefix}_context STATIC "${source}/guest32_context.c" "${source}/guest32_context.S")
        target_include_directories(${prefix}_context PRIVATE "${gen4_common}")
        add_library(${prefix}_libc_memory STATIC "${source}/bridges.c")
        add_library(overlay_native STATIC "${gen4_common}/overlays/overlay_native.c")
        target_include_directories(overlay_native PUBLIC "${ntr_source}/include"
            "${gen4_common}/runtime" "${gen4_common}/overlays")
        target_compile_features(overlay_native PUBLIC c_std_11)
        target_link_libraries(${target} PUBLIC overlay_native ${prefix}_context ${prefix}_libc_memory)
    endif()
endfunction()

# A scalar CPS call must never pull in the unrelated voice or cache providers.
function(gen4_guest_services prefix include_root sdk_headers preparation)
    set(source "${gen4_common}/guest32")
    add_library(${prefix}_cache STATIC "${source}/bridges.c")
    target_compile_definitions(${prefix}_cache PRIVATE HG_BRIDGE_CACHE)
    target_link_libraries(${prefix}_cache PUBLIC ntr_os)

    add_library(${prefix}_scalar_bridges STATIC)
    target_link_libraries(${prefix}_scalar_bridges PRIVATE nitro_sdk)
    foreach(kind IN ITEMS CPS_RETURN CPS_ARGS VCT)
        set(adapter "${prefix}_${kind}")
        add_library(${adapter} OBJECT "${source}/bridges.c")
        target_compile_definitions(${adapter} PRIVATE HG_BRIDGE_${kind})
        target_compile_options(${adapter} PRIVATE "-idirafter${sdk_headers}")
        target_include_directories(${adapter} PRIVATE "${include_root}")
        target_link_libraries(${adapter} PRIVATE nitro_sdk)
        add_dependencies(${adapter} ${preparation})
        target_sources(${prefix}_scalar_bridges PRIVATE $<TARGET_OBJECTS:${adapter}>)
    endforeach()
endfunction()

# Emit one source member under its original ARM ABI, or its host declarations
# when no triple is supplied. Both outputs must invalidate on header changes.
function(gen4_guest_ir source ir)
    cmake_parse_arguments(job "" "TRIPLE" "FLAGS;DEPENDS" ${ARGN})
    get_target_property(tools guest32-lower GEN4_LLVM_TOOLS_DIR)
    get_filename_component(directory "${ir}" DIRECTORY)
    set(arm)
    if(job_TRIPLE)
        set(arm --target=${job_TRIPLE} -ffreestanding -fno-builtin -fsigned-char
            -fno-short-enums -Xclang -disable-O0-optnone -Xclang -disable-llvm-passes)
    endif()
    add_custom_command(OUTPUT "${ir}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${directory}"
        COMMAND "${tools}/clang${gen4_host_suffix}" ${arm} ${job_FLAGS} -O0 -MD -MF "${ir}.d" -MT "${ir}"
            -S -emit-llvm "${source}" -o "${ir}"
        DEPENDS "${source}" "${tools}/clang${gen4_host_suffix}" ${job_DEPENDS}
        DEPFILE "${ir}.d" VERBATIM)
endfunction()

function(gen4_lower_guest input ir)
    cmake_parse_arguments(job "PIC;EXTERNALS" "PREFIX;OBJECT;ABI;NATIVE" "ENTRIES" ${ARGN})
    if(job_UNPARSED_ARGUMENTS OR NOT job_PREFIX OR (job_ABI AND NOT job_NATIVE) OR (job_NATIVE AND NOT job_ABI))
        message(FATAL_ERROR "Invalid guest module declaration for ${ir}")
    endif()
    get_target_property(tools guest32-lower GEN4_LLVM_TOOLS_DIR)
    set(compiler "${tools}/clang${gen4_host_suffix}")
    set(options --target=arm64-apple-macosx14.0.0 -O2)
    set(flags)
    if(WIN32)
        # Ask the configured cross compiler for its real target ABI. The host
        # LLVM installation emits the original ARM IR, including on WSL.
        set(compiler "${CMAKE_C_COMPILER}")
        set(options -O2)
        get_filename_component(dir "${ir}" DIRECTORY)
        file(CONFIGURE OUTPUT "${dir}/target.c" CONTENT "int gen4_target;\n")
        execute_process(COMMAND "${compiler}" -S -emit-llvm "${dir}/target.c" -o "${dir}/target.ll"
            COMMAND_ERROR_IS_FATAL ANY)
        file(READ "${dir}/target.ll" probe)
        foreach(field IN ITEMS triple datalayout)
            if(NOT probe MATCHES "target ${field} = \"([^\"]+)\"")
                message(FATAL_ERROR "Missing target ${field} in cross compiler IR")
            endif()
            set(${field} "${CMAKE_MATCH_1}")
        endforeach()
        list(APPEND flags --target-triple "${triple}" --target-data-layout "${datalayout}")
    endif()
    list(APPEND flags --prefix "${job_PREFIX}")
    if(job_ABI)
        list(APPEND flags --abi "${job_ABI}" --native-ir "${job_NATIVE}")
    endif()
    if(job_EXTERNALS)
        list(APPEND flags --guest-externals)
    endif()
    foreach(entry IN LISTS job_ENTRIES)
        list(APPEND flags --entry "${entry}")
    endforeach()
    add_custom_command(OUTPUT "${ir}"
        COMMAND $<TARGET_FILE:guest32-lower> "${input}" "${ir}" ${flags}
        DEPENDS guest32-lower "${input}" ${job_ABI} ${job_NATIVE} VERBATIM)
    if(job_OBJECT)
        if(job_PIC)
            list(APPEND options -fPIC)
        endif()
        add_custom_command(OUTPUT "${job_OBJECT}"
            COMMAND "${compiler}" ${options} -c "${ir}" -o "${job_OBJECT}"
            DEPENDS "${ir}" "${compiler}" VERBATIM)
    endif()
endfunction()

function(gen4_guest_compiler)
    gen4_find_llvm()
    set(headers "${CMAKE_CURRENT_BINARY_DIR}")
    if(ARGC GREATER 0)
        set(headers "${ARGV0}")
    endif()
    set(rules "${gen4_common}/guest32/rules.json")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${rules}")
    file(READ "${rules}" catalogue)
    string(JSON GUEST32_RULE_CATALOG GET "${catalogue}")
    file(CONFIGURE OUTPUT "${headers}/rules_catalog.h" CONTENT
        "static constexpr const char *Guest32Rules = R\"G32RULES(@GUEST32_RULE_CATALOG@)G32RULES\";\n" @ONLY)
    gen4_compiler_tool(guest32-lower "${gen4_common}/guest32/lower.cpp")
    set_property(TARGET guest32-lower PROPERTY GEN4_LLVM_TOOLS_DIR "${LLVM_TOOLS_BINARY_DIR}")
    target_include_directories(guest32-lower PRIVATE "${headers}")
    target_include_directories(guest32-lower SYSTEM PRIVATE ${LLVM_INCLUDE_DIRS})
    separate_arguments(definitions NATIVE_COMMAND "${LLVM_DEFINITIONS}")
    target_compile_options(guest32-lower PRIVATE ${definitions})
    if(TARGET LLVM)
        target_link_libraries(guest32-lower PRIVATE LLVM)
    else()
        # Official Linux LLVM distributions carry component archives; Homebrew uses
        # the shared LLVM target. Both use the same pinned compiler APIs.
        llvm_map_components_to_libnames(libraries Core IRReader BitWriter Passes Object)
        target_link_libraries(guest32-lower PRIVATE ${libraries})
    endif()

    # The Windows host-tools stage only lowers IR and links LLVM statically.
    if(GEN4_STAGE STREQUAL "compiler")
        return()
    endif()
    find_package(Clang REQUIRED CONFIG HINTS "${LLVM_INSTALL_PREFIX}/lib/cmake/clang")
    gen4_compiler_tool(guest32-codegen "${gen4_common}/guest32/codegen.cpp")
    set_target_properties(guest32-codegen PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${headers}")
    target_include_directories(guest32-codegen SYSTEM PRIVATE ${LLVM_INCLUDE_DIRS} ${CLANG_INCLUDE_DIRS})
    target_compile_options(guest32-codegen PRIVATE ${definitions})
    target_compile_definitions(guest32-codegen PRIVATE GEN4_CLANG_EXECUTABLE="${LLVM_TOOLS_BINARY_DIR}/clang")
    target_link_libraries(guest32-codegen PRIVATE clang-cpp LLVM)
    # Shared compiler libraries are explicit receipt inputs, not runtime discovery.
    file(GENERATE OUTPUT "${headers}/codegen-inputs.json" CONTENT
        "{\"version\":1,\"compiler\":\"${LLVM_TOOLS_BINARY_DIR}/clang\",\"libraries\":[\"$<TARGET_FILE:clang-cpp>\",\"$<TARGET_FILE:LLVM>\"]}\n")
endfunction()

# Each ARM7 member owns its IR, dependencies, diagnostics and cache receipt.
# Both ports compile the whole set in one invocation with one verified input set.
function(gen4_arm7_wireless directory stamp depfile)
    cmake_parse_arguments(PARSE_ARGV 3 job "" "DRIVER;BUILD" "TASK;OPTIONS;MEMBERS;INPUTS;OUTPUTS;BYPRODUCTS")
    get_target_property(tools guest32-lower GEN4_LLVM_TOOLS_DIR)
    get_target_property(compiler guest32-codegen RUNTIME_OUTPUT_DIRECTORY)
    set(outputs "${stamp}" ${job_OUTPUTS})
    set(products arm32-layouts.json wmsp_system.c.layouts.log ${job_BYPRODUCTS})
    foreach(source IN LISTS job_MEMBERS)
        get_filename_component(stem "${source}" NAME_WLE)
        list(APPEND products "${stem}.ll" "${stem}.d" "${stem}.log" "${stem}.ll.receipt.json")
    endforeach()
    list(REMOVE_ITEM products ${outputs})
    list(TRANSFORM products PREPEND "${directory}/")
    list(TRANSFORM outputs PREPEND "${directory}/")
    add_custom_command(OUTPUT ${outputs} BYPRODUCTS ${products}
        COMMAND "${Python3_EXECUTABLE}" -B "${job_DRIVER}" ${job_TASK}
            --game "${game_source}" --build "${job_BUILD}" --out "${directory}"
            ${job_OPTIONS} --codegen $<TARGET_FILE:guest32-codegen> --depfile "${directory}/${depfile}"
        DEPENDS guest32-codegen "${compiler}/codegen-inputs.json" "${tools}/clang${gen4_host_suffix}"
            "${Python3_EXECUTABLE}" "${job_DRIVER}" "${gen4_assembly_script}" "${gen4_guest_link}"
            ${gen4_source_tools} "${gen4_nitro_wireless}" ${job_INPUTS}
        DEPFILE "${directory}/${depfile}"
        COMMENT "Compiling original ARM7 wireless image" VERBATIM)
endfunction()

# Both titles and the firmware round-trip test use the original DWC commands.
function(gen4_dwc_nvram target)
    set(source "${CMAKE_CURRENT_BINARY_DIR}/sdk/firmware/dwc_nvram.c")
    if(NOT TARGET gen4_dwc_nvram_source)
        gen4_middleware_source(lib/NitroDWC/src/dwc_nvram.c "${source}")
        add_custom_target(gen4_dwc_nvram_source DEPENDS "${source}")
    endif()
    add_dependencies(${target} gen4_dwc_nvram_source)
    target_sources(${target} PRIVATE "${source}")
endfunction()

function(gen4_dwc_storage source kind output)
    set(dwc "${source}/lib/NitroDWC/asm")
    file(GLOB tables CONFIGURE_DEPENDS "${dwc}/wifi_setup_*_bss.s")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_source_rules}" --storage "${kind}" "${source}" "${output}"
        DEPENDS ${gen4_source_tools} "${dwc}/dwc_lib_bss.s" "${dwc}/dwc_lib_rodata.s"
            "${source}/asm/wifi_setup_data.s" ${tables} VERBATIM)
endfunction()

function(gen4_network target game)
    target_include_directories(${target} PUBLIC "${gen4_common}/wireless")
    set(http "${gen4_common}/wireless/native_http.cpp")
    target_sources(${target} PRIVATE "${gen4_common}/wireless/network.c" "${http}")
    target_compile_features(${target} PRIVATE cxx_std_17)
    if(game STREQUAL "platinum")
        target_compile_definitions(${target} PUBLIC
            HG_WFC_BACKEND_ENV="PLATINUM_WFC_BACKEND" HG_WFC_DECIMAL_IPV4)
    endif()
    if(APPLE)
        find_library(SECURITY Security REQUIRED)
        find_library(FOUNDATION Foundation REQUIRED)
        set_source_files_properties("${http}" PROPERTIES LANGUAGE OBJCXX COMPILE_OPTIONS "-fobjc-arc")
        target_link_libraries(${target} PUBLIC "${FOUNDATION}" "${SECURITY}")
    elseif(WIN32)
        target_link_libraries(${target} PRIVATE winhttp ole32 shell32)
    endif()
endfunction()

# Use the original ARM9 VRAM/lock lifecycle with pointer-width PXI callbacks.
function(gen4_wvr target)
    set(source "${CMAKE_CURRENT_BINARY_DIR}/sdk/wireless/wvr.c")
    gen4_middleware_source(lib/NitroSDK/src/wvr.c "${source}")
    target_sources(${target} PRIVATE "${gen4_common}/wireless/wm.c" "${source}")
endfunction()

function(gen4_wireless target)
    gen4_wvr(${target})
    set(wm "${gen4_middleware_root}/lib/NitroSDK/src")
    target_sources(${target} PRIVATE
        "${ntr_source}/libraries/wm/src/wm_core_compat.c"
        "${wm}/wm_requests.c"
        "${wm}/wm_data_sharing.c"
        "${wm}/wm_settings.c")
endfunction()

# Each producing stage has its own manifest, dependency file and receipt.
function(gen4_json_string result value)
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

function(gen4_json_array output)
    set(items)
    foreach(value IN LISTS ARGN)
        gen4_json_string(quoted "${value}")
        list(APPEND items "${quoted}")
    endforeach()
    list(JOIN items "," items)
    set(${output} "[${items}]" PARENT_SCOPE)
endfunction()

# Source generation and asset conversion declare their inputs and outputs
# in the project that owns the target. Preserve job order for the producer.
function(gen4_add_job group inputs outputs job)
    set_property(DIRECTORY APPEND PROPERTY GEN4_${group}_JOBS "${job}")
    set_property(DIRECTORY APPEND PROPERTY GEN4_${group}_INPUTS ${inputs})
    set_property(DIRECTORY APPEND PROPERTY GEN4_${group}_OUTPUTS ${outputs})
    set_source_files_properties(${outputs} PROPERTIES GENERATED TRUE)
endfunction()

function(gen4_batch group jobs inputs outputs)
    get_property(rows DIRECTORY PROPERTY GEN4_${group}_JOBS)
    list(JOIN rows ",\n" records)
    set(${jobs} "${records}" PARENT_SCOPE)
    foreach(field IN ITEMS inputs outputs)
        string(TOUPPER "${field}" key)
        get_property(paths DIRECTORY PROPERTY GEN4_${group}_${key})
        list(REMOVE_DUPLICATES paths)
        set(${${field}} "${paths}" PARENT_SCOPE)
    endforeach()
endfunction()

function(gen4_source_job group catalogue kind input output)
    gen4_json_string(source "${input}")
    gen4_json_string(destination "${output}")
    gen4_json_array(dependencies ${ARGN} ${catalogue})
    set(recipe "")
    if(catalogue)
        gen4_json_string(path "${catalogue}")
        set(recipe ",\"catalogue\":${path}")
    endif()
    gen4_add_job("${group}" "${input};${ARGN};${catalogue}" "${output}"
        "{\"kind\":\"${kind}\",\"input\":${source},\"output\":${destination},\"dependencies\":${dependencies}${recipe}}")
endfunction()

function(gen4_source_batch group root binary)
    cmake_parse_arguments(batch "" "BARRIER" "DRIVER;INPUT_ROOTS;OUTPUT_ROOTS;RECIPES" ${ARGN})
    gen4_batch("${group}" records inputs outputs)
    if(NOT records)
        return()
    endif()
    set(recipes ${gen4_middleware_tools} ${batch_RECIPES})
    gen4_json_array(files ${recipes})
    gen4_json_array(readable ${batch_INPUT_ROOTS})
    gen4_json_array(writable ${batch_OUTPUT_ROOTS})
    gen4_json_string(root_path "${root}")
    gen4_json_string(build_path "${binary}")
    set(directory "${binary}/${group}-source-batch")
    set(manifest "${directory}/jobs.json")
    set(stamp "${directory}/complete.stamp")
    set(depfile "${directory}/inputs.d")
    file(GENERATE OUTPUT "${manifest}" CONTENT
        "{\"root\":${root_path},\"binary\":${build_path},\"input_roots\":${readable},\"output_roots\":${writable},\"recipes\":${files},\"jobs\":[${records}]}\n")
    add_custom_command(OUTPUT "${stamp}" ${outputs}
        COMMAND "${Python3_EXECUTABLE}" -B ${batch_DRIVER}
            --manifest "${manifest}" --stamp "${stamp}" --depfile "${depfile}"
        DEPENDS "${manifest}" ${recipes} ${inputs}
        DEPFILE "${depfile}"
        COMMENT "Preparing changed ${group} sources" VERBATIM)
    if(batch_BARRIER)
        add_custom_target(${batch_BARRIER} DEPENDS "${stamp}" ${outputs})
    endif()
endfunction()

function(gen4_sdk_sources)
    get_property(inputs DIRECTORY PROPERTY GEN4_SDK_INPUTS)
    gen4_source_batch(sdk "${gen4_middleware_root}" "${CMAKE_CURRENT_BINARY_DIR}"
        RECIPES "${gen4_assembly_script}"
        INPUT_ROOTS "${ntr_source}" ${inputs}
        OUTPUT_ROOTS ${GEN4_GENERATED}
        DRIVER "${gen4_source_rules}" --batch)
endfunction()
cmake_language(DEFER CALL gen4_sdk_sources)

function(gen4_msl_sources result output)
    set(msl "${gen4_middleware_root}/lib/MSL_C")
    set(sources)
    foreach(member asm/msl_assert_data.s src/msl_strtoul.c src/msl_strtoul_core.c
                   src/msl_scanf_string_read.c src/msl_qsort.c asm/MSL_Common_ctype.s)
        string(REGEX REPLACE "[.]s$" ".c" source "${output}/lib/MSL_C/${member}")
        gen4_source_job(sdk "" coordinated-msl "${msl}/${member}" "${source}")
        list(APPEND sources "${source}")
    endforeach()
    set(${result} "${sources}" PARENT_SCOPE)
endfunction()

# Native headers define the storage and the compiler computes alias offsets.
function(gen4_sound_storage target output kind)
    set(headers nnsys/snd_internal nnsys/snd_arc_internal nnsys/snd_arc_strm_internal
        nnsys/g2d_internal nnsys/g2d_renderer_internal nnsys/g3d_render_internal
        nnsys/g3d_util_internal nnsys/g3d_anm_mat_internal
        vct/vct_decoder_internal vct/vct_ssp_internal vct/vct_session)
    list(TRANSFORM headers PREPEND "${gen4_middleware_root}/lib/include/")
    list(TRANSFORM headers APPEND ".h")
    foreach(member nnsys_g3d_snd_bss nnsys_snd_arc_strm_bss nnsys_g2d_bss vct_bss vct_control_bss)
        set(source "${output}/lib/asm/${member}.c")
        gen4_source_job(sdk "" ${kind} "${gen4_middleware_root}/lib/asm/${member}.s" "${source}" ${headers} "${gen4_middleware_root}/main.lsf")
        target_sources(${target} PRIVATE "${source}")
    endforeach()
endfunction()

function(gen4_middleware_source relative output)
    set(extra)
    if(relative STREQUAL "lib/NitroSDK/src/dgt_hash.c")
        list(APPEND extra "${gen4_middleware_root}/lib/asm/nitro_sdk_data.s")
    endif()
    gen4_source_job(sdk "" middleware "${gen4_middleware_root}/${relative}" "${output}" ${extra})
endfunction()

function(gen4_generate_source catalogue kind input output)
    gen4_source_job(sdk "${catalogue}" "${kind}" "${input}" "${output}")
endfunction()

function(ntr_generate kind input output)
    gen4_generate_source("${gen4_sdk_rules}" "${kind}" "${input}" "${output}")
endfunction()

function(gen4_shader_header output)
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_source_rules}" --shaders "${output}" ${ARGN}
        DEPENDS ${gen4_source_tools} ${ARGN} VERBATIM)
endfunction()

function(ntr_library target)
    add_library(${target} STATIC ${ARGN})
    target_link_libraries(${target} PUBLIC nitro_config native_host)
    target_compile_options(${target} PRIVATE -include "${ntr_source}/include/pch/nitro_pch.h")
    add_dependencies(${target} fx_constants)
    set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${PROJECT_BINARY_DIR}/libntr")
endfunction()

function(ntr_component_sources component result)
    set(directory "${ntr_source}/libraries/${component}/src")
    set(manifest_path "${directory}/meson.build")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest_path}")
    file(READ "${manifest_path}" manifest)
    string(REGEX MATCH "lib${component}_srcs = files\\(([^)]*)\\)" declaration "${manifest}")
    if(NOT declaration)
        message(FATAL_ERROR "Source manifest changed for ${component}; inspect the pinned revision")
    endif()
    string(REGEX MATCH "if\\(sdk_version_major == 4\\)[ \t\r\n]*lib${component}_srcs \\+= files\\(([^)]*)\\)" additions "${manifest}")
    string(APPEND declaration "${additions}")
    string(REGEX MATCHALL "'[^']+\\.c'" names "${declaration}")
    set(sources)
    foreach(name IN LISTS names)
        string(REPLACE "'" "" name "${name}")
        list(APPEND sources "${directory}/${name}")
    endforeach()
    set(${result} "${sources}" PARENT_SCOPE)
endfunction()

# Replace a declared member at its original link position on both hosts.
function(gen4_replace_member members input output)
    list(FIND ${members} "${input}" index)
    if(index EQUAL -1 OR "${output}" IN_LIST ${members})
        message(FATAL_ERROR "Invalid source replacement: ${input} -> ${output}")
    endif()
    list(REMOVE_AT ${members} ${index})
    if("${input}" IN_LIST ${members})
        message(FATAL_ERROR "Duplicate original source: ${input}")
    endif()
    list(INSERT ${members} ${index} "${output}")
    set(${members} "${${members}}" PARENT_SCOPE)
endfunction()

function(ntr_adapt kind source_name)
    set(input "${directory}/src/${source_name}")
    set(output "${native_sdk}/${source_name}")
    gen4_replace_member(sources "${input}" "${output}")
    ntr_generate("${kind}" "${input}" "${output}")
    set(sources "${sources}" PARENT_SCOPE)
endfunction()

function(gen4_sdk_libraries overlay_mode)
    set(msl_fp_original "${gen4_middleware_root}/lib/MSL_C/src/msl_fp_runtime.c")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${msl_fp_original}")
    file(SHA256 "${msl_fp_original}" msl_fp_digest)
    if(NOT msl_fp_digest STREQUAL "4772579d74e6406a595ce01ebbbcc45b1f64bf7b7b79833b16b509f591c1dcaa")
        message(FATAL_ERROR "Original MSL arithmetic runtime changed; revalidate native ABI bridges")
    endif()

    if(NOT overlay_mode)
        set(overlay_mode fs-overlay)
    endif()
    add_library(nitro_sdk INTERFACE)
    foreach(component os mi pxi ctrdg spi std card cp fx fs math dgt rtc gx snd)
        set(directory "${ntr_source}/libraries/${component}")
        ntr_component_sources(${component} sources)

        if(component STREQUAL "fx")
            # Match the ARM constructors, which write all twelve coefficients
            # even when a model reuses temporary matrices on the stack.
            ntr_adapt(fx-mtx43 fx_mtx43.c)
        elseif(component STREQUAL "fs")
            ntr_adapt("${overlay_mode}" fs_overlay.c)
            ntr_adapt(fs-rom fs_rom.c)
        elseif(component STREQUAL "gx")
            ntr_adapt(g3x g3x.c)
            ntr_adapt(bg-char-address gx_bgcnt.c)
            ntr_adapt(palette-transport gx_load2d.c)
        elseif(component STREQUAL "snd")
            list(APPEND sources "${directory}/src/snd_native_storage.c")
        elseif(component STREQUAL "math")
            list(APPEND sources "${gen4_common}/runtime/native_math.c")
        elseif(component STREQUAL "mi")
            ntr_adapt(mi-memory mi_memory.c)
            list(APPEND sources "${gen4_common}/runtime/mi.c")
        elseif(component STREQUAL "std")
            ntr_adapt(std-sprintf std_sprintf.c)
        endif()

        ntr_library(ntr_${component} ${sources})
        target_include_directories(ntr_${component} PRIVATE "${directory}/include" "${directory}/src")
        target_link_libraries(nitro_sdk INTERFACE ntr_${component})
    endforeach()

    # Both original SDK routines have a single owner across ports and platforms.
    gen4_middleware_source(lib/NitroSDK/src/dgt_hash.c "${native_sdk}/dgt_hash1.c")
    target_sources(ntr_dgt PRIVATE "${native_sdk}/dgt_hash1.c")
    target_include_directories(ntr_dgt PRIVATE "${gen4_middleware_root}/include/library")
    gen4_middleware_source(lib/NitroSDK/src/mi/mi_memory.c "${native_sdk}/mi_clear_fast.c")
    target_sources(ntr_mi PRIVATE "${native_sdk}/mi_clear_fast.c")
endfunction()

# Keep simulator membership and generated source rules identical for both hosts.
function(gen4_simulation game native_sdk)
    set(sim_root "${ntr_source}/libraries/sim")
    set(sim7_root "${ntr_source}/libraries/sim7")
    set(sim_root "${sim_root}" PARENT_SCOPE)
    string(TOUPPER "${game}" prefix)
    set(mode "${prefix}_AUDIO_RENDERER")
    set(${mode} original CACHE STRING "Audio renderer: original or enhanced")
    set_property(CACHE ${mode} PROPERTY STRINGS original enhanced)
    set(audio "${native_sdk}/gen4_mixer.cpp")
    ntr_generate(sim-audio "${sim_root}/src/sim_audio.cpp" "${audio}")
    if(${mode} STREQUAL "enhanced")
        set_source_files_properties("${audio}" PROPERTIES
            COMPILE_DEFINITIONS GEN4_AUDIO_ENHANCED COMPILE_OPTIONS "-O2")
    elseif(NOT ${mode} STREQUAL "original")
        message(FATAL_ERROR "${mode} must be original or enhanced")
    endif()
    message(STATUS "Audio renderer: ${${mode}}")

    ntr_generate(g3-math "${sim_root}/src/native/g3_math.c" "${native_sdk}/g3_math.c")
    ntr_generate(g3-state "${sim_root}/src/native/g3_state.cpp" "${native_sdk}/g3_state.cpp")
    ntr_generate(sim-frame "${sim_root}/src/native/sim_frame.cpp" "${native_sdk}/sim_frame.cpp")
    ntr_generate(g2-frame "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_frame.cpp")
    ntr_generate(palette-decoder "${sim_root}/src/sim_g2.cpp" "${native_sdk}/sim_g2.cpp")

    set(services "${gen4_common}/audio/native_audio.cpp" "${gen4_common}/runtime/arm7.c"
        "${gen4_common}/firmware/nvram.c")
    if(WIN32)
        list(REVERSE services)
        list(PREPEND services "${gen4_common}/graphics/lighting_capture.cpp")
    endif()
    ntr_library(ntr_sim_state
        "${sim_root}/src/sim_vars.c"
        "${sim_root}/src/sim_assert.c"
        "${sim_root}/src/queue.c"
        "${native_sdk}/g3_math.c"
        "${native_sdk}/g3_state.cpp"
        "${sim_root}/src/native/g3_commands.cpp"
        "${native_sdk}/sim_frame.cpp"
        "${native_sdk}/g2_frame.cpp"
        "${native_sdk}/sim_g2.cpp"
        "${audio}"
        "${sim_root}/src/blip-buf/blip_buf.c"
        "${sim_root}/src/sim_g3_CommandProcessor.cpp"
        "${sim7_root}/src/snd/snd_channel.c"
        "${sim7_root}/src/snd/snd_seq.c"
        "${sim7_root}/src/snd/snd_exchannel.c"
        ${services})
    target_include_directories(ntr_sim_state PRIVATE
        "${sim7_root}/include" "${sim_root}/include" "${sim_root}/src/native"
        "${sim_root}/src" "${gen4_common}/audio" "${gen4_common}/graphics")
    target_compile_features(ntr_sim_state PRIVATE cxx_std_17)
    if(WIN32)
        target_link_libraries(ntr_sim_state PUBLIC ntr_windows_desktop)
        target_link_libraries(nitro_sdk INTERFACE ntr_sim_state ntr_vulkan_ds)
    else()
        target_sources(ntr_sim_state PRIVATE "${gen4_common}/wireless/radio.c")
        ntr_generate(g2-reference "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_reference.cpp")
        set_source_files_properties("${native_sdk}/g2_frame.cpp" "${native_sdk}/sim_g2.cpp"
            PROPERTIES COMPILE_OPTIONS "-O2")
        target_link_libraries(ntr_sim_state PUBLIC hg_g3_metal)
        target_link_libraries(nitro_sdk INTERFACE ntr_sim_state)
    endif()
endfunction()

function(gen4_sdk_abi target scope)
    if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(ARM64|arm64|aarch64)$")
        set(cpu SDK_AARCH64)
    else()
        set(cpu SDK_X86)
    endif()
    if(WIN32)
        set(platform SDK_BUILD_WIN64)
    else()
        set(platform SDK_BUILD_MACOS)
    endif()
    target_compile_definitions(${target} ${scope} SDK_PORT ${cpu} ${platform} SDK_64BIT)
endfunction()

# This program always runs on the build host, including cross builds.
function(gen4_fx_constants output)
    set(tool "${gen4_middleware_root}/tools/gen_fx_consts")
    add_executable(gen_fx_consts "${tool}/main.c" "${tool}/fx_data.c" "${tool}/fx_encode.c")
    target_compile_definitions(gen_fx_consts PRIVATE SOURCE_DIR="${ntr_source}/gen/nitro/fx")
    if(WIN32)
        # Read UCRT declarations before stdnoreturn.h defines its macro.
        target_compile_options(gen_fx_consts PRIVATE -include stdlib.h)
        target_compile_definitions(gen_fx_consts PRIVATE strtok_r=strtok_s)
    endif()
    if(UNIX AND NOT APPLE)
        target_link_libraries(gen_fx_consts PRIVATE m)
    endif()

    set(header "${output}/include/nitro/fx/fx_const.h")
    add_custom_command(OUTPUT "${header}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${output}/include/nitro/fx"
        # The generator derives the header guard from this relative name.
        COMMAND $<TARGET_FILE:gen_fx_consts> include/nitro/fx/fx_const.h
        DEPENDS gen_fx_consts "${ntr_source}/gen/nitro/fx/fx_const.csv"
        WORKING_DIRECTORY "${output}" VERBATIM)
    add_custom_target(fx_constants DEPENDS "${header}")
endfunction()

function(gen4_sdk_config output)
    if(NOT WIN32)
        gen4_fx_constants("${output}")
    endif()
    add_library(nitro_config INTERFACE)
    target_compile_features(nitro_config INTERFACE c_std_11)
    gen4_sdk_abi(nitro_config INTERFACE)
    target_compile_definitions(nitro_config INTERFACE
        SDK_NATIVE_G3 SDK_VERSION_MAJOR=4
        BUGFIX_SPRITE_ANIM_SIZE HG_LIBNTR_REVISION="${LIBNTR_COMMIT}"
        SDK_CW_FORCE_EXPORT_SUPPORT SDK_TS SDK_4M SDK_FINALROM NNS_FINALROM _NITRO)
    target_compile_options(nitro_config INTERFACE -fno-common)
    target_include_directories(nitro_config INTERFACE "${ntr_source}/include"
        "${output}/include" "${gen4_common}/firmware"
        "${gen4_common}" "${gen4_common}/runtime" "${gen4_common}/wireless"
        "${gen4_common}/graphics" "${gen4_common}/overlays")

    add_dependencies(nitro_config fx_constants)
endfunction()

function(gen4_windows_sdk)
    gen4_sdk_config("${GEN4_GENERATED}")
    target_compile_options(nitro_config INTERFACE -ffunction-sections -fdata-sections)
    set(native_sdk "${GEN4_GENERATED}/sdk")
    gen4_sdk_libraries(fs-overlay)
endfunction()

# Both ports build the SDK from the same revision and source manifests.
option(GEN4_TRACE_BUILD "Record individual native build rule durations" OFF)
if(APPLE AND GEN4_TRACE_BUILD)
    foreach(kind COMPILE LINK CUSTOM)
        string(TOLOWER "${kind}" trace_kind)
        set_property(GLOBAL PROPERTY RULE_LAUNCH_${kind}
            "\"${Python3_EXECUTABLE}\" -B \"${gen4_root}/gen4/build/trace_build.py\" ${trace_kind}")
    endforeach()
endif()

function(gen4_macos_sdk game title)
    cmake_parse_arguments(sdk "" "OVERLAY_MODE;SOURCE_AUDIT" "" ${ARGN})
    add_custom_target(source_audit
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_source_rules}"
            --audit "${game_source}" --output "${PROJECT_BINARY_DIR}/logs/source-audit.json"
        VERBATIM)

    if(sdk_SOURCE_AUDIT)
        add_custom_target(gen4_source_audit
            COMMAND "${Python3_EXECUTABLE}" -B "${sdk_SOURCE_AUDIT}"
                --audit --root "${game_source}" --output "${PROJECT_BINARY_DIR}/source-audit.json"
            VERBATIM)
    else()
        add_custom_target(gen4_source_audit DEPENDS source_audit)
    endif()

    set(native_sdk "${PROJECT_BINARY_DIR}/native-sdk")
    string(TOUPPER "${game}" layout)
    gen4_sdk_config("${PROJECT_BINARY_DIR}")

    find_library(COREFOUNDATION CoreFoundation REQUIRED)
    add_library(native_host STATIC "${gen4_common}/runtime/host.cpp"
        "${gen4_common}/runtime/image_file.c"
        "${gen4_common}/cartridge/cartridge.c" "${gen4_common}/wireless/mb_native.c")
    target_compile_features(native_host PRIVATE cxx_std_17)
    target_compile_definitions(native_host PRIVATE HG_CARTRIDGE_${layout})
    target_include_directories(native_host PUBLIC "${ntr_source}/include"
        PRIVATE "${gen4_common}/runtime")
    target_link_libraries(native_host PUBLIC "${COREFOUNDATION}")
    gen4_sdk_libraries("${sdk_OVERLAY_MODE}")
    target_link_options(nitro_sdk INTERFACE -Wl,-dead_strip)

    find_library(METAL Metal REQUIRED)
    find_library(FOUNDATION Foundation REQUIRED)
    set(metal_source "${gen4_common}/graphics/metal")
    add_library(hg_metal_raster OBJECT "${metal_source}/metal_raster.mm")
    target_include_directories(hg_metal_raster PUBLIC "${gen4_common}/graphics" "${ntr_source}/include")
    target_compile_features(hg_metal_raster PRIVATE cxx_std_17)
    target_compile_options(hg_metal_raster PRIVATE -fobjc-arc)
    target_link_libraries(hg_metal_raster PUBLIC "${METAL}" "${FOUNDATION}")

    set(shader "${metal_source}/ds_graphics.metal")
    set(shaders "${gen4_common}/graphics/g2.glsl" "${gen4_common}/graphics/g3.glsl")
    set(metal_dir "${PROJECT_BINARY_DIR}/native")
    add_custom_command(OUTPUT "${metal_dir}/ds_graphics.metallib"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${metal_dir}"
        COMMAND xcrun -sdk macosx metal -std=metal3.1 -fno-fast-math
            "-fmodules-cache-path=${metal_dir}/module-cache"
            -c "${shader}" -o "${metal_dir}/ds_graphics.air"
        COMMAND xcrun -sdk macosx metallib "${metal_dir}/ds_graphics.air"
            -o "${metal_dir}/ds_graphics.metallib"
        DEPENDS "${shader}" ${shaders}
        BYPRODUCTS "${metal_dir}/ds_graphics.air"
        VERBATIM)
    add_custom_target(ds_graphics ALL DEPENDS "${metal_dir}/ds_graphics.metallib")

    find_library(APPKIT AppKit REQUIRED)
    find_library(QUARTZCORE QuartzCore REQUIRED)
    find_library(AUDIOTOOLBOX AudioToolbox REQUIRED)
    find_library(GAMECONTROLLER GameController REQUIRED)
    # Embed the same icon Finder uses so a direct launch also has a Dock icon.
    add_executable(gen4_iconset "${gen4_root}/gen4/build/macos_icon.mm")
    target_compile_options(gen4_iconset PRIVATE -fobjc-arc)
    target_link_libraries(gen4_iconset PRIVATE "${APPKIT}")
    set(banner "${game_source}/${game}.us/icon.png")
    set(icons "${PROJECT_BINARY_DIR}/desktop")
    add_custom_command(OUTPUT "${icons}/Game.icns" "${icons}/GameIcon.inc"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${icons}/Game.iconset"
        COMMAND gen4_iconset "${banner}" "${icons}/Game.iconset"
        COMMAND /usr/bin/iconutil -c icns "${icons}/Game.iconset" -o "${icons}/Game.icns"
        COMMAND /usr/bin/xxd -i -n gameIcon "${icons}/Game.icns" "${icons}/GameIcon.inc"
        DEPENDS gen4_iconset "${banner}" VERBATIM)
    add_library(hg_desktop STATIC "${gen4_common}/runtime/macos/desktop.mm" "${icons}/GameIcon.inc")
    target_include_directories(hg_desktop PRIVATE "${icons}")
    target_include_directories(hg_desktop PRIVATE "${gen4_common}/runtime/macos" "${gen4_common}/runtime")
    target_compile_features(hg_desktop PRIVATE cxx_std_17)
    target_compile_options(hg_desktop PRIVATE -fobjc-arc)
    target_include_directories(hg_desktop PUBLIC "${ntr_source}/include")
    target_compile_definitions(hg_desktop PRIVATE GAME_TITLE="${title}")
    target_link_libraries(hg_desktop PUBLIC native_host "${APPKIT}" "${QUARTZCORE}"
        "${AUDIOTOOLBOX}" "${GAMECONTROLLER}" "${METAL}")

    # Runtime Metal compilation has no filesystem include paths.
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${shader}" ${shaders})
    file(READ "${shader}" source)
    foreach(path IN LISTS shaders)
        get_filename_component(name "${path}" NAME)
        file(READ "${path}" code)
        string(REPLACE "#include \"../${name}\"" "${code}" source "${source}")
    endforeach()
    file(CONFIGURE OUTPUT "${metal_dir}/hg_ds_graphics_shader.h" CONTENT [=[
#pragma once
static const char shader[] = R"HG_METAL(
@source@
)HG_METAL";
]=] @ONLY)
    set(metal_library_header "${metal_dir}/hg_ds_graphics_library.h")
    gen4_shader_header("${metal_library_header}" "${metal_dir}/ds_graphics.metallib")
    target_sources(hg_metal_raster PRIVATE "${metal_library_header}")
    target_include_directories(hg_metal_raster PRIVATE "${metal_dir}")
    add_library(hg_g3_metal STATIC "${metal_source}/g3_metal.mm"
        "${gen4_common}/graphics/lighting_capture.cpp" $<TARGET_OBJECTS:hg_metal_raster>)
    target_include_directories(hg_g3_metal PUBLIC "${metal_source}" "${ntr_source}/include"
        PRIVATE "${gen4_common}/runtime/macos" "${gen4_common}/runtime" "${metal_dir}")
    target_compile_features(hg_g3_metal PRIVATE cxx_std_17)
    target_compile_options(hg_g3_metal PRIVATE $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>)
    target_link_libraries(hg_g3_metal PUBLIC hg_desktop "${METAL}" "${FOUNDATION}")

    gen4_simulation("${game}" "${native_sdk}")

    add_executable(graphics_replay "${metal_source}/graphics_replay.cpp")
    target_link_libraries(graphics_replay PRIVATE nitro_sdk)
    target_compile_features(graphics_replay PRIVATE cxx_std_17)

    set(FOUNDATION "${FOUNDATION}" PARENT_SCOPE)
    set(sim_root "${sim_root}" PARENT_SCOPE)
    set(native_sdk "${native_sdk}" PARENT_SCOPE)
endfunction()

include("${gen4_common}/overlays/overlays.cmake")

if(APPLE AND NOT GEN4_STAGE)
    if(NOT CMAKE_HOST_SYSTEM_PROCESSOR STREQUAL "arm64")
        message(FATAL_ERROR "Use native Apple Silicon")
    endif()
    if(NOT (CMAKE_C_COMPILER_ID STREQUAL "AppleClang" AND CMAKE_CXX_COMPILER_ID STREQUAL "AppleClang") AND
       NOT (CMAKE_C_COMPILER_ID STREQUAL "Clang" AND CMAKE_CXX_COMPILER_ID STREQUAL "Clang" AND
            CMAKE_C_COMPILER_VERSION VERSION_GREATER_EQUAL 23 AND CMAKE_C_COMPILER_VERSION VERSION_LESS 24 AND
            CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 23 AND CMAKE_CXX_COMPILER_VERSION VERSION_LESS 24))
        message(FATAL_ERROR "Use a matching Apple Clang or LLVM 23 C/C++ compiler pair")
    endif()
    set(CMAKE_OSX_ARCHITECTURES arm64)
    set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
    set(CMAKE_AR /usr/bin/ar CACHE FILEPATH "Native Darwin archiver" FORCE)
    set(CMAKE_RANLIB /usr/bin/ranlib CACHE FILEPATH "Native Darwin archive indexer" FORCE)
    set(CMAKE_AR /usr/bin/ar)
    set(CMAKE_RANLIB /usr/bin/ranlib)
    foreach(language C CXX OBJCXX)
        set(CMAKE_${language}_ARCHIVE_CREATE "<CMAKE_AR> qcs <TARGET> <LINK_FLAGS> <OBJECTS>")
        set(CMAKE_${language}_ARCHIVE_APPEND "<CMAKE_AR> qs <TARGET> <LINK_FLAGS> <OBJECTS>")
        set(CMAKE_${language}_ARCHIVE_FINISH "")
    endforeach()
    execute_process(COMMAND xcrun --find clang++ OUTPUT_VARIABLE platform_cxx
        OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
    set(CMAKE_OBJCXX_COMPILER "${platform_cxx}" CACHE FILEPATH "Platform Objective-C++ compiler" FORCE)
    enable_language(OBJCXX ASM)

    find_package(Git REQUIRED)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)

    get_filename_component(selected_game "${PROJECT_SOURCE_DIR}" NAME)
    execute_process(COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_root}/gen4/build/dependencies.py" "${selected_game}"
        COMMAND_ERROR_IS_FATAL ANY)
endif()
