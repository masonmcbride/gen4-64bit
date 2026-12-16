/* SPDX-License-Identifier: MIT */
#include "overlay_native.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include "windows/overlay_registry.h"
#else
#include <dlfcn.h>
#define HG_NATIVE_OVERLAY(id) extern const unsigned HG_NativeOverlay##id##_ID;
#include "registry.inc"
#undef HG_NATIVE_OVERLAY
#endif

int HG_PrepareGameOverlays(void);

#ifndef _WIN32
/* Image -1 is the executable. Keep the original DS indices for overlays,
 * including holes for images that were never linked. */
static const void *image_base(int id)
{
    static const void *const anchors[] = {
        [0] = &HG_PrepareGameOverlays,
#define HG_NATIVE_OVERLAY(id) [(id) + 1] = &HG_NativeOverlay##id##_ID,
#include "registry.inc"
#undef HG_NATIVE_OVERLAY
    };
    static const void *bases[sizeof anchors / sizeof *anchors];
    size_t index = id == -1 ? 0 : (size_t)id + 1;
    if (index >= sizeof anchors / sizeof *anchors || !anchors[index]) return NULL;
    if (!bases[index]) {
        Dl_info info;
        if (!dladdr(anchors[index], &info)) return NULL;
        bases[index] = info.dli_fbase;
    }
    return bases[index];
}

static int owns_symbol(int provider, const char *name, void *resolved)
{
    if (provider == -2) return 1;  /* libSystem is checked against the bound slot. */
    if (provider == -6) {
        /* libc++ may reexport symbols implemented in libc++abi. */
        void *library = dlopen("/usr/lib/libc++.1.dylib", RTLD_LAZY | RTLD_LOCAL);
        if (!library) return 0;
        void *exported = dlsym(library, name);
        dlclose(library);
        return exported == resolved;
    }
    Dl_info actual;
    const void *base = image_base(provider);
    return base && dladdr(resolved, &actual) && actual.dli_fbase == base;
}

static int system_variant(int importer, const char *name, uintptr_t slot, void *resolved)
{
    /* dyld may select an optimized implementation in the same system image. */
    static unsigned reported;
    Dl_info bound, lookup;
    if (!slot || !dladdr((void *)slot, &bound) || !dladdr(resolved, &lookup) ||
        !bound.dli_fbase || bound.dli_fbase != lookup.dli_fbase) return 0;
    if (reported++ < 8) {
        fprintf(stderr, "HG_SYSTEM_BIND_VARIANT image=%d symbol=%s lookup=%p bound=%p library=%s\n",
                importer, name, resolved, (void *)slot, bound.dli_fname ? bound.dli_fname : "?");
    }
    return 1;
}

typedef struct {
    int importer, provider;
    const char *name;
    uintptr_t offset, addend;
} Binding;

static int verify_bindings(void)
{
    /* The linker groups slots by provider and symbol. Resolve once per group,
     * but read and compare every individual dyld binding before registration. */
    static const Binding bindings[] = {
#define HG_NATIVE_BINDING(image, offset, name, provider, addend) {image, provider, name, offset, addend},
#include "bindings.inc"
#undef HG_NATIVE_BINDING
    };
    const Binding *previous = NULL;
    void *resolved = NULL;
    for (size_t i = 0; i < sizeof bindings / sizeof *bindings; ++i) {
        const Binding *b = &bindings[i];
        const char *source = image_base(b->importer);
        uintptr_t slot = 0;
        if (!source) goto fail;
        memcpy(&slot, source + b->offset, sizeof slot);
        if (!previous || b->provider != previous->provider || strcmp(b->name, previous->name)) {
            resolved = dlsym(RTLD_DEFAULT, b->name);
            if (!resolved || !owns_symbol(b->provider, b->name, resolved)) goto fail;
            previous = b;
        }
        if (slot == (uintptr_t)resolved + b->addend) continue;
        if (b->provider == -2 && !b->addend && system_variant(b->importer, b->name, slot, resolved))
            continue;
fail:
        fprintf(stderr, "HG_BINDING_FAILURE image=%d symbol=%s provider=%d offset=0x%lx "
                "addend=0x%lx resolved=%p slot=0x%lx expected=0x%lx\n",
                b->importer, b->name, b->provider, (unsigned long)b->offset, (unsigned long)b->addend,
                resolved, (unsigned long)slot, (unsigned long)((uintptr_t)resolved + b->addend));
        fflush(stderr);
        errno = ENOEXEC;
        return 0;
    }
    return 1;
}
#endif

/* FS activates each image separately, after the host has verified its bindings. */
int HG_PrepareGameOverlays(void)
{
#ifndef _WIN32
    if (!verify_bindings()) return 0;
    const struct { unsigned id; const unsigned *anchor; } images[] = {
#define HG_NATIVE_OVERLAY(id) { id, &HG_NativeOverlay##id##_ID },
#include "registry.inc"
#undef HG_NATIVE_OVERLAY
    };
    for (size_t i = 0; i < sizeof(images) / sizeof(images[0]); ++i) {
        unsigned id = images[i].id;
        HG_OverlayImage *image = *images[i].anchor == id ? HG_InspectOverlayImage(images[i].anchor) : NULL;
#else
    for (size_t i = 0; i < sizeof(overlays) / sizeof(overlays[0]); ++i) {
        unsigned id = overlays[i].id;
        HG_OverlayImage *image = HG_InspectLinkedOverlay(&overlays[i]);
#endif
        if (!image || !HG_BindOverlayID(id, image)) {
            if (image) HG_ReleaseOverlayImage(image);
            fprintf(stderr, "Native overlay %u registration failed\n", id);
            return 0;
        }
    }
    return 1;
}
