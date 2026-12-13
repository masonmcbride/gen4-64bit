# Incremental Windows integration of the actual Silicon launchers and SDK.
# Strong unresolved engine/renderer providers must fail the link; no substitutes.
find_package(Python3 REQUIRED COMPONENTS Interpreter)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
set(ntr_source "${GEN4_ROOT}/upstream/libntr")
set(gen4_shared "${GEN4_ROOT}/.gen4/common")
file(READ "${GEN4_ROOT}/.gen4/build/sources.lock.json" pins)
string(JSON LIBNTR_COMMIT GET "${pins}" repositories upstream/libntr revision)
string(JSON HEARTGOLD_COMMIT GET "${pins}" repositories upstream/pokeheartgold revision)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${GEN4_BIN}")
add_subdirectory("${ntr_source}/platform/windows" "${CMAKE_BINARY_DIR}/host")
include("${ntr_source}/platform/windows/sdk.cmake")
include("${ntr_source}/platform/windows/simulation.cmake")

# Both references obtain Hash1 from the same guarded SDK source and constants.
set(hg_source "${GEN4_ROOT}/upstream/pokeheartgold")
set(hash_source "${hg_source}/lib/NitroSDK/src/dgt_hash.c")
set(hash_data "${hg_source}/lib/asm/nitro_sdk_data.s")
set(hash_tool "${GEN4_ROOT}/.gen4/heartgold/cmake/native_data_ir.py")
set(hash_output "${GEN4_GENERATED}/sdk/dgt_hash1.c")
add_custom_command(OUTPUT "${hash_output}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hash_tool}" --task native_hash1
        --source "${hash_source}" --asm "${hash_data}" --output "${hash_output}"
    DEPENDS "${hash_tool}" "${hash_source}" "${hash_data}" VERBATIM)
target_sources(ntr_dgt PRIVATE "${hash_output}")
target_include_directories(ntr_dgt PRIVATE "${hg_source}/include/library")

set(mi_source "${hg_source}/lib/NitroSDK/src/mi/mi_memory.c")
set(mi_output "${GEN4_GENERATED}/sdk/mi_clear_fast.c")
set(hg_adapter "${GEN4_ROOT}/.gen4/heartgold/cmake/native_sources.py")
add_custom_command(OUTPUT "${mi_output}"
    COMMAND "${Python3_EXECUTABLE}" -B "${hg_adapter}" --root "${hg_source}"
        --kind native-mi-clear-fast --input "${mi_source}" --output "${mi_output}"
    DEPENDS "${hg_adapter}" "${mi_source}" VERBATIM)
target_sources(ntr_mi PRIVATE "${mi_output}")

if(GEN4_GAME STREQUAL "platinum")
    add_library(gen4_launcher_objects OBJECT hardware_drivers/boot/main.c hardware_drivers/boot/svc_sqrt.c)
    set(cartridge_layout HG_CARTRIDGE_PLATINUM)
else()
    add_library(gen4_launcher_objects OBJECT tests/start_game.c)
    if(GEN4_GAME STREQUAL "heartgold")
        set(cartridge_layout HG_CARTRIDGE_HEARTGOLD)
    endif()
endif()
add_executable(${GEN4_GAME} $<TARGET_OBJECTS:gen4_launcher_objects>)
if(DEFINED cartridge_layout)
    target_sources(gen4_launcher_objects PRIVATE "${ntr_source}/platform/windows/cartridge.c")
    target_compile_definitions(gen4_launcher_objects PRIVATE ${cartridge_layout})
endif()
target_compile_definitions(gen4_launcher_objects PRIVATE HG_GAME_REVISION="${HEARTGOLD_COMMIT}")
if(NOT GEN4_GAME STREQUAL "platinum")
    target_compile_definitions(gen4_launcher_objects PRIVATE
        HG_DEFAULT_FIRMWARE_PATH="local-runtime/${GEN4_GAME}/firmware.bin")
endif()
target_link_libraries(gen4_launcher_objects PRIVATE nitro_sdk ntr_guest32)
target_link_libraries(${GEN4_GAME} PRIVATE nitro_sdk ntr_guest32)
target_link_libraries(${GEN4_GAME} PRIVATE ntr_windows_http)
target_link_options(${GEN4_GAME} PRIVATE -static LINKER:--error-limit=0)
set_target_properties(${GEN4_GAME} PROPERTIES LINKER_LANGUAGE CXX)

include("${GEN4_ROOT}/.gen4/build/cmake/windows-overlays.cmake")
get_target_property(sdk_resident nitro_sdk INTERFACE_LINK_LIBRARIES)
list(REMOVE_ITEM sdk_resident winpthread)
list(APPEND sdk_resident ntr_windows_host ntr_windows_http ntr_windows_desktop ntr_guest32
    ntr_vulkan_g2 ntr_vulkan_g3 ntr_vulkan_device)
include("${PROJECT_SOURCE_DIR}/cmake/windows-engine.cmake")

add_executable(test_g3_raster_rules EXCLUDE_FROM_ALL
    "${GEN4_ROOT}/.gen4/tests/test_g3_raster_rules.cpp"
    "${ntr_source}/libraries/sim/src/sim_vars.c")
target_compile_options(test_g3_raster_rules PRIVATE -UNDEBUG)
target_include_directories(test_g3_raster_rules PRIVATE "${ntr_source}/graphics/metal")
target_link_libraries(test_g3_raster_rules PRIVATE nitro_config ntr_vulkan_ds)
target_link_options(test_g3_raster_rules PRIVATE -static LINKER:--gc-sections)

