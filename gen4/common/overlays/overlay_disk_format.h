#ifndef HG_OVERLAY_DISK_FORMAT_H
#define HG_OVERLAY_DISK_FORMAT_H

#include <stdint.h>
#include <stddef.h>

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

static inline uint32_t HG_ReadLE32(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static inline HGDSOverlayRecord
HG_DecodeOverlayRecord(const uint8_t *p) {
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

static inline uint32_t HG_OverlayCompressedSize(
    HGDSOverlayRecord r
) {
    return r.compressed_and_flags & 0x00ffffffu;
}

static inline uint32_t HG_OverlayFlags(
    HGDSOverlayRecord r
) {
    return r.compressed_and_flags >> 24;
}

#endif
