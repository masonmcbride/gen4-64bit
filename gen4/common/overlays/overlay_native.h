#ifndef HG_OVERLAY_NATIVE_H
#define HG_OVERLAY_NATIVE_H

#include "../runtime/byte_order.h"
#include <stddef.h>

#ifdef _WIN32
typedef struct {
    uint32_t id, count;
    uintptr_t data, data_end, bss, bss_end, text, text_end, rodata, rodata_end, init, init_end;
} OverlayBounds;
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* ROM table entries stay 32-bit regardless of the host pointer size. */
enum { HG_DS_OVERLAY_RECORD_SIZE = 32 };

typedef struct HGDSOverlayRecord {
    uint32_t id;
    uint32_t ram_address;
    uint32_t ram_size;
    uint32_t bss_size;
    uint32_t sinit_init;
    uint32_t sinit_init_end;
    uint32_t file_id;
    uint32_t compressed_and_flags;
} HGDSOverlayRecord;

static inline HGDSOverlayRecord HG_DecodeOverlayRecord(const uint8_t *p) {
    HGDSOverlayRecord r = {
        HG_ReadLE32(p + 0),
        HG_ReadLE32(p + 4),
        HG_ReadLE32(p + 8),
        HG_ReadLE32(p + 12),
        HG_ReadLE32(p + 16),
        HG_ReadLE32(p + 20),
        HG_ReadLE32(p + 24),
        HG_ReadLE32(p + 28)
    };
    return r;
}

static inline uint32_t HG_OverlayCompressedSize(HGDSOverlayRecord r) {
    return r.compressed_and_flags & 0x00ffffffu;
}

static inline uint32_t HG_OverlayFlags(HGDSOverlayRecord r) {
    return r.compressed_and_flags >> 24;
}

typedef struct HG_OverlayImage HG_OverlayImage;

/* Explicit logical ownership for code consolidated in one host image. Data
 * addresses are resolved guest spans; initial bytes must precede activation.
 * Registration copies all metadata and initial bytes, never guest pointers. */
typedef struct HG_OverlayData {
    void *address;
    const void *initial;
    size_t size;
} HG_OverlayData;
HG_OverlayImage *HG_RegisterResidentOverlay(
    void *arena, const void *const *entries, size_t entry_count,
    const HG_OverlayData *data, size_t data_count,
    void (*start)(void *), void *context);
int HG_OverlayAcceptsArena(const HG_OverlayImage *image, const void *arena);

/* Runtime storage hooks do not replace original image constructors. Hooks run
 * on the serialized overlay execution thread, as do load/start/unload. */
int HG_SetOverlayStorageHooks(HG_OverlayImage *image,
    void (*load)(void *), void (*unload)(void *), void (*release)(void *), void *context);
uint64_t HG_OverlayGeneration(const HG_OverlayImage *image);
int HG_AcquireOverlayEntry(HG_OverlayImage *image, uint64_t generation,
    const void *arena, const void *entry);
void HG_ReleaseOverlayEntry(HG_OverlayImage *image);

#ifdef _WIN32
HG_OverlayImage *HG_InspectLinkedOverlay(const OverlayBounds *bounds);
#endif
HG_OverlayImage *HG_InspectOverlayImage(const void *anchor);
HG_OverlayImage *HG_GetOverlayImage(uint32_t id);
int HG_BindOverlayID(uint32_t id, HG_OverlayImage *image);
int HG_LoadOverlayImage(HG_OverlayImage *image);
int HG_StartOverlayImage(HG_OverlayImage *image);
int HG_UnloadOverlayImage(HG_OverlayImage *image);
int HG_OverlayCanUnload(const HG_OverlayImage *image);
int HG_OverlayIsResident(const HG_OverlayImage *image);
int HG_OverlayOwnsAddress(const HG_OverlayImage *image, const void *address);
int HG_ReleaseOverlayImage(HG_OverlayImage *image);

#ifdef __cplusplus
}
#endif
#endif
