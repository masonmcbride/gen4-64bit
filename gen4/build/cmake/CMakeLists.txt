cmake_minimum_required(VERSION 3.30)
if(CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_CURRENT_LIST_DIR)
    project(gen4_tools LANGUAGES C CXX)
else()
    # The game projects include this file to build against the same Win32 host.
    set(GEN4_STAGE windows-game)
endif()
include("${GEN4_ROOT}/gen4/common/compiler/native_sources.cmake")
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

function(gen4_windows_host)
    set(sdk "${GEN4_ROOT}/upstream/libntr")
    set(windows "${gen4_common}/runtime/windows")

    # Shared host implementation consumed by both games; no engine replacement.
    add_library(ntr_windows_host STATIC "${gen4_common}/runtime/windows/host.c" "${gen4_common}/wireless/windows/network_session.c" "${gen4_common}/overlays/overlay_native.c")
    target_include_directories(ntr_windows_host PRIVATE "${windows}" PUBLIC "${gen4_common}/runtime" "${gen4_common}/overlays")
    target_include_directories(ntr_windows_host PUBLIC "${sdk}/include")
    target_compile_features(ntr_windows_host PUBLIC c_std_11)
    target_compile_definitions(ntr_windows_host PRIVATE _WIN32_WINNT=0x0602)
    gen4_network(ntr_windows_host "${GEN4_GAME}")
    target_link_libraries(ntr_windows_host PUBLIC user32 ws2_32)
    target_compile_options(ntr_windows_host PRIVATE -Wall -Wextra -Werror)
    add_library(ntr_windows_http STATIC "${gen4_common}/wireless/windows/native_http.cpp")
    target_compile_features(ntr_windows_http PRIVATE cxx_std_17)
    target_compile_options(ntr_windows_http PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(ntr_windows_http PRIVATE ntr_windows_host winhttp ole32 shell32)
    add_library(ntr_windows_text STATIC "${gen4_common}/runtime/windows/host_text.c")
    target_compile_options(ntr_windows_text PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(ntr_windows_text PRIVATE ntr_windows_host gdi32 normaliz)
    add_library(ntr_windows_desktop STATIC "${gen4_common}/runtime/windows/desktop.c")
    target_include_directories(ntr_windows_desktop PRIVATE "${windows}")
    target_compile_features(ntr_windows_desktop PUBLIC c_std_11)
    target_compile_options(ntr_windows_desktop PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(ntr_windows_desktop PUBLIC ntr_windows_host gdi32 ole32 avrt xinput)
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_library(ntr_guest32 STATIC "${gen4_common}/guest32/guest32.c"
        "${gen4_common}/guest32/guest32_overlay.c")
    target_compile_features(ntr_guest32 PUBLIC c_std_11)
    target_include_directories(ntr_guest32 PUBLIC "${gen4_common}/guest32")
    target_link_libraries(ntr_guest32 PUBLIC ntr_windows_host)

    set(vulkan_root "${gen4_common}/graphics/vulkan")
    find_program(GLSLANG_VALIDATOR glslangValidator REQUIRED)
    find_program(SPIRV_VAL spirv-val REQUIRED)
    set(shader_outputs)
    function(ntr_vulkan_shader shader stage output)
        add_custom_command(OUTPUT "${output}"
            COMMAND "${CMAKE_COMMAND}" -E make_directory "${GEN4_GENERATED}"
            COMMAND "${GLSLANG_VALIDATOR}" -V --target-env vulkan1.1 -S ${stage} "${vulkan_root}/${shader}.${stage}" -o "${output}"
            COMMAND "${SPIRV_VAL}" --target-env vulkan1.1 "${output}"
            DEPENDS "${vulkan_root}/${shader}.${stage}" ${ARGN} VERBATIM)
    endfunction()
    foreach(stage vert frag)
        set(output "${GEN4_GENERATED}/raster_${stage}.spv")
        ntr_vulkan_shader(raster ${stage} "${output}")
        list(APPEND shader_outputs "${output}")
    endforeach()
    set(shader_header "${GEN4_GENERATED}/raster_spirv.h")
    add_custom_command(OUTPUT "${shader_header}"
        COMMAND "${Python3_EXECUTABLE}" -B "${vulkan_root}/embed_spirv.py" "${shader_header}" ${shader_outputs}
        DEPENDS ${shader_outputs} "${vulkan_root}/embed_spirv.py" VERBATIM)
    add_library(ntr_vulkan_raster STATIC "${vulkan_root}/raster.cpp" "${shader_header}")
    add_library(ntr_vulkan_device STATIC "${vulkan_root}/device.cpp" "${gen4_common}/graphics/vulkan/vulkan_loader.c")
    target_link_libraries(ntr_vulkan_raster PRIVATE ntr_vulkan_device)
    target_include_directories(ntr_vulkan_raster PUBLIC "${vulkan_root}" PRIVATE "${GEN4_GENERATED}" "${GEN4_VULKAN_INCLUDE}")
    target_compile_features(ntr_vulkan_raster PUBLIC cxx_std_17)
    target_compile_options(ntr_vulkan_raster PRIVATE -Wall -Wextra -Wno-missing-field-initializers -Werror)

    set(g2_spirv "${GEN4_GENERATED}/g2_comp.spv")
    set(g2_shader_header "${GEN4_GENERATED}/g2_spirv.h")
    ntr_vulkan_shader(g2 comp "${g2_spirv}")
    add_custom_command(OUTPUT "${g2_shader_header}"
        COMMAND "${Python3_EXECUTABLE}" -B "${vulkan_root}/embed_spirv.py" "${g2_shader_header}" "${g2_spirv}"
        DEPENDS "${g2_spirv}" "${vulkan_root}/embed_spirv.py" VERBATIM)
    add_library(ntr_vulkan_g2 STATIC "${vulkan_root}/g2.cpp" "${g2_shader_header}")
    target_include_directories(ntr_vulkan_g2 PUBLIC "${vulkan_root}" PRIVATE "${GEN4_GENERATED}" "${GEN4_VULKAN_INCLUDE}")
    target_link_libraries(ntr_vulkan_g2 PRIVATE ntr_vulkan_device)
    foreach(target ntr_vulkan_device ntr_vulkan_g2)
        target_include_directories(${target} PRIVATE "${GEN4_VULKAN_INCLUDE}")
        target_compile_features(${target} PUBLIC cxx_std_17)
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wno-missing-field-initializers -Werror)
    endforeach()

    set(g3_shaders)
    foreach(stage vert frag comp)
        set(output "${GEN4_GENERATED}/g3_${stage}.spv")
        ntr_vulkan_shader(g3 ${stage} "${output}" "${vulkan_root}/g3.glsl" "${vulkan_root}/g3_pixels.glsl")
        list(APPEND g3_shaders "${output}")
    endforeach()
    set(g3_shader_header "${GEN4_GENERATED}/g3_spirv.h")
    add_custom_command(OUTPUT "${g3_shader_header}"
        COMMAND "${Python3_EXECUTABLE}" -B "${vulkan_root}/embed_spirv.py" "${g3_shader_header}" ${g3_shaders}
        DEPENDS ${g3_shaders} "${vulkan_root}/embed_spirv.py" VERBATIM)
    add_library(ntr_vulkan_g3 STATIC "${vulkan_root}/g3.cpp" "${g3_shader_header}")
    target_include_directories(ntr_vulkan_g3 PUBLIC "${vulkan_root}" "${sdk}/include"
        PRIVATE "${GEN4_GENERATED}" "${GEN4_VULKAN_INCLUDE}")
    target_link_libraries(ntr_vulkan_g3 PRIVATE ntr_vulkan_device)
    target_compile_features(ntr_vulkan_g3 PUBLIC cxx_std_17)
    target_compile_options(ntr_vulkan_g3 PRIVATE -Wall -Wextra -Wno-missing-field-initializers -Werror)

    add_library(ntr_vulkan_ds STATIC "${vulkan_root}/ds_graphics.cpp")
    target_link_libraries(ntr_vulkan_ds PUBLIC ntr_vulkan_g2 ntr_vulkan_g3 PRIVATE ntr_windows_desktop)
    target_compile_options(ntr_vulkan_ds PRIVATE -Wall -Wextra -Werror)
endfunction()

if(GEN4_STAGE STREQUAL "compiler")
    gen4_guest_compiler()

elseif(GEN4_STAGE STREQUAL "heartgold-assets")
    find_package(Python3 REQUIRED COMPONENTS Interpreter)

    set(hg_asset_source "${gen4_root}/gen4/heartgold")
    set(hg_asset_build "${GEN4_OUTPUT_ROOT}")
    set(hg_asset_aux "${GEN4_OUTPUT_ROOT}/generated")
    set(hg_compiler_dir "${hg_asset_source}/compiler")
    set(game_source "${GEN4_ROOT}/upstream/pokeheartgold")
    set(ntr_source "${GEN4_ROOT}/upstream/libntr")
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_OUTPUT_ROOT}/bin/tools")
    add_library(nitro_config INTERFACE)
    target_include_directories(nitro_config INTERFACE "${ntr_source}/include")
    if(APPLE)
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_MACOS)
    elseif(WIN32)
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_WIN64)
    else()
        target_compile_definitions(nitro_config INTERFACE SDK_BUILD_LINUX)
    endif()

    function(native_generate kind input output)
        set(adapter "${hg_compiler_dir}/native_sources.py")
        add_custom_command(OUTPUT "${output}"
            COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --root "${game_source}"
                --kind "${kind}" --input "${input}" --output "${output}"
            DEPENDS "${adapter}" "${input}" "${hg_compiler_dir}/data/catalogue.json.gz"
                ${gen4_middleware_tools} ${ARGN} VERBATIM)
    endfunction()

    set(fx_tool "${game_source}/tools/gen_fx_consts")
    add_executable(hg_asset_fx_generator "${fx_tool}/main.c" "${fx_tool}/fx_data.c" "${fx_tool}/fx_encode.c")
    target_compile_definitions(hg_asset_fx_generator PRIVATE SOURCE_DIR="${ntr_source}/gen/nitro/fx")
    if(NOT WIN32)
        target_link_libraries(hg_asset_fx_generator PRIVATE m)
    endif()
    set(hg_cartridge_fx_include "${GEN4_OUTPUT_ROOT}/generated/cartridge/asset-include")
    add_custom_command(OUTPUT "${hg_cartridge_fx_include}/nitro/fx/fx_const.h"
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${hg_cartridge_fx_include}/nitro/fx"
        COMMAND "${CMAKE_COMMAND}" -E chdir "${hg_cartridge_fx_include}"
            "$<TARGET_FILE:hg_asset_fx_generator>" nitro/fx/fx_const.h
        DEPENDS hg_asset_fx_generator "${ntr_source}/gen/nitro/fx/fx_const.csv" VERBATIM)

    set(gen4_tests "${GEN4_ROOT}/gen4/tests")
    include("${gen4_tests}/checks.cmake")
    include("${hg_asset_source}/assets/assets.cmake")
    add_custom_target(heartgold_compile_assets DEPENDS ${heartgold_compile_asset_targets})

elseif(GEN4_STAGE STREQUAL "windows-host")
    enable_testing()
    if(NOT CMAKE_RUNTIME_OUTPUT_DIRECTORY)
        set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/../../bin")
    endif()
    set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
    gen4_windows_host()
    add_executable(test_host "${gen4_tests}/test_host.c")
    target_link_libraries(test_host PRIVATE ntr_windows_host)
    target_compile_options(test_host PRIVATE -UNDEBUG)
    add_library(overlay_windows SHARED "${GEN4_ROOT}/gen4/tests/overlay.c")
    target_link_options(overlay_windows PRIVATE -nostdlib -Wl,--entry,DllMain)
    set_target_properties(overlay_windows PROPERTIES PREFIX "")
    add_library(overlay_windows_bad SHARED "${GEN4_ROOT}/gen4/tests/overlay.c")
    target_compile_definitions(overlay_windows_bad PRIVATE GEN4_BAD_OVERLAY)
    target_link_options(overlay_windows_bad PRIVATE -nostdlib -Wl,--entry,DllMain)
    set_target_properties(overlay_windows_bad PROPERTIES PREFIX "")
    add_executable(test_guest32_overlay "${gen4_tests}/test_guest32_overlay_registration.c")
    target_link_libraries(test_guest32_overlay PRIVATE ntr_guest32)
    target_compile_options(test_guest32_overlay PRIVATE -UNDEBUG)
    add_executable(test_vulkan_raster "${gen4_tests}/test_metal_raster.c")
    # Reuse the exact reference regression against the equivalent clip-raster API.
    target_compile_definitions(test_vulkan_raster PRIVATE
        HGMetalRaster=HGVulkanRaster HGMetalClipVertex=HGVulkanClipVertex
        HG_MetalRasterCreate=HG_VulkanRasterCreate
        HG_MetalRasterDestroy=HG_VulkanRasterDestroy
        HG_MetalRasterDrawClipTriangles=HG_VulkanRasterDrawClipTriangles)
    target_include_directories(test_vulkan_raster PRIVATE "${gen4_common}/graphics/metal")
    target_compile_options(test_vulkan_raster PRIVATE -UNDEBUG)
    target_link_libraries(test_vulkan_raster PRIVATE ntr_vulkan_raster)
    add_executable(test_windows_firmware
        "${gen4_tests}/test_native_nvram_compact.c" "${gen4_common}/firmware/nvram.c")
    target_include_directories(test_windows_firmware PRIVATE
        "${gen4_common}/firmware" "${gen4_tests}")
    target_link_libraries(test_windows_firmware PRIVATE ntr_windows_host)
    target_compile_definitions(test_windows_firmware PRIVATE HG_NVRAM_UNIT_TEST)
    target_compile_options(test_windows_firmware PRIVATE -UNDEBUG)
    foreach(game heartgold platinum)
        string(TOUPPER "${game}" layout)
        add_executable(test_windows_${game}
            "${GEN4_ROOT}/gen4/tests/windows.c" "${gen4_common}/cartridge/windows/cartridge.c")
        target_compile_definitions(test_windows_${game} PRIVATE HG_CARTRIDGE_${layout})
        target_compile_options(test_windows_${game} PRIVATE -UNDEBUG)
        target_link_libraries(test_windows_${game} PRIVATE ntr_windows_desktop ntr_vulkan_g2)
        target_link_options(test_windows_${game} PRIVATE -static)
    endforeach()
    target_link_options(test_vulkan_raster PRIVATE -static)

elseif(GEN4_STAGE STREQUAL "windows-sdk")
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    set(ntr_source "${GEN4_ROOT}/upstream/libntr")
    gen4_windows_host()
    include("${GEN4_ROOT}/gen4/build/cmake/windows_sdk.cmake")
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
    add_executable(test_sdk_crc "${GEN4_ROOT}/gen4/tests/strings.c")
    target_compile_definitions(test_sdk_crc PRIVATE GEN4_SDK_CRC)
    add_executable(test_qsort "${gen4_tests}/test_qsort.c")
    foreach(kind sdk_crc qsort)
        target_link_libraries(test_${kind} PRIVATE ntr_math)
        target_compile_options(test_${kind} PRIVATE -UNDEBUG)
    endforeach()

elseif(GEN4_STAGE STREQUAL "windows-game")
    # Link the native launcher and SDK with the selected game.
    # Strong unresolved engine/renderer providers must fail the link; no substitutes.
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
    set(ntr_source "${GEN4_ROOT}/upstream/libntr")
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
    gen4_windows_host()
    include("${GEN4_ROOT}/gen4/build/cmake/windows_sdk.cmake")
    include("${GEN4_ROOT}/gen4/build/cmake/windows_simulation.cmake")
    # Both references obtain Hash1 from the same guarded SDK source and constants.
    gen4_sdk_providers("${GEN4_GENERATED}/sdk")
    target_sources(ntr_dgt PRIVATE "${native_hash1}")
    target_include_directories(ntr_dgt PRIVATE "${gen4_middleware_root}/include/library")
    target_sources(ntr_mi PRIVATE "${native_mi_clear}")

    if(GEN4_GAME STREQUAL "platinum")
        add_library(gen4_launcher_objects OBJECT "${gen4_entry}")
        set(cartridge_layout HG_CARTRIDGE_PLATINUM)
    else()
        add_library(gen4_launcher_objects OBJECT "${gen4_common}/runtime/start_game.c")
        if(GEN4_GAME STREQUAL "heartgold")
            set(cartridge_layout HG_CARTRIDGE_HEARTGOLD)
        endif()
    endif()
    add_executable(${GEN4_GAME} $<TARGET_OBJECTS:gen4_launcher_objects> "${gen4_common}/runtime/profile.cpp")
    target_compile_features(${GEN4_GAME} PRIVATE cxx_std_17)
    if(DEFINED cartridge_layout)
        target_sources(gen4_launcher_objects PRIVATE "${gen4_common}/cartridge/windows/cartridge.c")
        target_compile_definitions(gen4_launcher_objects PRIVATE ${cartridge_layout})
    endif()
    target_compile_definitions(gen4_launcher_objects PRIVATE HG_GAME_REVISION="${HEARTGOLD_COMMIT}"
        GEN4_GAME_NAME="${GEN4_GAME}")
    target_link_libraries(gen4_launcher_objects PRIVATE nitro_sdk ntr_guest32)
    target_link_libraries(${GEN4_GAME} PRIVATE nitro_sdk ntr_guest32)
    target_link_libraries(${GEN4_GAME} PRIVATE ntr_windows_http)
    target_link_options(${GEN4_GAME} PRIVATE -static LINKER:--error-limit=0)
    set_target_properties(${GEN4_GAME} PROPERTIES LINKER_LANGUAGE CXX)

    # The overlay contracts map each strong symbol to an original image
    # before linking. PE uses .def exports and import libraries instead of TBDs.
    function(gen4_link_windows_overlays game)
        cmake_parse_arguments(PARSE_ARGV 1 pe "" "INITIALIZERS" "RESIDENT;IMAGES;UNREGISTERED")
        find_program(pe_nm llvm-nm REQUIRED)
        find_program(pe_dlltool llvm-dlltool REQUIRED)
        find_program(pe_readobj llvm-readobj REQUIRED)
        set(cxx_runtime_args)
        set(cxx_runtime_archives)
        foreach(library IN ITEMS libc++.a libunwind.a)
            execute_process(COMMAND "${CMAKE_CXX_COMPILER}" "-print-file-name=${library}"
                OUTPUT_VARIABLE archive OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
            if(NOT EXISTS "${archive}")
                message(FATAL_ERROR "Windows C++ runtime archive missing: ${archive}")
            endif()
            list(APPEND cxx_runtime_args --cxx-runtime "${archive}")
            list(APPEND cxx_runtime_archives "${archive}")
        endforeach()
        set(machine i386:x86-64)
        if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(ARM64|arm64|aarch64)$")
            set(machine arm64)
        endif()
        set(work "${GEN4_GENERATED}/overlay-link")
        set(tool "${GEN4_ROOT}/gen4/build/windows.py")
        set(manifest "${work}/archives.tsv")
        set(stamp "${work}/contracts.stamp")
        set(audit_stamp "${work}/audited.stamp")
        set(names main)
        set(registry "")
        set(boot_files "$<JOIN:$<TARGET_OBJECTS:gen4_launcher_objects>,\t>")
        set(archive_list "main\t${game}.exe\t${boot_files}")
        set(archives gen4_launcher_objects $<TARGET_OBJECTS:gen4_launcher_objects>)
        foreach(library IN LISTS pe_RESIDENT)
            string(APPEND archive_list "\t$<TARGET_FILE:${library}>")
            list(APPEND archives ${library} $<TARGET_FILE:${library}>)
        endforeach()
        string(APPEND archive_list "\n")

        foreach(record IN LISTS pe_IMAGES)
            if(NOT record MATCHES "^([0-9]+)=(.*)$")
                message(FATAL_ERROR "Invalid original overlay ${record}")
            endif()
            set(id "${CMAKE_MATCH_1}")
            string(REPLACE "," ";" parts "${CMAKE_MATCH_2}")
            set(target ${game}_pe_image_${id})
            set(filename "${game}-ov${id}")
            list(APPEND image_targets ${target})
            list(APPEND image_files "$<TARGET_FILE:${target}>")
            list(APPEND names "${id}")
            if(NOT id IN_LIST pe_UNREGISTERED)
                string(APPEND registry "HG_NATIVE_OVERLAY(${id})\n")
            endif()
            string(APPEND archive_list "${id}\t${filename}.dll")
            add_library(${target} MODULE "${gen4_common}/overlays/windows/overlay_attach.c")
            set_target_properties(${target} PROPERTIES PREFIX "" OUTPUT_NAME "${filename}"
                LINKER_LANGUAGE CXX
                LIBRARY_OUTPUT_DIRECTORY "${GEN4_BIN}" RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
            target_compile_definitions(${target} PRIVATE HG_OVERLAY_ID=${id} HG_OVERLAY_ANCHOR=HG_NativeOverlay${id}_ID)
            target_link_options(${target} PRIVATE -static -nostartfiles -nostdlib++ LINKER:--entry,HG_OverlayAttach
                LINKER:--error-limit=0 "LINKER:-Map,${CMAKE_CURRENT_BINARY_DIR}/${filename}.map"
                "@${work}/${id}.rsp")
            foreach(library IN LISTS parts)
                target_link_libraries(${target} PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,${library}>")
                string(APPEND archive_list "\t$<TARGET_FILE:${library}>")
                list(APPEND archives ${library} $<TARGET_FILE:${library}>)
            endforeach()
            string(APPEND archive_list "\n")
        endforeach()

        file(GENERATE OUTPUT "${work}/windows_overlay_registry.inc" CONTENT "${registry}")
        file(GENERATE OUTPUT "${manifest}" CONTENT "${archive_list}")
        set(interfaces)
        foreach(name IN LISTS names)
            list(APPEND interfaces "${work}/${name}.def" "${work}/${name}.lib" "${work}/${name}.rsp")
        endforeach()
        add_custom_command(OUTPUT "${stamp}" BYPRODUCTS ${interfaces} "${work}/providers.json"
            COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --manifest "${manifest}" --output "${work}"
                --nm "${pe_nm}" --dlltool "${pe_dlltool}" --machine "${machine}" ${cxx_runtime_args}
            COMMAND "${CMAKE_COMMAND}" -E touch "${stamp}"
            DEPENDS "${tool}" "${manifest}" ${archives} ${cxx_runtime_archives} VERBATIM)
        add_custom_target(${game}_pe_contracts DEPENDS "${stamp}")
        foreach(target IN LISTS image_targets)
            add_dependencies(${target} ${game}_pe_contracts)
            set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS "${stamp}")
        endforeach()
        if(pe_INITIALIZERS)
            set(initializer_args --initializers "${pe_INITIALIZERS}")
        endif()
        add_custom_command(OUTPUT "${audit_stamp}"
            COMMAND "${Python3_EXECUTABLE}" -B "${tool}" --output "${work}"
                --bin "${GEN4_BIN}" --maps "${CMAKE_CURRENT_BINARY_DIR}" --readobj "${pe_readobj}"
                ${initializer_args}
            COMMAND "${CMAKE_COMMAND}" -E touch "${audit_stamp}"
            DEPENDS "${tool}" "${work}/providers.json" ${image_targets} ${image_files}
                ${pe_INITIALIZERS} VERBATIM)
        add_custom_target(${game}_pe_audit DEPENDS "${audit_stamp}")
        target_sources(${game} PRIVATE "${gen4_common}/overlays/windows/game_overlays.c")
        target_include_directories(${game} PRIVATE "${work}")
        target_link_libraries(${game} PRIVATE ${pe_RESIDENT})
        target_link_options(${game} PRIVATE "@${work}/main.rsp")
        set_property(TARGET ${game} APPEND PROPERTY LINK_DEPENDS "${stamp}")
        add_dependencies(${game} ${game}_pe_audit)
    endfunction()
    get_target_property(sdk_resident nitro_sdk INTERFACE_LINK_LIBRARIES)
    list(REMOVE_ITEM sdk_resident winpthread)
    list(APPEND sdk_resident ntr_windows_host ntr_windows_http ntr_windows_desktop ntr_guest32
        ntr_vulkan_g2 ntr_vulkan_g3 ntr_vulkan_device)
    if(NOT GEN4_GAME STREQUAL "platinum")
        include("${PROJECT_SOURCE_DIR}/compiler/port.cmake")
    endif()

    add_executable(test_g3_raster_rules EXCLUDE_FROM_ALL
        "${gen4_tests}/test_g3_raster_rules.cpp"
        "${ntr_source}/libraries/sim/src/sim_vars.c")
    target_compile_options(test_g3_raster_rules PRIVATE -UNDEBUG)
    target_include_directories(test_g3_raster_rules PRIVATE "${gen4_common}/graphics/metal")
    target_link_libraries(test_g3_raster_rules PRIVATE nitro_config ntr_vulkan_ds)
    target_link_options(test_g3_raster_rules PRIVATE -static LINKER:--gc-sections)

else()
    message(FATAL_ERROR "Unknown GEN4_STAGE '${GEN4_STAGE}'")
endif()
