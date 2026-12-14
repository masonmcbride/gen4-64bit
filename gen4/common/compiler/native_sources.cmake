include_guard(DIRECTORY)
get_filename_component(gen4_common "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)
get_filename_component(gen4_root "${gen4_common}/../.." ABSOLUTE)
set(gen4_upstream "${gen4_root}/upstream")
set(gen4_tests "${gen4_root}/gen4/tests")

# Both ports use the matching SDK and wireless code from this upstream checkout.
set(gen4_middleware_root "${gen4_upstream}/pokeheartgold")
set(gen4_middleware_tools
    "${gen4_common}/compiler/middleware.py"
    "${gen4_common}/compiler/data/middleware.json"
    "${gen4_common}/compiler/source_rules.py")
set(gen4_assembly_script "${gen4_common}/compiler/assembly.py")

set(gen4_lock "${gen4_root}/gen4/build/sources.lock.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${gen4_lock}")
file(READ "${gen4_lock}" gen4_pins)
string(JSON LIBNTR_COMMIT GET "${gen4_pins}" repositories upstream/libntr revision)
string(JSON HEARTGOLD_COMMIT GET "${gen4_pins}" repositories upstream/pokeheartgold revision)
string(JSON PLATINUM_COMMIT GET "${gen4_pins}" repositories upstream/pokeplatinum revision)

function(gen4_guest_compiler)
    if(NOT LLVM_FOUND)
        find_package(LLVM REQUIRED CONFIG)
    endif()
    if(NOT LLVM_VERSION_MAJOR EQUAL 23)
        message(FATAL_ERROR "Use the reference LLVM 23 compiler libraries")
    endif()
    set(rules "${gen4_common}/guest32/rules.json")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${rules}")
    file(READ "${rules}" catalogue)
    string(JSON GUEST32_RULE_CATALOG GET "${catalogue}")
    file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/rules_catalog.h" CONTENT
        "static constexpr const char *Guest32Rules = R\"G32RULES(@GUEST32_RULE_CATALOG@)G32RULES\";\n" @ONLY)
    add_executable(guest32-lower "${gen4_common}/guest32/lower.cpp")
    set_property(TARGET guest32-lower PROPERTY GEN4_LLVM_TOOLS_DIR "${LLVM_TOOLS_BINARY_DIR}")
    target_compile_features(guest32-lower PRIVATE cxx_std_17)
    if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
        target_compile_options(guest32-lower PRIVATE -O2)
    endif()
    target_include_directories(guest32-lower PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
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
endfunction()

function(gen4_dwc_storage source kind output)
    set(adapter "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/source_rules.py")
    set(dwc "${source}/lib/NitroDWC/asm")
    file(GLOB tables CONFIGURE_DEPENDS "${dwc}/wifi_setup_*_bss.s")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --storage "${kind}" "${source}" "${output}"
        DEPENDS "${adapter}" "${dwc}/dwc_lib_bss.s" "${dwc}/dwc_lib_rodata.s"
            "${source}/asm/wifi_setup_data.s" ${tables} VERBATIM)
endfunction()

function(gen4_network target game)
    target_include_directories(${target} PUBLIC "${gen4_common}/wireless")
    target_sources(${target} PRIVATE "${gen4_common}/wireless/network.c")
    if(game STREQUAL "platinum")
        target_compile_definitions(${target} PUBLIC
            HG_WFC_BACKEND_ENV="PLATINUM_WFC_BACKEND" HG_WFC_DECIMAL_IPV4)
    endif()
    if(APPLE)
        find_library(SECURITY Security REQUIRED)
        find_library(FOUNDATION Foundation REQUIRED)
        target_sources(${target} PRIVATE "${gen4_common}/wireless/macos/native_network.c"
            "${gen4_common}/wireless/macos/native_http.mm")
        set_source_files_properties("${gen4_common}/wireless/macos/native_http.mm"
            PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
        target_link_libraries(${target} PUBLIC "${FOUNDATION}" "${SECURITY}")
    endif()
endfunction()

function(gen4_wireless target)
    set(wm "${gen4_middleware_root}/lib/NitroSDK/src")
    target_sources(${target} PRIVATE
        "${ntr_source}/libraries/wm/src/wm_core_compat.c"
        "${wm}/wm_requests.c"
        "${wm}/wm_data_sharing.c"
        "${wm}/wm_settings.c"
        "${gen4_common}/wireless/wm_storage.c"
        "${gen4_common}/wireless/wvr.c")
endfunction()

function(gen4_middleware_source relative output)
    set(inputs "${gen4_middleware_root}/${relative}")
    if(relative STREQUAL "lib/NitroSDK/src/dgt_hash.c")
        list(APPEND inputs "${gen4_middleware_root}/lib/asm/nitro_sdk_data.s")
    endif()
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${gen4_common}/compiler/middleware.py"
            "${gen4_middleware_root}" "${relative}" "${output}"
        DEPENDS ${gen4_middleware_tools} ${inputs} VERBATIM)
endfunction()

function(gen4_sdk_providers out)
    gen4_middleware_source(lib/NitroSDK/src/dgt_hash.c "${out}/dgt_hash1.c")
    gen4_middleware_source(lib/NitroSDK/src/mi/mi_memory.c "${out}/mi_clear_fast.c")
    set(native_hash1 "${out}/dgt_hash1.c" PARENT_SCOPE)
    set(native_mi_clear "${out}/mi_clear_fast.c" PARENT_SCOPE)
endfunction()

function(gen4_generate_source catalogue kind input output)
    set(adapter "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/source_rules.py")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --catalogue "${catalogue}" --kind "${kind}"
            --input "${input}" --output "${output}"
        DEPENDS "${adapter}" "${catalogue}" "${input}"
        VERBATIM)
endfunction()

set(gen4_sdk_rules "${CMAKE_CURRENT_LIST_DIR}/data/sdk_patches.json")
function(ntr_generate kind input output)
    gen4_generate_source("${gen4_sdk_rules}" "${kind}" "${input}" "${output}")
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

function(ntr_adapt kind source_name)
    set(input "${directory}/src/${source_name}")
    set(output "${native_sdk}/${source_name}")
    list(FIND sources "${input}" index)
    if(index EQUAL -1)
        message(FATAL_ERROR "SDK source manifest no longer owns ${source_name}")
    endif()
    if(ARGC GREATER 2)
        gen4_generate_source("${ARGV2}" "${kind}" "${input}" "${output}")
    else()
        ntr_generate("${kind}" "${input}" "${output}")
    endif()
    list(REMOVE_AT sources ${index})
    list(INSERT sources ${index} "${output}")
    set(sources "${sources}" PARENT_SCOPE)
endfunction()

function(gen4_sdk_libraries)
    cmake_parse_arguments(sdk "" "OVERLAY_RULES" "" ${ARGN})
    add_library(nitro_sdk INTERFACE)
    foreach(component os mi pxi ctrdg spi std card cp fx fs math dgt rtc gx snd)
        set(directory "${ntr_source}/libraries/${component}")
        ntr_component_sources(${component} sources)

        if(component STREQUAL "fs")
            ntr_adapt(fs-overlay fs_overlay.c ${sdk_OVERLAY_RULES})
            ntr_adapt(fs-rom fs_rom.c)
        elseif(component STREQUAL "gx")
            ntr_adapt(g3x g3x.c)
            ntr_adapt(bg-char-address gx_bgcnt.c)
            ntr_adapt(palette-transport gx_load2d.c)
        elseif(component STREQUAL "snd")
            list(APPEND sources "${directory}/src/snd_native_storage.c")
        elseif(component STREQUAL "mi")
            list(APPEND sources "${gen4_common}/runtime/mi.c")
        elseif(component STREQUAL "std")
            ntr_adapt(std-sprintf std_sprintf.c)
        endif()

        ntr_library(ntr_${component} ${sources})
        target_include_directories(ntr_${component} PRIVATE "${directory}/include" "${directory}/src")
        target_link_libraries(nitro_sdk INTERFACE ntr_${component})
    endforeach()
endfunction()

function(gen4_simulation_sources)
    ntr_generate(g3-math "${sim_root}/src/native/g3_math.c" "${native_sdk}/g3_math.c")
    ntr_generate(g3-state "${sim_root}/src/native/g3_state.cpp" "${native_sdk}/g3_state.cpp")
    ntr_generate(sim-frame "${sim_root}/src/native/sim_frame.cpp" "${native_sdk}/sim_frame.cpp")
    ntr_generate(g2-frame "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_frame.cpp")
    ntr_generate(palette-decoder "${sim_root}/src/sim_g2.cpp" "${native_sdk}/sim_g2.cpp")
endfunction()

function(ntr_fx_constants)
    set(tool "${gen4_middleware_root}/tools/gen_fx_consts")
    add_executable(gen_fx_consts "${tool}/main.c" "${tool}/fx_data.c" "${tool}/fx_encode.c")
    target_compile_definitions(gen_fx_consts PRIVATE SOURCE_DIR="${ntr_source}/gen/nitro/fx")
    set(header "${PROJECT_BINARY_DIR}/include/nitro/fx/fx_const.h")
    add_custom_command(OUTPUT "${header}"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${PROJECT_BINARY_DIR}/include/nitro/fx"
        # The generator derives the header guard from this relative name.
        COMMAND $<TARGET_FILE:gen_fx_consts> include/nitro/fx/fx_const.h
        DEPENDS gen_fx_consts "${ntr_source}/gen/nitro/fx/fx_const.csv"
        WORKING_DIRECTORY "${PROJECT_BINARY_DIR}"
        VERBATIM)
    add_custom_target(fx_constants DEPENDS "${header}")
endfunction()


# Both ports build the SDK from the same revision and source manifests.
function(gen4_macos_sdk game audio)
    add_custom_target(source_audit
        COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/source_rules.py"
            --audit "${game_source}" --output "${PROJECT_BINARY_DIR}/logs/source-audit.json"
        VERBATIM)

    set(native_sdk "${PROJECT_BINARY_DIR}/native-sdk")
    string(TOUPPER "${game}" layout)
    add_library(nitro_config INTERFACE)
    target_compile_features(nitro_config INTERFACE c_std_11)
    target_compile_definitions(nitro_config INTERFACE
        SDK_PORT SDK_AARCH64 SDK_BUILD_MACOS SDK_64BIT SDK_NATIVE_G3 SDK_VERSION_MAJOR=4
        BUGFIX_SPRITE_ANIM_SIZE HG_LIBNTR_REVISION="${LIBNTR_COMMIT}"
        SDK_CW_FORCE_EXPORT_SUPPORT SDK_TS SDK_4M SDK_FINALROM NNS_FINALROM _NITRO)
    target_compile_options(nitro_config INTERFACE -fno-common)
    target_include_directories(nitro_config INTERFACE "${ntr_source}/include"
        "${PROJECT_BINARY_DIR}/include" "${gen4_common}/firmware"
        "${gen4_common}" "${gen4_common}/runtime" "${gen4_common}/wireless"
        "${gen4_common}/graphics" "${gen4_common}/overlays")

    ntr_fx_constants()
    add_dependencies(nitro_config fx_constants)

    find_library(COREFOUNDATION CoreFoundation REQUIRED)
    add_library(native_host STATIC "${gen4_common}/runtime/macos/os.c"
        "${gen4_common}/cartridge/cartridge.c")
    target_compile_definitions(native_host PRIVATE HG_CARTRIDGE_${layout})
    target_include_directories(native_host PUBLIC "${ntr_source}/include" "${gen4_common}/cartridge"
        PRIVATE "${gen4_common}/runtime")
    target_link_libraries(native_host PUBLIC "${COREFOUNDATION}")
    gen4_sdk_libraries(${ARGN})
    target_link_options(nitro_sdk INTERFACE -Wl,-dead_strip)

    find_library(METAL Metal REQUIRED)
    find_library(FOUNDATION Foundation REQUIRED)
    set(metal_source "${gen4_common}/graphics/metal")
    add_library(hg_metal_raster STATIC "${metal_source}/metal_raster.mm")
    target_include_directories(hg_metal_raster PUBLIC "${metal_source}")
    target_compile_features(hg_metal_raster PRIVATE cxx_std_17)
    target_compile_options(hg_metal_raster PRIVATE -fobjc-arc)
    target_link_libraries(hg_metal_raster PUBLIC "${METAL}" "${FOUNDATION}")

    set(shader "${metal_source}/ds_graphics.metal")
    set(metal_dir "${PROJECT_BINARY_DIR}/native")
    add_custom_command(OUTPUT "${metal_dir}/ds_graphics.metallib"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${metal_dir}"
        COMMAND xcrun -sdk macosx metal -std=metal3.1 -fno-fast-math
            "-fmodules-cache-path=${metal_dir}/module-cache"
            -c "${shader}" -o "${metal_dir}/ds_graphics.air"
        COMMAND xcrun -sdk macosx metallib "${metal_dir}/ds_graphics.air"
            -o "${metal_dir}/ds_graphics.metallib"
        DEPENDS "${shader}"
        BYPRODUCTS "${metal_dir}/ds_graphics.air"
        VERBATIM)
    add_custom_target(ds_graphics ALL DEPENDS "${metal_dir}/ds_graphics.metallib")

    find_library(APPKIT AppKit REQUIRED)
    find_library(QUARTZCORE QuartzCore REQUIRED)
    find_library(AUDIOTOOLBOX AudioToolbox REQUIRED)
    find_library(GAMECONTROLLER GameController REQUIRED)
    add_library(hg_desktop STATIC "${gen4_common}/runtime/macos/desktop.mm")
    target_include_directories(hg_desktop PRIVATE "${gen4_common}/runtime/macos" "${gen4_common}/runtime")
    target_compile_features(hg_desktop PRIVATE cxx_std_17)
    target_compile_options(hg_desktop PRIVATE -fobjc-arc)
    target_include_directories(hg_desktop PUBLIC "${ntr_source}/include")
    target_link_libraries(hg_desktop PUBLIC "${APPKIT}" "${QUARTZCORE}"
        "${AUDIOTOOLBOX}" "${GAMECONTROLLER}" "${METAL}")

    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${shader}")
    file(READ "${shader}" HG_METAL_SHADER_SOURCE)
    configure_file("${metal_source}/shader.h.in" "${metal_dir}/hg_ds_graphics_shader.h" @ONLY)
    set(metal_library_header "${metal_dir}/hg_ds_graphics_library.h")
    ntr_generate(embed-metal "${metal_dir}/ds_graphics.metallib" "${metal_library_header}")
    add_library(hg_g3_metal STATIC "${metal_source}/g3_metal.mm"
        "${metal_source}/lighting_capture.cpp" "${metal_library_header}")
    target_include_directories(hg_g3_metal PUBLIC "${metal_source}" "${ntr_source}/include"
        PRIVATE "${gen4_common}/runtime/macos" "${gen4_common}/runtime" "${metal_dir}")
    target_compile_features(hg_g3_metal PRIVATE cxx_std_17)
    target_compile_options(hg_g3_metal PRIVATE $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>)
    target_link_libraries(hg_g3_metal PUBLIC hg_desktop "${METAL}" "${FOUNDATION}")

    set(sim_root "${ntr_source}/libraries/sim")
    set(sim7_root "${ntr_source}/libraries/sim7")
    set(native_sdk "${PROJECT_BINARY_DIR}/native-sdk")
    gen4_simulation_sources()
    ntr_generate(g2-reference "${sim_root}/src/native/g2_frame.cpp" "${native_sdk}/g2_reference.cpp")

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
        "${gen4_common}/audio/native_audio.cpp"
        "${gen4_common}/audio/pxi.c"
        "${gen4_common}/firmware/nvram.c")
    target_include_directories(ntr_sim_state PRIVATE
        "${sim7_root}/include" "${sim_root}/include" "${sim_root}/src/native"
        "${sim_root}/src" "${gen4_common}/audio" "${metal_source}")
    target_compile_features(ntr_sim_state PRIVATE cxx_std_17)
    set_source_files_properties("${native_sdk}/g2_frame.cpp" "${native_sdk}/sim_g2.cpp"
        PROPERTIES COMPILE_OPTIONS "-O2")
    target_link_libraries(ntr_sim_state PUBLIC hg_g3_metal)
    target_link_libraries(nitro_sdk INTERFACE ntr_sim_state)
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
    enable_language(OBJCXX)

    find_package(Git REQUIRED)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)

    execute_process(COMMAND "${Python3_EXECUTABLE}" -B
        "${gen4_root}/gen4/build/dependencies.py"
        COMMAND_ERROR_IS_FATAL ANY)
endif()
