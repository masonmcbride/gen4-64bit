cmake_minimum_required(VERSION 3.30)
project(platinum_silicon LANGUAGES C CXX)
if(WIN32)
    include("${CMAKE_CURRENT_SOURCE_DIR}/../../.gen4/build/cmake/windows-game.cmake")
    return()
endif()

# One editable DS checkout supplies both the matching and native builds.
set(workspace_lock "${PROJECT_SOURCE_DIR}/../../.gen4/build/sources.lock.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${workspace_lock}")
file(READ "${workspace_lock}" workspace_pins)
string(JSON PLATINUM_COMMIT GET "${workspace_pins}" repositories upstream/pokeplatinum revision)
string(JSON LIBNTR_COMMIT GET "${workspace_pins}" repositories upstream/libntr revision)
set(PLATINUM_SOURCE "${PROJECT_SOURCE_DIR}/../../upstream/pokeplatinum" CACHE PATH
    "Shared Platinum decompilation checkout; never copied into upstream")

if(NOT APPLE OR NOT CMAKE_HOST_SYSTEM_PROCESSOR STREQUAL "arm64")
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

enable_testing()
find_package(Git REQUIRED)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
file(MAKE_DIRECTORY "${PROJECT_SOURCE_DIR}/upstream")
include("${PROJECT_SOURCE_DIR}/../../.gen4/build/cmake/workspace.cmake")
file(REAL_PATH "${PLATINUM_SOURCE}" game_source)
file(REAL_PATH "${PROJECT_SOURCE_DIR}/../../upstream/libntr" ntr_source)

include(cmake/libntr.cmake)

find_library(METAL Metal REQUIRED)
find_library(FOUNDATION Foundation REQUIRED)
add_library(hg_metal_raster STATIC hardware_drivers/metal/metal_raster.mm)
target_include_directories(hg_metal_raster PUBLIC hardware_drivers/metal)
target_compile_features(hg_metal_raster PRIVATE cxx_std_17)
target_compile_options(hg_metal_raster PRIVATE -fobjc-arc)
target_link_libraries(hg_metal_raster PUBLIC "${METAL}" "${FOUNDATION}")

set(shader "${PROJECT_SOURCE_DIR}/hardware_drivers/metal/ds_graphics.metal")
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
include(cmake/libntr_runtime.cmake)

add_executable(test_metal_raster "${gen4_tests}/test_metal_raster.c")
target_link_libraries(test_metal_raster PRIVATE hg_metal_raster)
target_compile_options(test_metal_raster PRIVATE -UNDEBUG)
add_test(NAME real_metal_raster COMMAND test_metal_raster)

add_executable(test_overlay_disk_format "${gen4_tests}/test_overlay_disk_format.c")
target_compile_features(test_overlay_disk_format PRIVATE c_std_11)
target_compile_options(test_overlay_disk_format PRIVATE -UNDEBUG)
add_test(NAME overlay_disk_format COMMAND test_overlay_disk_format)

add_library(overlay_native STATIC hardware_drivers/os/overlay_native.c)
target_include_directories(overlay_native PUBLIC "${ntr_source}/include" "${ntr_source}/platform/common")
target_compile_features(overlay_native PUBLIC c_std_11)
add_library(overlay_native_image SHARED tests/overlay_native_image.c)
add_library(overlay_unsupported_image SHARED tests/overlay_native_image.c)
target_compile_definitions(overlay_unsupported_image PRIVATE UNSUPPORTED_CONSTRUCTOR)
add_executable(test_overlay_native "${gen4_tests}/test_overlay_native.c")
target_compile_options(test_overlay_native PRIVATE -UNDEBUG)
target_link_libraries(test_overlay_native PRIVATE overlay_native)
add_test(NAME native_overlay_lifecycle COMMAND test_overlay_native
    $<TARGET_FILE:overlay_native_image> $<TARGET_FILE:overlay_unsupported_image>)

include(cmake/guest32.cmake)
add_subdirectory(compiler/guest32)
include(cmake/platinum.cmake)

option(PLATINUM_COMPILE_GAME "Compile the original Platinum ARM9 game C images" OFF)
if(PLATINUM_COMPILE_GAME)
    include(cmake/native_game.cmake)
endif()

add_test(NAME workspace_layout COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/../../.gen4/tests/test_dependencies.py")
