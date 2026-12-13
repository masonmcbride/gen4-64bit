cmake_minimum_required(VERSION 3.30)
project(gen4_heartgold_assets LANGUAGES C CXX)
find_package(Python3 REQUIRED COMPONENTS Interpreter)

set(hg_asset_source "${GEN4_ROOT}/.gen4/heartgold")
set(hg_asset_build "${GEN4_OUTPUT_ROOT}")
set(hg_asset_aux "${GEN4_OUTPUT_ROOT}/generated")
set(hg_cmake_dir "${hg_asset_source}/cmake")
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
    set(adapter "${hg_cmake_dir}/native_sources.py")
    add_custom_command(OUTPUT "${output}"
        COMMAND "${Python3_EXECUTABLE}" -B "${adapter}" --root "${game_source}"
            --kind "${kind}" --input "${input}" --output "${output}"
        DEPENDS "${adapter}" "${input}" ${ARGN} VERBATIM)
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

include("${hg_cmake_dir}/heartgold_assets.cmake")
add_custom_target(heartgold_compile_assets DEPENDS ${heartgold_compile_asset_targets})
