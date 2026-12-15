#include "../common/guest32/guest32.h"
#include "../common/overlays/overlay_native.h"
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
static void *open_image(const char *path) { return LoadLibraryA(path); }
static void *symbol(void *image, const char *name) { return (void *)GetProcAddress(image, name); }
static void close_image(void *image) { assert(FreeLibrary(image)); }
#else
#include <dlfcn.h>
#include <stdlib.h>

/* Resuming the saved caller must never bootstrap a new guest thread. */
void guest32_thread_entry(void *ram, uint32_t code, uint32_t arg) { abort(); }
extern uint32_t guest32_strlen(void *ram, uint32_t address);

static void check_continuation(void *ram, uint32_t context)
{
    const uint32_t stack = G32_MAIN_RAM_BASE + 0x2ff4;
    guest32_OS_InitContext(ram, context, 0x1235, stack);
    assert(g32_load_ram(ram, context, 4, 0) == 0x3f);
    assert(g32_load_ram(ram, context + 56, 4, 0) == stack - 68);
    assert(g32_load_ram(ram, context + 64, 4, 0) == 0x1239);
    assert(g32_load_ram(ram, context + 68, 4, 0) == stack);
    volatile int resumed = 0;
    if (!guest32_OS_SaveContext(ram, context)) {
        assert(!resumed);
        resumed = 1;
        guest32_OS_LoadContext(ram, context);
    }
    assert(resumed == 1);
}
static void *open_image(const char *path) { return dlopen(path, RTLD_NOW | RTLD_LOCAL); }
static void *symbol(void *image, const char *name) { return dlsym(image, name); }
/* Keep Mach-O image mappings alive through process termination. */
static void close_image(void *image) { (void)image; }
#endif

static int initializer_calls;
static void observe(void) { ++initializer_calls; }
static void resident_a(void) {}
static void resident_b(void) {}
static void resident_start(void *context) { ++*(unsigned *)context; }

static void resident_lifecycle(void)
{
    unsigned arena, other_arena, state = 99, initial_a = 7, initial_b = 8, starts = 0;
    const void *a_entries[] = {resident_a}, *b_entries[] = {resident_b};
    HG_OverlayData a_data = {&state, &initial_a, sizeof(state)};
    HG_OverlayData b_data = {&state, &initial_b, sizeof(state)};
    HG_OverlayImage *a = HG_RegisterResidentOverlay(&arena, a_entries, 1, &a_data, 1, resident_start, &starts);
    HG_OverlayImage *b = HG_RegisterResidentOverlay(&arena, b_entries, 1, &b_data, 1, NULL, NULL);
    assert(a && b && state == 99);
    assert(HG_BindOverlayID(1000, a) && HG_BindOverlayID(1001, b));
    assert(!HG_RegisterResidentOverlay(&arena, a_entries, 1, NULL, 0, NULL, NULL));
    assert(HG_OverlayAcceptsArena(a, &arena) && !HG_OverlayAcceptsArena(a, &other_arena));
    assert(HG_OverlayOwnsAddress(a, resident_a) && !HG_OverlayOwnsAddress(a, resident_b));
    assert(!HG_OverlayOwnsAddress(a, (const char *)a_entries[0] + 1));
    assert(HG_LoadOverlayImage(a) && state == 7);
    assert(!HG_LoadOverlayImage(b) && errno == EBUSY && state == 7);
    assert(HG_StartOverlayImage(a) && starts == 1);
    state = 42;
    assert(HG_UnloadOverlayImage(a) && !HG_OverlayIsResident(a));
    assert(HG_LoadOverlayImage(b) && state == 8 && HG_StartOverlayImage(b));
    assert(!HG_LoadOverlayImage(a) && errno == EBUSY);
    assert(HG_UnloadOverlayImage(b));
    assert(HG_LoadOverlayImage(a) && state == 7 && HG_StartOverlayImage(a) && starts == 2);
    assert(HG_UnloadOverlayImage(a));
    assert(HG_ReleaseOverlayImage(a) && HG_ReleaseOverlayImage(b));
}

static void active_entries(void)
{
    unsigned arena, state = 99, initial = 7;
    const void *entries[] = {resident_a};
    HG_OverlayData data = {&state, &initial, sizeof state};
    HG_OverlayImage *a = HG_RegisterResidentOverlay(&arena, entries, 1, &data, 1, NULL, NULL);
    assert(a && HG_BindOverlayID(39, a) && HG_LoadOverlayImage(a));
    assert(state == 7 && HG_StartOverlayImage(a));
    uint64_t generation = HG_OverlayGeneration(a);
    assert(HG_AcquireOverlayEntry(a, generation, &arena, resident_a));
    assert(!HG_UnloadOverlayImage(a) && errno == EBUSY);
    HG_ReleaseOverlayEntry(a);
    assert(HG_UnloadOverlayImage(a));
    state = 88;
    assert(HG_LoadOverlayImage(a) && state == 7 && HG_StartOverlayImage(a));
    assert(!HG_AcquireOverlayEntry(a, generation, &arena, resident_a));
    assert(HG_UnloadOverlayImage(a) && HG_ReleaseOverlayImage(a));
}

static void native_images(const char *valid, const char *invalid)
{
    active_entries();
    resident_lifecycle();
    assert(!HG_InspectOverlayImage(NULL) && errno == ENOENT);
    assert(!HG_InspectOverlayImage(&initializer_calls) && errno == ENOTSUP);
    void *library = open_image(valid);
    assert(library);
    int *initialized = symbol(library, "overlay_initialized");
    int *bss = symbol(library, "overlay_bss");
    void (*set_observer)(void (*)(void)) = symbol(library, "overlay_set_observer");
    const struct { int (*callback)(void); } *template = symbol(library, "overlay_template");
    int (*callback)(void) = symbol(library, "overlay_callback");
    assert(initialized && bss && template && set_observer && callback);
#ifndef _WIN32
    assert((uintptr_t)initialized > UINT32_MAX);
#endif
    assert(*initialized == 0x12345678 && *bss == 0);
    HG_OverlayImage *image = HG_InspectOverlayImage(initialized);
    assert(image);
    assert(!HG_InspectOverlayImage(initialized) && errno == EEXIST);
    assert(!HG_StartOverlayImage(image));
    assert(!HG_UnloadOverlayImage(image));
    assert(HG_OverlayOwnsAddress(image, initialized));
    assert(HG_OverlayOwnsAddress(image, template));
    assert(HG_OverlayOwnsAddress(image, template->callback));
    assert(!HG_OverlayOwnsAddress(image, &initializer_calls));
    assert(!HG_OverlayOwnsAddress(image, NULL));
    for (int cycle = 0; cycle < 4; ++cycle) {
        const void *queued = template;
        assert(HG_LoadOverlayImage(image));
        assert(*initialized == 0x12345678 && *bss == 0);
        assert(!HG_LoadOverlayImage(image));
        assert(!HG_ReleaseOverlayImage(image));
        set_observer(observe);
        assert(HG_StartOverlayImage(image));
        assert(initializer_calls == cycle + 1 && *bss == 1);
        assert(!HG_StartOverlayImage(image));
        assert(template->callback() == 0x12345679);
        assert(callback() == 0x12345679);
        *initialized = 23;
        *bss = 17;
        assert(HG_UnloadOverlayImage(image));
        assert(queued == symbol(library, "overlay_template"));
        assert(!HG_UnloadOverlayImage(image));
    }
    assert(HG_ReleaseOverlayImage(image));
    close_image(library);
    void *unsupported = open_image(invalid);
    assert(unsupported);
    initialized = symbol(unsupported, "overlay_initialized");
    assert(initialized);
    errno = 0;
    assert(!HG_InspectOverlayImage(initialized) && errno == ENOTSUP);
    close_image(unsupported);
    puts("Native overlay lifecycle, ownership and generations passed");
}

static void guest_images(void)
{
    const uint32_t addr = G32_MAIN_RAM_BASE + 0x1000;
    void *ram = g32_create_ds(G32_MAIN_RAM_BASE + 0x3000);
    assert(ram);

    unsigned char *memory = g32_resolve(ram, addr, 4, 0);
    assert((uintptr_t)memory > UINT32_MAX);

    const unsigned char initial_a[4] = {1, 2, 3, 4};
    const unsigned char initial_b[4] = {5, 6, 7, 8};
    const G32_OverlaySection section_a = {addr, 4, initial_a};
    const G32_OverlaySection section_b = {addr, 4, initial_b};
    const void *entries_a[] = {(const void *)resident_a};
    const void *entries_b[] = {(const void *)resident_b};

    HG_OverlayImage *a = g32_register_guest_overlay(
        ram, 39, entries_a, 1, &section_a, 1);
    HG_OverlayImage *b = g32_register_guest_overlay(
        ram, 44, entries_b, 1, &section_b, 1);
    assert(a && b);

    assert(HG_GetOverlayImage(39) == a);
    assert(HG_GetOverlayImage(44) == b);
    assert(HG_OverlayAcceptsArena(a, ram));
    assert(HG_OverlayOwnsAddress(a, resident_a));
    assert(!HG_OverlayOwnsAddress(a, resident_b));

    assert(!g32_register_guest_overlay(
        ram, 39, entries_a, 1, &section_a, 1));
    assert(errno == EEXIST);

    assert(HG_LoadOverlayImage(a));
    assert(memcmp(memory, initial_a, 4) == 0);
    assert(!HG_LoadOverlayImage(b));
    assert(errno == EBUSY);

    assert(HG_StartOverlayImage(a));
    g32_check_code_image(ram, 0x10000, 39, resident_a);

#ifndef _WIN32
    memcpy(memory, "DS4", 4);
    assert(guest32_strlen(ram, addr) == 3);
#endif
    memset(memory, 99, 4);
    assert(HG_UnloadOverlayImage(a));

    assert(HG_LoadOverlayImage(b));
    assert(memcmp(memory, initial_b, 4) == 0);
    assert(HG_StartOverlayImage(b));
    assert(HG_UnloadOverlayImage(b));

    assert(HG_LoadOverlayImage(a));
    assert(memcmp(memory, initial_a, 4) == 0);
    assert(HG_UnloadOverlayImage(a));

    assert(HG_ReleaseOverlayImage(a));
    assert(HG_ReleaseOverlayImage(b));
#ifndef _WIN32
    check_continuation(ram, addr + 256);
#endif
    g32_destroy(ram);

    puts("Guest32 overlay registration and lifecycle passed");
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "guest")) guest_images();
    else if (argc == 4 && !strcmp(argv[1], "native")) native_images(argv[2], argv[3]);
    else return 2;
    return 0;
}
