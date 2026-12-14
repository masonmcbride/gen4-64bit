cmake_minimum_required(VERSION 3.24)
project(Guest32 LANGUAGES C CXX)
find_package(LLVM REQUIRED CONFIG)
find_package(Python3 REQUIRED COMPONENTS Interpreter)
gen4_guest_compiler()

set(abi_catalogue "${CMAKE_CURRENT_SOURCE_DIR}/catalogue.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${abi_catalogue}")
file(READ "${abi_catalogue}" catalogue)
string(JSON dwc_abi GET "${catalogue}" dwc_abi)
file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/guest32-abi/dwc.json" CONTENT "${dwc_abi}\n")

separate_arguments(guest32_definitions NATIVE_COMMAND "${LLVM_DEFINITIONS}")
find_package(Clang REQUIRED CONFIG HINTS "${LLVM_INSTALL_PREFIX}/lib/cmake/clang")
add_executable(guest32-codegen codegen.cpp)
target_compile_features(guest32-codegen PRIVATE cxx_std_17)
target_include_directories(guest32-codegen SYSTEM PRIVATE ${LLVM_INCLUDE_DIRS} ${CLANG_INCLUDE_DIRS})
target_compile_options(guest32-codegen PRIVATE ${guest32_definitions})
if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    target_compile_options(guest32-codegen PRIVATE -O2)
endif()
target_compile_definitions(guest32-codegen PRIVATE HG_CLANG_EXECUTABLE="${LLVM_TOOLS_BINARY_DIR}/clang")
target_link_libraries(guest32-codegen PRIVATE clang-cpp LLVM)
# Shared compiler libraries are explicit receipt inputs, not runtime discovery.
file(GENERATE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/codegen-inputs.json" CONTENT
    "{\"version\":1,\"compiler\":\"${LLVM_TOOLS_BINARY_DIR}/clang\",\"libraries\":[\"$<TARGET_FILE:clang-cpp>\",\"$<TARGET_FILE:LLVM>\"]}\n")
add_executable(native-object-launcher native_object.cpp)
target_compile_features(native-object-launcher PRIVATE cxx_std_17)
if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    target_compile_options(native-object-launcher PRIVATE -O2)
endif()
target_include_directories(native-object-launcher SYSTEM PRIVATE
    "${gen4_upstream}/pokeheartgold/tools/jsonproc")
if(NOT TARGET gen4_checks)
    include("${gen4_tests}/checks.cmake")
endif()
add_dependencies(gen4_checks guest32-lower)

gen4_check(compiler guest32_regression COMMAND "${Python3_EXECUTABLE}" -B
    "${hg_tests}/test_guest32_compiler.py"
    --build "${CMAKE_CURRENT_BINARY_DIR}"
    --llvm-config "${LLVM_TOOLS_BINARY_DIR}/llvm-config"
    --lowerer "$<TARGET_FILE:guest32-lower>")
