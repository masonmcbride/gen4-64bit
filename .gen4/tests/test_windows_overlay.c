#define WIN32_LEAN_AND_MEAN
#include "overlay_native.h"
#include <assert.h>
#include <errno.h>
#include <ntr_host.h>
#include <stdio.h>
#include <windows.h>
static void resident(void) {}
int main(int argc, char **argv) {
  assert(argc == 3);
  unsigned arena, state = 99, initial = 7;
  const void *entries[] = {resident};
  HG_OverlayData data = {&state, &initial, sizeof state};
  HG_OverlayImage *a =
      HG_RegisterResidentOverlay(&arena, entries, 1, &data, 1, NULL, NULL);
  assert(a && HG_BindOverlayID(39, a) && HG_LoadOverlayImage(a));
  assert(state == 7 && HG_StartOverlayImage(a));
  uint64_t generation = HG_OverlayGeneration(a);
  assert(HG_AcquireOverlayEntry(a, generation, &arena, resident));
  assert(!HG_UnloadOverlayImage(a) && errno == EBUSY);
  HG_ReleaseOverlayEntry(a);
  assert(HG_UnloadOverlayImage(a));
  state = 88;
  assert(HG_LoadOverlayImage(a) && state == 7 && HG_StartOverlayImage(a));
  assert(!HG_AcquireOverlayEntry(a, generation, &arena, resident));
  assert(HG_UnloadOverlayImage(a) && HG_ReleaseOverlayImage(a));
  HMODULE library = LoadLibraryA(argv[1]);
  assert(library);
  int *initialized = (void *)GetProcAddress(library, "overlay_initialized");
  int *bss = (void *)GetProcAddress(library, "overlay_bss");
  int (*callback)(void) = (void *)GetProcAddress(library, "overlay_callback");
  assert(initialized && bss && callback && *bss == 0);
  HG_OverlayImage *image = HG_InspectOverlayImage(initialized);
  assert(image);
  assert(!HG_InspectOverlayImage(initialized) && errno == EEXIST);
  for (int cycle = 0; cycle < 4; ++cycle) {
    assert(HG_LoadOverlayImage(image));
    assert(*initialized == 0x12345678 && *bss == 0);
    assert(HG_StartOverlayImage(image) && *bss == 1 &&
           callback() == 0x12345679);
    *initialized = 23;
    *bss = 17;
    assert(HG_UnloadOverlayImage(image));
  }
  assert(HG_ReleaseOverlayImage(image));
  assert(FreeLibrary(library));
  library = LoadLibraryA(argv[2]);
  assert(library);
  initialized = (void *)GetProcAddress(library, "overlay_initialized");
  assert(initialized && !HG_InspectOverlayImage(initialized) &&
         errno == ENOTSUP);
  assert(FreeLibrary(library));
  puts("Windows resident and PE overlay state, constructors, ownership, "
       "generations: PASS");
  return 0;
}
