# The original translation units need only Nitro types and their assertion
# declarations from the Nintendo DS project PCH. Keep assertions enabled.
add_library(platinum_charcode STATIC
    "${game_source}/src/charcode.c"
    "${game_source}/src/charcode_util.c")
target_include_directories(platinum_charcode PUBLIC "${game_source}/include")
target_link_libraries(platinum_charcode PUBLIC nitro_config)
target_compile_definitions(platinum_charcode PRIVATE SDK_DATA_ONLY PM_KEEP_ASSERTS)
target_compile_options(platinum_charcode PRIVATE
    "SHELL:-include nitro/types.h" "SHELL:-include global/assert.h")

add_executable(test_platinum_charcode tests/test_platinum_charcode.c)
target_compile_options(test_platinum_charcode PRIVATE -UNDEBUG)
target_link_libraries(test_platinum_charcode PRIVATE platinum_charcode)
add_test(NAME platinum_charcode COMMAND test_platinum_charcode)

# The freestanding ARM frontend does not ship a libc include tree. The original
# unit has no string.h calls, so its build-only copy omits that one include.
set(charcode_input "${game_source}/src/charcode_util.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${charcode_input}")
file(SHA256 "${charcode_input}" charcode_hash)
if(NOT charcode_hash STREQUAL "aa54f023379504eef807b760bbcef9f1ac12feb25ebcf11334ce89f67f8f54d7")
    message(FATAL_ERROR "Review the guest charcode include adaptation for the new source revision")
endif()
file(READ "${charcode_input}" guest_charcode_source)
string(REPLACE "#include <string.h>\n" "" guest_charcode_source "${guest_charcode_source}")
set(guest_charcode_dir "${PROJECT_BINARY_DIR}/guest32-charcode")
file(CONFIGURE OUTPUT "${guest_charcode_dir}/charcode_util.c" CONTENT "@guest_charcode_source@" @ONLY)
get_target_property(guest_llvm_tools guest32-lower HG_LLVM_TOOLS_DIR)

add_custom_command(OUTPUT "${guest_charcode_dir}/arm.ll"
    COMMAND "${guest_llvm_tools}/clang" --target=armv5te-none-eabi -ffreestanding -fno-builtin -O0
        -fsigned-char -fno-short-enums -Xclang -disable-O0-optnone -Xclang -disable-llvm-passes
        -DSDK_DATA_ONLY -DSDK_32BIT -I "${ntr_source}/include" -I "${game_source}/include"
        -include nitro/types.h -MD -MF "${guest_charcode_dir}/arm.d"
        -S -emit-llvm "${guest_charcode_dir}/charcode_util.c" -o "${guest_charcode_dir}/arm.ll"
    DEPENDS "${guest_charcode_dir}/charcode_util.c"
    DEPFILE "${guest_charcode_dir}/arm.d"
    VERBATIM)
add_custom_command(OUTPUT "${guest_charcode_dir}/charcode.o"
    COMMAND guest32-lower "${guest_charcode_dir}/arm.ll" "${guest_charcode_dir}/arm64.ll"
        --prefix g32_ --entry CharCode_Copy --entry CharCode_Length --entry CharCode_Compare
    COMMAND "${guest_llvm_tools}/clang" --target=arm64-apple-macosx14.0.0 -O2 -c "${guest_charcode_dir}/arm64.ll"
        -o "${guest_charcode_dir}/charcode.o"
    DEPENDS guest32-lower "${guest_charcode_dir}/arm.ll"
    BYPRODUCTS "${guest_charcode_dir}/arm64.ll"
    VERBATIM)
add_executable(test_guest32_charcode tests/test_guest32_charcode.c "${guest_charcode_dir}/charcode.o")
target_compile_options(test_guest32_charcode PRIVATE -UNDEBUG)
target_link_libraries(test_guest32_charcode PRIVATE platinum_charcode)
add_test(NAME guest32_charcode COMMAND test_guest32_charcode)

add_custom_target(source_audit
    COMMAND "${Python3_EXECUTABLE}" -B "${PROJECT_SOURCE_DIR}/cmake/native_image_graph.py"
        "${game_source}" --output "${PROJECT_BINARY_DIR}/logs/source-audit.json"
    VERBATIM)
