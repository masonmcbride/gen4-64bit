find_package(LLVM REQUIRED CONFIG)
if(NOT LLVM_VERSION_MAJOR EQUAL 23)
    message(FATAL_ERROR "guest32-lower requires LLVM 23")
endif()

set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/catalogue.json")
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/catalogue.json" GUEST32_SOURCE_CATALOGUE)
string(JSON GUEST32_RULE_CATALOG GET "${GUEST32_SOURCE_CATALOGUE}" rules)
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/rules_catalog.h" CONTENT
    "// Generated in the selected binary directory. SPDX-License-Identifier: MIT\nstatic constexpr const char *Guest32Rules = R\"G32RULES(@GUEST32_RULE_CATALOG@)G32RULES\";\n" @ONLY)

add_executable(guest32-lower lower.cpp)
set_property(TARGET guest32-lower PROPERTY HG_LLVM_TOOLS_DIR "${LLVM_TOOLS_BINARY_DIR}")
target_include_directories(guest32-lower PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_include_directories(guest32-lower SYSTEM PRIVATE ${LLVM_INCLUDE_DIRS})
target_compile_features(guest32-lower PRIVATE cxx_std_17)
separate_arguments(guest32_definitions NATIVE_COMMAND "${LLVM_DEFINITIONS}")
target_compile_options(guest32-lower PRIVATE ${guest32_definitions})
target_link_libraries(guest32-lower PRIVATE LLVM)
