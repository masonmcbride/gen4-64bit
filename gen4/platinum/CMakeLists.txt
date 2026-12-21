cmake_minimum_required(VERSION 3.30)
project(gen4_platinum LANGUAGES C CXX)

if(WIN32)
    include("${GEN4_ROOT}/gen4/build/cmake/CMakeLists.txt")
    file(REAL_PATH "${gen4_upstream}/pokeplatinum" game_source)
    set(game_compile_dir "${GEN4_GENERATED}/engine")
    set(sdk_headers "${GEN4_GENERATED}/include")
    set(pe_sections "${gen4_common}/overlays/windows/overlay_sections.h")
    find_program(llvm_readelf llvm-readelf REQUIRED)
    get_filename_component(game_llvm_tools "${llvm_readelf}" DIRECTORY)
else()
    set(PLATINUM_SOURCE "${PROJECT_SOURCE_DIR}/../../upstream/pokeplatinum" CACHE PATH
        "Shared Platinum decompilation checkout; never copied into upstream")

    include("${PROJECT_SOURCE_DIR}/../common/compiler/native_sources.cmake")
    include("${gen4_tests}/checks.cmake")
    file(REAL_PATH "${PLATINUM_SOURCE}" game_source)

    gen4_macos_sdk(platinum Platinum)
    gen4_guest_runtime(guest32)
    target_include_directories(guest32 PUBLIC "${gen4_common}" "${gen4_common}/runtime" "${PROJECT_SOURCE_DIR}")
    gen4_guest_compiler()
    set(game_compile_dir "${PROJECT_BINARY_DIR}/native-game")
    set(sdk_headers "${PROJECT_BINARY_DIR}/include")
    get_target_property(game_llvm_tools guest32-lower GEN4_LLVM_TOOLS_DIR)
endif()

set_source_files_properties("${gen4_entry}" PROPERTIES COMPILE_DEFINITIONS GEN4_PLATINUM)
set(game_plan "${game_compile_dir}/plan")
set(platinum_rules "${PROJECT_SOURCE_DIR}/overlays/sources.json")
set(PLATINUM_ASSETS "" CACHE PATH "Generated Platinum data and headers")
if(NOT EXISTS "${PLATINUM_ASSETS}/trainer_ai.bin")
    message(FATAL_ERROR "Generate Platinum resources through the project build script first")
endif()
set(platinum_libraries "${PROJECT_SOURCE_DIR}/overlays/libraries.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${PROJECT_SOURCE_DIR}/overlays/engine.py" "${PROJECT_SOURCE_DIR}/overlays/providers.py"
    "${PROJECT_SOURCE_DIR}/assets/cartridge.py" "${gen4_nitrofs}"
    ${gen4_middleware_tools} "${platinum_rules}" "${platinum_libraries}"
    "${PROJECT_SOURCE_DIR}/../heartgold/compiler/native_sources.py"
    "${PROJECT_SOURCE_DIR}/../heartgold/compiler/native_data_ir.py"
    "${PROJECT_SOURCE_DIR}/wireless/sources.json"
    "${PROJECT_SOURCE_DIR}/wireless/wireless.py"
    "${gen4_middleware_root}/main.lsf"
    "${game_source}/platinum.us/main.lsf.in"
    "${PLATINUM_ASSETS}/trainer_ai.bin")
execute_process(COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/overlays/engine.py"
    --game "${game_source}" --libntr "${ntr_source}" --middleware "${gen4_middleware_root}"
    --assets "${PLATINUM_ASSETS}" --output "${game_plan}" --system "${CMAKE_SYSTEM_NAME}"
    COMMAND_ERROR_IS_FATAL ANY)

add_custom_target(platinum_arm9)

# Build an archive for each group selected from the source link specification.
function(platinum_archive target)
    add_library(${target} STATIC EXCLUDE_FROM_ALL ${ARGN})
    target_include_directories(${target} PRIVATE "${ntr_source}/include" "${sdk_headers}")
    # Platinum and NitroSystem define C inline helpers without external
    # definitions. Clang must run its inliner even in the debug configuration.
    target_compile_options(${target} PRIVATE -fsigned-char -Wno-error=incompatible-pointer-types
        "$<$<AND:$<CONFIG:Debug>,$<COMPILE_LANGUAGE:C>>:-Og>"
        -ivfsoverlay "${game_plan}/vfs.json")
    if(NOT target STREQUAL "platinum_libmb")
        target_compile_options(${target} PRIVATE "-idirafter${game_plan}/shared/lib/include"
            "-idirafter${gen4_middleware_root}/lib/include")
    endif()
    if(WIN32)
        target_compile_options(${target} PRIVATE "$<$<CONFIG:Release>:-O1>")
        if(NOT target MATCHES "^platinum_image_")
            target_compile_options(${target} PRIVATE -include "${pe_sections}")
        endif()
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

# Track the generated header directly, including for tests with assertions enabled.
set(platinum_headers "${game_plan}/adapted/include/pch/global_pch.h" "${game_plan}/overlay_ids.h")
if(WIN32)
    # Clang resets the writable COFF pragmas on PCH import. Include the
    # section directive *after* importing the common game headers.
    list(APPEND CMAKE_C_COMPILE_OPTIONS_USE_PCH -Xclang -include -Xclang "${pe_sections}")
endif()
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
        if(name STREQUAL "main")
            target_precompile_headers(${target} PRIVATE ${platinum_headers})
        else()
            target_precompile_headers(${target} REUSE_FROM platinum_image_main)
        endif()
    else()
        target_link_libraries(${target} PRIVATE nitro_sdk)
        if(name STREQUAL "main")
            target_precompile_headers(${target} PRIVATE ${platinum_headers})
        else()
            target_precompile_headers(${target} REUSE_FROM platinum_main)
        endif()
        set_target_properties(${target} PROPERTIES ARCHIVE_OUTPUT_DIRECTORY "${game_compile_dir}/images")
    endif()
    set_property(GLOBAL APPEND PROPERTY PLATINUM_GAME_IMAGE_TARGETS ${target})
    set(platinum_archive_${name} "${target}" PARENT_SCOPE)
endfunction()

enable_language(ASM)
include(wireless/wireless.cmake)
platinum_middleware(platinum_api IMAGES main INCLUDES "${PROJECT_SOURCE_DIR}/sdk"
    SOURCES sdk/graphics.c sdk/sound.c)

target_sources(platinum_libnnsg2d PRIVATE
    "${gen4_common}/graphics/g2d/resource_native.c")
target_include_directories(platinum_libnnsg2d PRIVATE "${gen4_common}/graphics/g2d"
    "${game_compile_dir}/providers" "${game_source}/include" "${PLATINUM_ASSETS}")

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

# Use the same original ID and archive order for both dynamic linkers.
# Empty slots have no archive, but retain their ID in the game registry.
get_property(platinum_image_targets GLOBAL PROPERTY PLATINUM_GAME_IMAGE_TARGETS)
get_property(platinum_middleware_targets GLOBAL PROPERTY PLATINUM_MIDDLEWARE_TARGETS)
set(launcher_main ${platinum_image_targets} ${platinum_middleware_targets})
list(REMOVE_ITEM launcher_main platinum_wfc_setup_archive platinum_libmb)
set(launcher_images)
set(registry "")
foreach(id IN LISTS platinum_selected_overlay_ids)
    set(name "${platinum_overlay_${id}_name}")
    set(parts ${platinum_archive_${name}})
    if(parts)
        list(REMOVE_ITEM launcher_main ${parts})
    endif()
    if(name STREQUAL "wfc_settings")
        list(APPEND parts platinum_wfc_setup_sources platinum_wfc_setup_archive platinum_libmb)
    endif()
    if(WIN32)
        list(JOIN parts "," members)
        list(APPEND launcher_images "${id}=${members}")
        continue()
    endif()

    # ld64 force-loads one archive per image. The settings utility includes
    # the Download Play parent code, but only its public entry is exported.
    set(archive)
    if(parts)
        set(archive ARCHIVE "${parts}")
    endif()
    if(name STREQUAL "wfc_settings")
        set(settings_archive "${gen4_overlay_dir}/libplatinum_wfc_settings_image.a")
        set(inputs)
        foreach(part IN LISTS parts)
            list(APPEND inputs "$<TARGET_FILE:${part}>")
        endforeach()
        add_custom_command(OUTPUT "${settings_archive}"
            COMMAND xcrun libtool -static -o "${settings_archive}" ${inputs}
            DEPENDS ${parts} ${inputs} VERBATIM)
        set(archive ARCHIVE "${settings_archive}")
    endif()
    set(image "platinum_image_${id}")
    gen4_overlay_image(${image} "${id}" ${archive})
    target_link_options(${image} PRIVATE "LINKER:-dead_strip")
    if(name STREQUAL "wfc_settings")
        target_link_options(${image} PRIVATE "LINKER:-exported_symbol,_HG_NativeOverlay${id}_ID"
            "LINKER:-exported_symbol,_WFCSettings_StartApplication")
    endif()
    string(APPEND registry "HG_NATIVE_OVERLAY(${id})\n")
    list(APPEND launcher_images ${image})
endforeach()

# The diagnostic links every archive together. Only the launcher registers
# separate images and runs the original overlay initialization sequence.
add_executable(platinum_link_check EXCLUDE_FROM_ALL)
target_compile_features(platinum_link_check PRIVATE cxx_std_17)
if(WIN32)
    gen4_link_windows_overlays(platinum RESIDENT ${launcher_main} platinum_dwc_backup
        platinum_shared_runtime ${sdk_resident} IMAGES ${launcher_images}
        INITIALIZERS "${game_plan}/overlay-initializers.json")
    get_property(source_archives GLOBAL PROPERTY PLATINUM_SOURCE_ARCHIVES)
    target_sources(platinum_link_check PRIVATE "${gen4_entry}" "${gen4_common}/cartridge/cartridge.c")
    set_target_properties(platinum_link_check PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")
    target_compile_definitions(platinum_link_check PRIVATE HG_CARTRIDGE_PLATINUM)
    target_link_libraries(platinum_link_check PRIVATE ${source_archives}
        platinum_wfc_setup_sources platinum_dwc_backup platinum_shared_runtime nitro_sdk ntr_guest32)
    if(NOT MINGW)
        target_link_options(platinum_link_check PRIVATE LINKER:/errorlimit:0)
    endif()

    gen4_platinum_soc_check()
    return()
endif()

target_sources(platinum_link_check PRIVATE $<TARGET_OBJECTS:platinum_boot>)
set_target_properties(platinum_link_check PROPERTIES LINKER_LANGUAGE CXX)
target_link_libraries(platinum_link_check PRIVATE ${platinum_image_targets}
    ${platinum_middleware_targets} platinum_shared_runtime platinum_dwc_backup overlay_native nitro_sdk)

file(GENERATE OUTPUT "${gen4_overlay_dir}/registry.inc" CONTENT "${registry}")

get_target_property(launcher_sdk nitro_sdk INTERFACE_LINK_LIBRARIES)
list(APPEND launcher_main platinum_shared_runtime platinum_dwc_backup overlay_native
    ${launcher_sdk} hg_g3_metal hg_desktop native_host guest32)
list(REMOVE_DUPLICATES launcher_main)
gen4_overlay_contract(platinum platinum_overlay_contracts
    MAIN ${launcher_main} IMAGES ${launcher_images}
    INITIALIZERS "${game_plan}/overlay-initializers.json"
    ARGS "$<LIST:TRANSFORM,$<TARGET_OBJECTS:platinum_boot>,PREPEND,--main=>"
    DEPENDS platinum_boot $<TARGET_OBJECTS:platinum_boot>)

gen4_game(platinum)
set_target_properties(platinum PROPERTIES LINKER_LANGUAGE CXX)
target_link_libraries(platinum PRIVATE ${launcher_main} ${launcher_images} nitro_sdk)
gen4_link_macos(platinum "${game_source}/platinum.us/main.lsf.in"
    "${PROJECT_SOURCE_DIR}/overlays/engine.py" platinum_link_check)
gen4_platinum_checks()
