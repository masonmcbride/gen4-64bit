# Native overlay identities are derived from the original ARM9 linker manifest.
# Preserve all IDs; never collapse SDK_PORT overlay references to zero.
set(hg_overlay_count 0)
set(hg_overlay_header_text
    "#ifndef HG_NATIVE_OVERLAY_IDS_H\n#define HG_NATIVE_OVERLAY_IDS_H\n#include <cw/function_target.h>\n#include <nitro/fs/file.h>\n#include <nitro/fs/overlay.h>\n#undef FS_OVERLAY_ID\n#define FS_OVERLAY_ID(name) HG_OVERLAY_ID_##name\n")

foreach(hg_name IN LISTS hg_overlay_names)
    if(hg_name MATCHES "^OVY_([0-9]+)$")
        if(NOT "${CMAKE_MATCH_1}" STREQUAL "${hg_overlay_count}")
            message(FATAL_ERROR "Original overlay ID mismatch: ${hg_name}")
        endif()
    endif()

    string(APPEND hg_overlay_header_text
        "#define HG_OVERLAY_ID_${hg_name} ${hg_overlay_count}\n")
    math(EXPR hg_overlay_count "${hg_overlay_count} + 1")
endforeach()

if(NOT hg_overlay_count EQUAL 129)
    message(FATAL_ERROR "Expected 129 original overlays, found ${hg_overlay_count}")
endif()

list(GET hg_overlay_names 36 hg_overlay_36)
list(GET hg_overlay_names 60 hg_overlay_60)
if(NOT hg_overlay_36 STREQUAL "OVY_36"
   OR NOT hg_overlay_60 STREQUAL "intro_title")
    message(FATAL_ERROR "Original boot overlay identities changed")
endif()

string(APPEND hg_overlay_header_text "#endif\n")
get_filename_component(hg_overlay_header_dir "${hg_native_overlay_header}" DIRECTORY)
file(MAKE_DIRECTORY "${hg_overlay_header_dir}")
if(EXISTS "${hg_native_overlay_header}")
    file(READ "${hg_native_overlay_header}" hg_previous_header)
endif()
if(NOT "${hg_previous_header}" STREQUAL "${hg_overlay_header_text}")
    file(WRITE "${hg_native_overlay_header}" "${hg_overlay_header_text}")
endif()

