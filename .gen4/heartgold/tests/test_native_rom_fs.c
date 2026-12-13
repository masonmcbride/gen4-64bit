/* Exercise native ROM completion through the real SDK FS and CARD providers. */
#include <nitro.h>
#include <ntr_host.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern FSArchive fsi_arc_rom;
extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);

static void put32(unsigned char *p, u32 n) {
    for (unsigned i = 0; i < 4; ++i) p[i] = n >> (i * 8);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    char path[4096];
    assert(snprintf(path, sizeof path, "%s/rom-fs-XXXXXX", argv[1]) < sizeof path);
    int fd = mkstemp(path);
    assert(fd >= 0);
    unsigned char rom[16384] = {0};
    memcpy(rom + 12, "ADAJ01", 6);
    put32(rom + 0x40, 0x200); put32(rom + 0x44, 2902);
    put32(rom + 0x48, 0x1000); put32(rom + 0x4c, 3072);
    put32(rom + 0x1000, 0x2000); put32(rom + 0x1004, 0x2100);
    for (unsigned i = 0; i < 256; ++i) rom[0x2000 + i] = i ^ 0xa5;
    assert(write(fd, rom, sizeof rom) == sizeof rom);
    close(fd);
    assert(HG_CartridgeInitialize(path, (void *)HW_ROM_HEADER_BUF));
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
    SIM_pxiInit();
    assert(HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL));
    assert(HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL));
    OS_Init();
    FS_Init(1);
    unsigned char *data = malloc(512);
    assert(data && (uintptr_t)data > UINT32_MAX);
    FSFileID id = {.arc = &fsi_arc_rom, .file_id = 0};
    for (unsigned cycle = 0; cycle < 8; ++cycle) {
        FSFile file;
        FS_InitFile(&file);
        assert(FS_OpenFileFast(&file, id));
        assert(FS_ReadFileAsync(&file, data, 32) == 32);
        assert(!FS_IsBusy(&file));
        assert(FS_WaitAsync(&file));
        assert(FS_GetPosition(&file) == 32);
        assert(FS_ReadFile(&file, data + 32, 32) == 32);
        assert(FS_ReadFileAsync(&file, data + 64, 448) == 192);
        assert(!FS_IsBusy(&file) && FS_WaitAsync(&file));
        assert(FS_GetPosition(&file) == 256);
        assert(!memcmp(data, rom + 0x2000, 256));
        assert(FS_ReadFile(&file, data, 32) == 0);
        assert(FS_CloseFile(&file));
    }
    free(data);
    CARD_WaitRomAsync();
    HG_CartridgeShutdown();
    assert(unlink(path) == 0);
    puts("PASS native ROM: immediate async completion, mixed reads, EOF, high pointers, reopen");
}
