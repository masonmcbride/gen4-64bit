#include "archive.h"

#include <nitro.h>
#include <nitro/mb.h>
#include <ntr_host.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);
extern char *gWifiSetupMessageBankPaths[];
extern char *gWifiSetupFontPaths[];
extern char *gWifiSetupWhStateNames[];
extern void WifiSetupArchive_Load(void);
extern void WifiSetupArchive_Unload(void);
extern void WifiSetupHeap_Init(void *heap);
extern void WifiSetupHeap_Destroy(void);
extern void *WifiSetupFile_Load(const char *path, u32 *size, int alignment);
extern void WifiSetupFile_Free(void *data);

static u32 ReadLE32(const u8 *bytes) {
    return (u32)bytes[0] | ((u32)bytes[1] << 8) | ((u32)bytes[2] << 16) | ((u32)bytes[3] << 24);
}

static void CompareFiles(FSArchive *archive, const u8 *reference, u32 length, u8 *buffer) {
    FSFileID first;
    assert(FS_ConvertPathToFileID(&first, "dwc:/char/eb2Ap.nsc.l"));
    assert(first.arc == archive && first.file_id == 0);
    assert(FS_ConvertPathToFileID(&first, "char/eb2Ap.nsc.l"));
    assert(first.arc == archive && first.file_id == 0);
    assert((uintptr_t)gWifiSetupMessageBankPaths[1] > UINT32_MAX);
    assert(strcmp(gWifiSetupMessageBankPaths[1], "msg/eng.bmg.l") == 0);
    assert(FS_ConvertPathToFileID(&first, gWifiSetupMessageBankPaths[1]));
    assert(first.arc == archive);
    assert(FS_ConvertPathToFileID(&first, gWifiSetupFontPaths[0]));
    assert(first.arc == archive);
    assert(strcmp(gWifiSetupWhStateNames[0], "DWCi_MOV_WH_SYSSTATE_STOP") == 0);
    assert(strcmp(gWifiSetupWhStateNames[55], "DWCi_MOV_WH_ERRCODE_NO_RADIO") == 0);

    u32 fat = ReadLE32(reference + 8);
    u32 fat_size = ReadLE32(reference + 12);
    assert(fat_size == 394 * 8 && fat + fat_size <= length);
    for (u32 i = 0; i < fat_size / 8; ++i) {
        u32 top = ReadLE32(reference + fat + i * 8);
        u32 bottom = ReadLE32(reference + fat + i * 8 + 4);
        assert(top <= bottom && bottom <= length);

        FSFile file;
        FS_InitFile(&file);
        FSFileID id = {.arc = archive, .file_id = i};
        assert(FS_OpenFileFast(&file, id));
        u32 size = bottom - top;
        assert(FS_GetLength(&file) == size);
        assert(FS_ReadFileAsync(&file, buffer, size) == (s32)size);
        assert(FS_WaitAsync(&file));
        assert(memcmp(reference + top, buffer, size) == 0);
        assert(FS_CloseFile(&file));
    }
}

static void CheckDownloadSegment(void) {
    FSFile child;
    FS_InitFile(&child);
    assert(FS_OpenFile(&child, "dwc:/move/child.srl"));
    u8 header[0x160];
    assert(FS_ReadFile(&child, header, sizeof header) == sizeof header);
    assert(FS_SeekFile(&child, 0, FS_SEEK_SET));
    u32 size = MB_GetSegmentLength(&child);
    assert(size >= ReadLE32(header + 0x2c) + ReadLE32(header + 0x3c) + sizeof header);
    assert(FS_GetPosition(&child) == 0);
    void *segment = malloc(size);
    assert(segment && (uintptr_t)segment > UINT32_MAX);
    assert(MB_ReadSegment(&child, segment, size));
    assert(memcmp(segment, header, sizeof header) == 0);
    assert(FS_GetPosition(&child) == 0);
    assert(FS_CloseFile(&child));
    free(segment);
}

int main(int argc, char **argv) {
    assert(argc == 3);
    u32 oam[10] = {0};
    MIi_CpuClearFast(0x200, oam, 9 * sizeof(u32));
    for (unsigned i = 0; i < 9; ++i) {
        assert(oam[i] == 0x200);
    }
    assert(oam[9] == 0);

    FILE *source = fopen(argv[2], "rb");
    assert(source);
    assert(fseek(source, 0, SEEK_END) == 0);
    long length = ftell(source);
    assert(length == 929852);
    assert(fseek(source, 0, SEEK_SET) == 0);
    u8 *reference = malloc(length);
    u8 *buffer = malloc(length);
    assert(reference && buffer && (uintptr_t)buffer > UINT32_MAX);
    assert(fread(reference, 1, length, source) == (size_t)length);
    assert(fclose(source) == 0);

    assert(HG_CartridgeInitialize(argv[1], (void *)HW_ROM_HEADER_BUF));
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
    SIM_pxiInit();
    assert(HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL));
    assert(HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL));
    OS_Init();
    FS_Init(FS_DMA_NOT_USE);

    PlatinumWfcArchive archive;
    assert(PlatinumWfcArchive_Mount(&archive));
    assert(archive.length == length);
    assert(!PlatinumWfcArchive_Mount(&archive));
    PlatinumWfcArchive duplicate;
    assert(!PlatinumWfcArchive_Mount(&duplicate));
    assert(FS_ChangeDir("dwc:/"));
    CompareFiles(&archive.fs, reference, length, buffer);
    PlatinumWfcArchive_Unmount(&archive);
    assert(!FS_FindArchive("dwc", 3));

    void *heap = aligned_alloc(32, 0x40000);
    assert(heap && (uintptr_t)heap > UINT32_MAX);
    u32 first_file = ReadLE32(reference + ReadLE32(reference + 8));
    u32 decoded_size = ReadLE32(reference + first_file) >> 8;
    u8 *decoded = malloc(decoded_size);
    assert(decoded);
    MI_UncompressLZ8(reference + first_file, decoded);
    for (unsigned cycle = 0; cycle < 2; ++cycle) {
        WifiSetupHeap_Init(heap);
        WifiSetupArchive_Load();
        FSArchive *fs = FS_FindArchive("dwc", 3);
        assert(fs && FS_IsArchiveTableLoaded(fs));
        assert((uintptr_t)fs->load_mem > UINT32_MAX);
        CompareFiles(fs, reference, length, buffer);
        CheckDownloadSegment();
        for (unsigned i = 0; i < 48; ++i) {
            u32 size;
            void *data = WifiSetupFile_Load("char/eb2Ap.nsc.l", &size, 4);
            assert(data && size == decoded_size);
            assert(memcmp(decoded, data, size) == 0);
            WifiSetupFile_Free(data);
        }
        WifiSetupArchive_Unload();
        assert(!FS_FindArchive("dwc", 3));
        WifiSetupHeap_Destroy();
    }
    FSFile file;
    FS_InitFile(&file);
    assert(FS_OpenFile(&file, "dwc/utility.bin"));
    assert(FS_CloseFile(&file));

    CARD_WaitRomAsync();
    HG_CartridgeShutdown();
    free(decoded);
    free(heap);
    free(buffer);
    free(reference);
    puts("PASS Wi-Fi setup cartridge archive: 394 files read with ROM and cached tables");
}
