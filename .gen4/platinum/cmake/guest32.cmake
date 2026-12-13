add_library(guest32 STATIC
    hardware_drivers/guest32/guest32.c
    hardware_drivers/guest32/guest32_overlay.c)
target_include_directories(guest32 PUBLIC hardware_drivers)
target_link_libraries(guest32 PUBLIC overlay_native)

add_executable(test_guest32_overlay_registration "${gen4_tests}/test_guest32_overlay_registration.c")
target_compile_options(test_guest32_overlay_registration PRIVATE -UNDEBUG)
target_link_libraries(test_guest32_overlay_registration PRIVATE guest32)
add_test(NAME guest32_overlay_registration COMMAND test_guest32_overlay_registration)
