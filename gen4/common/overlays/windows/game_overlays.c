/* SPDX-License-Identifier: MIT */
#include "overlay_native.h"
#include <stdio.h>

#define HG_NATIVE_OVERLAY(id) __declspec(dllimport) extern const unsigned HG_NativeOverlay##id##_ID;
#include "windows_overlay_registry.inc"
#undef HG_NATIVE_OVERLAY

static int register_image(unsigned id, const unsigned *anchor)
{
    if (*anchor == id) {
        HG_OverlayImage *image = HG_InspectOverlayImage(anchor);
        if (image && HG_BindOverlayID(id, image))
            return 1;
    }
    fprintf(stderr, "Native PE overlay %u registration failed\n", id);
    return 0;
}

int HG_PrepareGameOverlays(void)
{
#define HG_NATIVE_OVERLAY(id) if (!register_image(id, &HG_NativeOverlay##id##_ID)) return 0;
#include "windows_overlay_registry.inc"
#undef HG_NATIVE_OVERLAY
    return 1;
}
