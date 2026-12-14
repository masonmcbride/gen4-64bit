cmake_minimum_required(VERSION 3.30)
project(gen4_platinum LANGUAGES C CXX)
set(gen4_entry "${PROJECT_SOURCE_DIR}/../common/runtime/start_game.c")
set_source_files_properties("${gen4_entry}" PROPERTIES COMPILE_DEFINITIONS GEN4_PLATINUM)

if(WIN32)
    include("${GEN4_ROOT}/gen4/build/cmake/CMakeLists.txt")
    set(game_source "${GEN4_ROOT}/upstream/pokeplatinum")
    set(game_compile_dir "${GEN4_GENERATED}/engine")
    set(sdk_headers "${GEN4_GENERATED}/include")
    set(pe_sections "${gen4_common}/overlays/windows/overlay_sections.h")
    find_program(llvm_readelf llvm-readelf REQUIRED)
    get_filename_component(game_llvm_tools "${llvm_readelf}" DIRECTORY)
else()
    # One editable DS checkout supplies both the matching and native builds.
    set(PLATINUM_SOURCE "${PROJECT_SOURCE_DIR}/../../upstream/pokeplatinum" CACHE PATH
        "Shared Platinum decompilation checkout; never copied into upstream")

    include("${PROJECT_SOURCE_DIR}/../common/compiler/native_sources.cmake")
    include("${gen4_tests}/checks.cmake")
    file(REAL_PATH "${PLATINUM_SOURCE}" game_source)
    file(REAL_PATH "${PROJECT_SOURCE_DIR}/../../upstream/libntr" ntr_source)

    set(platinum_audio "${PROJECT_BINARY_DIR}/native-sdk/sim_audio.cpp")
    ntr_generate(sound-capture "${ntr_source}/libraries/sim/src/sim_audio.cpp" "${platinum_audio}")
    gen4_macos_sdk(platinum "${platinum_audio}")
    set_source_files_properties("${gen4_common}/audio/native_audio.cpp"
        PROPERTIES COMPILE_DEFINITIONS GEN4_AUDIO_CAPTURE)
    target_compile_definitions(hg_desktop PRIVATE GEN4_PLATINUM)
    target_link_libraries(hg_desktop PUBLIC native_host)

    add_library(overlay_native STATIC "${gen4_common}/overlays/overlay_native.c")
    target_include_directories(overlay_native PUBLIC "${ntr_source}/include" "${gen4_common}/runtime" "${gen4_common}/overlays")
    target_compile_features(overlay_native PUBLIC c_std_11)

    add_library(guest32 STATIC
        "${gen4_common}/guest32/guest32.c"
        "${gen4_common}/guest32/guest32_overlay.c")
    target_include_directories(guest32 PUBLIC "${gen4_common}" "${gen4_common}/runtime" "${PROJECT_SOURCE_DIR}")
    target_link_libraries(guest32 PUBLIC overlay_native)

    gen4_guest_compiler()
    set(game_compile_dir "${PROJECT_BINARY_DIR}/native-game")
    set(sdk_headers "${PROJECT_BINARY_DIR}/include")
    get_target_property(game_llvm_tools guest32-lower GEN4_LLVM_TOOLS_DIR)
endif()

set(platinum_rules "${PROJECT_SOURCE_DIR}/overlays/sources.json")
set(PLATINUM_DS_BUILD "${game_source}/build" CACHE PATH
    "Matching US Revision 1 Nintendo DS build for original generated headers")
if(NOT EXISTS "${PLATINUM_DS_BUILD}/compile_commands.json")
    message(FATAL_ERROR "Use the matching US Revision 1 Nintendo DS build as PLATINUM_DS_BUILD")
endif()

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${PROJECT_SOURCE_DIR}/overlays/engine.py"
    "${PROJECT_SOURCE_DIR}/assets/cartridge.py"
    "${gen4_common}/compiler/source_rules.py"
    "${platinum_rules}"
    "${game_source}/platinum.us/main.lsf.in"
    "${game_source}/platinum.us/sbins_shared.sha1"
    "${game_source}/platinum.us/sbins_rev1.sha1"
    "${PLATINUM_DS_BUILD}/compile_commands.json"
    "${PLATINUM_DS_BUILD}/main.nef"
    "${PLATINUM_DS_BUILD}/trainer_ai_script.o"
    "${PLATINUM_DS_BUILD}/trainer_ai.sbin"
    "${PLATINUM_DS_BUILD}/pokeplatinum.us.nds")
file(GLOB matching_overlay_binaries CONFIGURE_DEPENDS "${PLATINUM_DS_BUILD}/*.sbin")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${matching_overlay_binaries})
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/overlays/engine.py"
    --game "${game_source}" --libntr "${ntr_source}"
    --ds-build "${PLATINUM_DS_BUILD}" --output "${game_compile_dir}"
    --readelf "${game_llvm_tools}/llvm-readelf"
    COMMAND_ERROR_IS_FATAL ANY)

add_custom_target(platinum_arm9)

# Build an archive for each group selected from the original link map.
function(platinum_archive target)
    add_library(${target} STATIC EXCLUDE_FROM_ALL ${ARGN})
    target_include_directories(${target} PRIVATE "${ntr_source}/include" "${sdk_headers}")
    target_compile_options(${target} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        -ivfsoverlay "${game_compile_dir}/vfs.json")
    if(WIN32)
        target_compile_options(${target} PRIVATE -include "${pe_sections}")
        set_property(GLOBAL APPEND PROPERTY PLATINUM_SOURCE_ARCHIVES ${target})
    endif()
    add_dependencies(platinum_arm9 ${target})
endfunction()

function(platinum_middleware name)
    cmake_parse_arguments(lib "" "" "IMAGES;INCLUDES;DEFINITIONS;SOURCES" ${ARGN})
    set(target "platinum_${name}")
    platinum_archive(${target} ${lib_SOURCES})
    set_property(SOURCE ${lib_SOURCES} APPEND PROPERTY OBJECT_DEPENDS
        "${platinum_rules}")
    target_link_libraries(${target} PRIVATE nitro_config)
    target_compile_definitions(${target} PRIVATE ${lib_DEFINITIONS})
    target_include_directories(${target} PRIVATE ${lib_INCLUDES})
    set_target_properties(${target} PROPERTIES CXX_STANDARD 14 CXX_STANDARD_REQUIRED YES
        ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/middleware" PLATINUM_IMAGES "${lib_IMAGES}")
    set_property(GLOBAL APPEND PROPERTY PLATINUM_MIDDLEWARE_TARGETS ${target})
endfunction()

function(platinum_image name)
    if(WIN32)
        set(target "platinum_image_${name}")
    else()
        set(target "platinum_${name}")
    endif()
    platinum_archive(${target} ${ARGN})
    target_include_directories(${target} PRIVATE ${platinum_compile_includes})
    target_compile_definitions(${target} PRIVATE ${platinum_compile_definitions})
    if(WIN32)
        target_link_libraries(${target} PRIVATE nitro_config)
        target_include_directories(${target} PRIVATE "${gen4_common}/graphics/g2d")
        # Clang resets the writable COFF section pragma on PCH import.
        target_compile_options(${target} PRIVATE
            "SHELL:-include \"${game_source}/include/pch/global_pch.h\""
            "SHELL:-include \"${game_compile_dir}/overlay_ids.h\"")
    else()
        target_link_libraries(${target} PRIVATE nitro_sdk)
        if(name STREQUAL "main")
            target_precompile_headers(${target} PRIVATE
                "${game_source}/include/pch/global_pch.h" "${game_compile_dir}/overlay_ids.h")
        else()
            target_precompile_headers(${target} REUSE_FROM platinum_main)
        endif()
        set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/images")
        set_property(GLOBAL APPEND PROPERTY PLATINUM_GAME_IMAGE_TARGETS ${target})
    endif()
endfunction()

include(wireless/wireless.cmake)

target_sources(platinum_libnnsg2d PRIVATE
    "${gen4_common}/graphics/g2d/resource_native.c" "${gen4_common}/graphics/g2d/nanr_decode.c")
target_compile_definitions(platinum_libnnsg2d PRIVATE GEN4_PLATINUM_G2D)
target_include_directories(platinum_libnnsg2d PRIVATE "${gen4_common}/graphics/g2d"
    "${game_compile_dir}/providers" "${game_source}/include" "${PLATINUM_DS_BUILD}")

if(WIN32)
    target_compile_definitions(platinum_libnnsg2d PRIVATE __alloca=__builtin_alloca)
else()
    target_include_directories(platinum_main PRIVATE "${gen4_common}/graphics/g2d")
endif()

# Overlay 97's RC4 entry is ARM assembly in the matching DS build.
# Both games use the same byte-state and high-byte word-state RC4 layouts.
foreach(target IN ITEMS platinum_libcrypto_ov97 platinum_libcrypto_static)
    set(member nitrocrypto_rc4)
    if(target STREQUAL "platinum_libcrypto_static")
        string(APPEND member "_fast")
    endif()
    set(native "${game_compile_dir}/providers/${member}.c")
    gen4_middleware_source("lib/src/${member}.c" "${native}")
    target_sources(${target} PRIVATE "${native}")
    target_include_directories(${target} PRIVATE "${gen4_middleware_root}/include/library" "${gen4_middleware_root}/include")
endforeach()

get_property(platinum_middleware_targets GLOBAL PROPERTY PLATINUM_MIDDLEWARE_TARGETS)
if(WIN32)
    set(resident_libraries ${platinum_middleware_targets})
    list(REMOVE_ITEM resident_libraries platinum_wfc_setup_archive platinum_libmb)
    set(native_images)
    set(id 0)
    foreach(name IN LISTS platinum_overlay_names)
        set(member "")
        if(TARGET platinum_image_${name})
            set(member platinum_image_${name})
        endif()
        if(name STREQUAL "wfc_settings")
            string(APPEND member ",platinum_wfc_setup_sources,platinum_wfc_setup_archive,platinum_libmb")
        endif()
        list(APPEND native_images "${id}=${member}")
        math(EXPR id "${id}+1")
    endforeach()
    set(resident_libraries platinum_image_main ${resident_libraries} platinum_dwc_backup
        platinum_shared_runtime ${sdk_resident})
    target_compile_definitions(gen4_launcher_objects PRIVATE PLATINUM_GAME_OVERLAYS)
    gen4_link_windows_overlays(platinum RESIDENT ${resident_libraries} IMAGES ${native_images}
        INITIALIZERS "${game_compile_dir}/overlay-initializers.json")

    # Link all archives together for diagnostics. The launcher registers each overlay independently.
    get_property(source_archives GLOBAL PROPERTY PLATINUM_SOURCE_ARCHIVES)
    add_executable(platinum_link_check EXCLUDE_FROM_ALL
        "${gen4_entry}"
        "${gen4_common}/cartridge/windows/cartridge.c" "${gen4_common}/runtime/profile.cpp")
    target_compile_features(platinum_link_check PRIVATE cxx_std_17)
    set_target_properties(platinum_link_check PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")
    target_compile_definitions(platinum_link_check PRIVATE HG_CARTRIDGE_PLATINUM)
    target_link_libraries(platinum_link_check PRIVATE ${source_archives}
        platinum_wfc_setup_sources platinum_dwc_backup platinum_shared_runtime nitro_sdk ntr_guest32)
    target_link_options(platinum_link_check PRIVATE -static LINKER:--error-limit=0)

    add_executable(test_platinum_native_soc EXCLUDE_FROM_ALL "${GEN4_ROOT}/gen4/tests/network.c"
        "${gen4_common}/cartridge/windows/cartridge.c")
    target_compile_definitions(test_platinum_native_soc PRIVATE HG_CARTRIDGE_PLATINUM)
    target_include_directories(test_platinum_native_soc PRIVATE ${platinum_compile_includes})
    target_compile_options(test_platinum_native_soc PRIVATE -UNDEBUG)
    target_link_libraries(test_platinum_native_soc PRIVATE platinum_libsoc platinum_libwcm
        platinum_shared_runtime nitro_sdk)
    target_link_options(test_platinum_native_soc PRIVATE -static)

    return()
endif()

# Check that the compiled providers close every reachable native reference.
# This diagnostic does not register the game overlays or install a launcher.
get_property(platinum_image_targets GLOBAL PROPERTY PLATINUM_GAME_IMAGE_TARGETS)
add_executable(platinum_link_check EXCLUDE_FROM_ALL $<TARGET_OBJECTS:platinum_boot>
    "${gen4_common}/runtime/profile.cpp")
target_compile_features(platinum_link_check PRIVATE cxx_std_17)
set_target_properties(platinum_link_check PROPERTIES LINKER_LANGUAGE CXX)
target_link_libraries(platinum_link_check PRIVATE ${platinum_image_targets}
    ${platinum_middleware_targets} platinum_shared_runtime platinum_dwc_backup overlay_native nitro_sdk)

# Keep original overlays in separately audited Mach-O images.
set(launcher_dir "${PROJECT_BINARY_DIR}/native-overlays")
set(launcher_tool "${gen4_common}/overlays/native_overlay_link.py")
set(launcher_overlays ${platinum_overlay_names})
set(launcher_main ${platinum_image_targets} ${platinum_middleware_targets})
list(REMOVE_ITEM launcher_main platinum_wfc_setup_archive platinum_libmb)

# The settings wrapper, utility, and child-download SDK belong to overlay 18.
set(settings_archive "${launcher_dir}/libplatinum_wfc_settings_image.a")
set(settings_parts platinum_wfc_settings platinum_wfc_setup_sources platinum_wfc_setup_archive platinum_libmb)
set(settings_inputs)
foreach(target IN LISTS settings_parts)
    list(APPEND settings_inputs "$<TARGET_FILE:${target}>")
endforeach()
add_custom_command(OUTPUT "${settings_archive}"
    COMMAND xcrun libtool -static -o "${settings_archive}" ${settings_inputs}
    DEPENDS ${settings_parts} ${settings_inputs} VERBATIM)

set(registry "")
set(contract_args)
set(contract_depends)
set(launcher_images)
set(launcher_interfaces "${launcher_dir}/interfaces/main.tbd")
foreach(name IN LISTS launcher_overlays)
    file(STRINGS "${game_compile_dir}/overlay_ids.h" declaration
        REGEX "^#define PLATINUM_OVERLAY_ID_${name} [0-9]+$")
    if(NOT declaration MATCHES " ([0-9]+)$")
        message(FATAL_ERROR "Missing DS overlay ID for ${name}")
    endif()
    set(id "${CMAKE_MATCH_1}")
    string(APPEND registry "HG_NATIVE_OVERLAY(${id})\n")
    list(REMOVE_ITEM launcher_main "platinum_${name}")
    if(name STREQUAL "wfc_settings")
        set(archive "${settings_archive}")
        list(APPEND contract_depends "${settings_archive}")
    elseif(TARGET "platinum_${name}")
        set(archive "$<TARGET_FILE:platinum_${name}>")
        list(APPEND contract_depends "platinum_${name}" "${archive}")
    else()
        # The matching ROM verifies that these slots carry no code or data.
        unset(archive)
    endif()

    set(image "platinum_image_${id}")
    gen4_overlay_image(${image} "${id}" "${launcher_dir}" "${archive}")
    target_link_options(${image} PRIVATE "LINKER:-dead_strip")
    if(DEFINED archive)
        list(APPEND launcher_interfaces "${launcher_dir}/image_${id}.rsp"
            "${launcher_dir}/interfaces/image_${id}.tbd" "${launcher_dir}/image_${id}.link.json")
        list(APPEND contract_args --overlay "${id}=${archive}")
    endif()
    if(name STREQUAL "wfc_settings")
        # The DS overlay uses the Download Play parent path. Keep the SDK's
        # unused child entry points private so they are stripped by ld64.
        target_link_options(${image} PRIVATE "LINKER:-exported_symbol,_HG_NativeOverlay${id}_ID"
            "LINKER:-exported_symbol,_WFCSettings_StartApplication")
    endif()
    list(APPEND launcher_images ${image})
endforeach()
file(GENERATE OUTPUT "${launcher_dir}/registry.inc" CONTENT "${registry}")

get_target_property(launcher_sdk nitro_sdk INTERFACE_LINK_LIBRARIES)
list(APPEND launcher_main platinum_shared_runtime platinum_dwc_backup overlay_native
    ${launcher_sdk} hg_g3_metal hg_desktop native_host guest32)
list(REMOVE_DUPLICATES launcher_main)
gen4_overlay_contract(platinum_overlay_contracts "${launcher_dir}" "${launcher_tool}"
    NM /usr/bin/nm MAIN ${launcher_main} INTERFACES ${launcher_interfaces}
    ARGS --executable-name platinum ${contract_args}
        "$<LIST:TRANSFORM,$<TARGET_OBJECTS:platinum_boot>,PREPEND,--main=>"
    DEPENDS ${contract_depends} platinum_boot $<TARGET_OBJECTS:platinum_boot>)
foreach(image IN LISTS launcher_images)
    add_dependencies(${image} platinum_overlay_contracts)
endforeach()

gen4_overlay_bindings("${launcher_dir}" "${launcher_tool}" "${launcher_images}"
    "${game_compile_dir}/overlay-initializers.json")
add_executable(platinum "${gen4_entry}"
    "${gen4_common}/overlays/macos/game_overlays.c" "${gen4_common}/runtime/profile.cpp" "${launcher_dir}/bindings.inc")
target_compile_features(platinum PRIVATE cxx_std_17)
set_target_properties(platinum PROPERTIES LINKER_LANGUAGE CXX)
target_compile_definitions(platinum PRIVATE PLATINUM_GAME_OVERLAYS)
target_link_libraries(platinum PRIVATE ${launcher_main} ${launcher_images} nitro_sdk)
gen4_link_macos(platinum "${launcher_dir}" "${launcher_tool}")
target_link_options(platinum PRIVATE "LINKER:-rpath,@executable_path/native-overlays")
gen4_check(startup platinum_native_startup COMMAND platinum --check-startup)
set_tests_properties(platinum_native_startup PROPERTIES TIMEOUT 30)

gen4_platinum_checks()
