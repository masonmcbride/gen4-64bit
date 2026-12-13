#include "../../upstream/libntr/platform/macos/overlay_disk_format.h"
#include <assert.h>
#include <stdio.h>

static void write32(uint8_t *p, uint32_t v) {
    for (unsigned i = 0; i < 4; ++i)
        p[i] = (uint8_t)(v >> (8 * i));
}

int main(void) {
    uint8_t disk[2 * HG_DS_OVERLAY_RECORD_SIZE] = {0};

    write32(disk + 0, 46);
    write32(disk + 4, 0x02010000);
    write32(disk + 8, 0x1234);
    write32(disk + 12, 0x200);
    write32(disk + 16, 0x02011000);
    write32(disk + 20, 0x02011008);
    write32(disk + 24, 999);
    write32(disk + 28, 0x03000180);

    write32(disk + 32, 47);
    write32(disk + 36, 0x027ffff0);

    HGDSOverlayRecord a = HG_DecodeOverlayRecord(disk);
    HGDSOverlayRecord b = HG_DecodeOverlayRecord(disk + 32);

    assert(sizeof(HGDSOverlayRecord) == 32);
    assert(a.id == 46);
    assert(a.ram_address == 0x02010000);
    assert(a.ram_size == 0x1234);
    assert(a.bss_size == 0x200);
    assert(a.sinit_init == 0x02011000);
    assert(a.sinit_init_end == 0x02011008);
    assert(a.file_id == 999);
    assert(HG_OverlayCompressedSize(a) == 0x180);
    assert(HG_OverlayFlags(a) == 3);
    assert(b.id == 47);
    assert(b.ram_address == 0x027ffff0);

    puts("PASS: two 32-byte DS overlay records decoded");
    puts("PASS: original field offsets and little-endian values");
    puts("PASS: compressed size and flags separated");
    return 0;
}
