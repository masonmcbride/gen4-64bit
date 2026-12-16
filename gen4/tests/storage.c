/* SPDX-License-Identifier: MIT */
#include <ntr_host.h>
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../common/runtime/image_file.h"
#ifdef _WIN32
#include "../common/guest32/guest32.h"
#else
#include <nitro.h>
#include <unistd.h>
#include <fcntl.h>
#include "overlay_native.h"

static int temporary_file(const char *dir, char *path, size_t size)
{
    int length = snprintf(path, size, "%s/storage-XXXXXX", dir);
    assert(length > 0 && (size_t)length < size);
    int fd = mkstemp(path);
    assert(fd >= 0);
    return fd;
}

#endif

static void put32(uint8_t *p, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        p[i] = (uint8_t)(value >> (i * 8));
}

static void cartridge_header(uint8_t *rom, uint32_t fat)
{
    put32(rom + 0x40, 0x200);
    put32(rom + 0x48, fat);
#ifdef HG_CARTRIDGE_PLATINUM
    memcpy(rom + 12, "CPUE01", 6);
    put32(rom + 0x44, 7092);
    put32(rom + 0x4c, 3696);
    put32(rom + 0x50, 0x3000);
    put32(rom + 0x54, 3904);
#else
    memcpy(rom + 12, "ADAJ01", 6);
    put32(rom + 0x44, 2902);
    put32(rom + 0x4c, 3072);
#endif
}

static void write_fixture(const char *path, const void *bytes, size_t count)
{
    FILE *file = fopen(path, "wb");
    assert(file);
    assert(fwrite(bytes, 1, count, file) == count);
    assert(fclose(file) == 0);
}

/* Each invocation owns its synthetic image. The macOS tests also read the
 * source Platinum cartridge through an independent descriptor below. */
int check_cartridge(const char *dir)
{
    char path[4096];
#ifdef _WIN32
    assert(GetTempFileNameA(dir, "ntr", 0, path));
#else
    int fd = temporary_file(dir, path, sizeof path);
    assert(!close(fd));
#endif
    uint8_t bytes[16384] = {0}, header[0x160];
#if defined(HG_CARTRIDGE_PLATINUM) || defined(_WIN32)
    const unsigned fat = 0x2000;
#else
    const unsigned fat = 0xd58;
#endif
    cartridge_header(bytes, fat);
    put32(bytes + 0x50, 0x3000);
    put32(bytes + 0x15c, 12345);
    write_fixture(path, bytes, sizeof bytes);
    HGImageFile cart = {0};
    assert(HG_ImageOpen(&cart, path, HG_IMAGE_ROM, 0));
    assert(!HG_ImageOpen(&cart, path, HG_IMAGE_ROM, 0));
    assert(!HG_ImageTransfer(&cart, 0, header, sizeof header, HG_WRITE));
    assert(HG_ImageTransfer(&cart, 0, header, sizeof header, HG_READ));
    assert(!memcmp(header, bytes, sizeof header));
    assert(!HG_ImageTransfer(&cart, UINT32_MAX, header, 1, HG_READ));
    assert(!HG_ImageTransfer(&cart, sizeof bytes - 1, header, 2, HG_READ));
    assert(!HG_ImageTransfer(&cart, 0, header, SIZE_MAX, HG_READ));
    assert(!HG_ImageTransfer(&cart, 0, NULL, 1, HG_READ));
    assert(HG_ImageTransfer(&cart, sizeof bytes, NULL, 0, HG_READ));
#ifndef _WIN32
    // Win32 opens mapped images with read sharing only.
    assert(truncate(path, 1) == 0);
    assert(!HG_ImageTransfer(&cart, 0, header, sizeof header, HG_READ));
#endif
    HG_ImageClose(&cart);
    assert(!HG_ImageTransfer(&cart, 0, header, 0, HG_READ));
    memset(header, 0xa5, sizeof header);
    write_fixture(path, bytes, 1);
    assert(!HG_CartridgeInitialize(path, header));
    for (size_t i = 0; i < sizeof header; ++i)
        assert(header[i] == 0xa5);

    put32(bytes + fat, 9);
    put32(bytes + fat + 4, 8);
    write_fixture(path, bytes, sizeof bytes);
    assert(!HG_CartridgeInitialize(path, header));
    put32(bytes + fat + 4, 10);
    write_fixture(path, bytes, sizeof bytes);
    assert(HG_CartridgeInitialize(path, header));
    assert(!HG_CartridgeInitialize(path, header));
    assert(!memcmp(header, bytes, sizeof header));
    assert(HG_CartridgeIdentity() == (12345 ^ sizeof bytes));
    HG_CartridgeTransfer(fat, header, sizeof header);
    assert(!memcmp(header, bytes + fat, sizeof header));
#ifdef _WIN32
    void *high = NULL;
    assert(!Gen4_AllocateGuestMemory(&high, 4096, sizeof bytes));
#else
    void *high = malloc(sizeof bytes);
#endif
    assert(high && (uintptr_t)high > UINT32_MAX);
    HG_CartridgeTransfer(0, high, sizeof bytes);
    assert(!memcmp(high, bytes, sizeof bytes));
    HG_CartridgeShutdown();
#ifdef _WIN32
    Gen4_ReleaseGuestMemory(high);
    assert(DeleteFileA(path));
#else
    free(high);
    assert(unlink(path) == 0);
#endif
    puts("Cartridge bounds, malformed extents, header, identity and high-pointer readback passed");
    return 0;
}

int HG_BackupSync(void);

/* Exercise both host implementations against the same disposable save. */
void check_flash(const char *path)
{
    unsigned char bytes[8], input[8];
    HGImageFile fresh = {0};
    for (unsigned attempt = 0; attempt < 2; ++attempt) {
        assert(HG_ImageOpen(&fresh, path, HG_IMAGE_BACKUP, 8192) && fresh.created);
        HG_ImageRollback(&fresh, path);
    }
#ifndef _WIN32
    /* A different file can take the same name while the old handle is live. */
    assert(HG_ImageOpen(&fresh, path, HG_IMAGE_BACKUP, 8192) && fresh.created);
    assert(!unlink(path));
    write_fixture(path, "keep", 4);
    HG_ImageRollback(&fresh, path);
    assert(HG_ImageOpen(&fresh, path, HG_IMAGE_ROM, 0) && fresh.size == 4);
    assert(HG_ImageTransfer(&fresh, 0, bytes, 4, HG_READ) && !memcmp(bytes, "keep", 4));
    HG_ImageClose(&fresh);
    assert(!unlink(path));
#endif
    assert(HG_BackupOpen(path, 8192));
    assert(HG_BackupSize() == 8192);
    assert(!HG_BackupOpen(path, 8192));
    assert(!HG_BackupWrite(8191, "ab", 2, 0));
    assert(!HG_BackupRead(UINT32_MAX, bytes, 1));
    memset(input, 0x5a, sizeof input);
    assert(HG_BackupRead(8184, bytes, 8));
    for (unsigned i = 0; i < 8; ++i)
        assert(bytes[i] == 0xff);
    assert(!HG_BackupRead(8191, bytes, 2));
    assert(!HG_BackupErase(8191, 2));
    assert(HG_BackupWrite(8184, input, 8, 0));
    assert(HG_BackupVerify(8184, input, 8));
    HGImageFile competingImage = {0};
    assert(!HG_ImageOpen(&competingImage, path, HG_IMAGE_BACKUP, 8192));
#ifdef _WIN32
    HANDLE reader = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                                OPEN_EXISTING, 0, NULL);
    assert(reader != INVALID_HANDLE_VALUE && CloseHandle(reader));
    HANDLE competing =
        CreateFileA(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                    OPEN_EXISTING, 0, NULL);
    assert(competing == INVALID_HANDLE_VALUE &&
           GetLastError() == ERROR_SHARING_VIOLATION);
#endif
    memset(input, 0xf0, 8);
    assert(HG_BackupWrite(8184, input, 8, 1));
    assert(HG_BackupRead(8184, bytes, 8));
    for (unsigned i = 0; i < 8; ++i)
        assert(bytes[i] == 0x50);
    assert(HG_BackupVerify(8184, bytes, sizeof bytes));
    assert(!HG_BackupVerify(8184, input, sizeof input));
    assert(HG_BackupSync());
    HG_BackupClose();
    assert(!HG_BackupOpen(path, 4096)); /* Wrong size cannot truncate the save. */
    assert(HG_BackupOpen(path, 8192));
    assert(HG_BackupRead(8184, input, 8));
    assert(!memcmp(bytes, input, 8));
    assert(HG_BackupErase(8184, 8));
    assert(HG_BackupRead(8184, bytes, 8));
    for (unsigned i = 0; i < 8; ++i)
        assert(bytes[i] == 0xff);
    HG_BackupClose();
    assert(!HG_BackupRead(0, input, 1));
}

#ifndef _WIN32
static int disk_format(void) {
    uint8_t disk[2 * HG_DS_OVERLAY_RECORD_SIZE] = {0};

    put32(disk + 0, 46);
    put32(disk + 4, 0x02010000);
    put32(disk + 8, 0x1234);
    put32(disk + 12, 0x200);
    put32(disk + 16, 0x02011000);
    put32(disk + 20, 0x02011008);
    put32(disk + 24, 999);
    put32(disk + 28, 0x03000180);

    put32(disk + 32, 47);
    put32(disk + 36, 0x027ffff0);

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

static atomic_uint callbacks;
static HG_ThreadID caller;
static void finished(void *arg)
{
    assert(arg == &callbacks);
    assert(HG_GetThreadID(NULL) != caller);
    atomic_fetch_add(&callbacks, 1);
}

static int backup(const char *dir)
{
    char path[4096];
    int fd = temporary_file(dir, path, sizeof path);
    assert(close(fd) == 0);
    assert(unlink(path) == 0);
    check_flash(path);
    assert(!unlink(path));
    const uint32_t size = 512 * 1024;
    assert(HG_BackupOpen(path, size));
    assert(!HG_BackupOpen(path, size));
    unsigned char *input = malloc(1024), *output = malloc(1024);
    assert(input && output && (uintptr_t)input > UINT32_MAX && (uintptr_t)output > UINT32_MAX);
    assert(HG_BackupRead(size-1024, output, 1024));
    for (unsigned i=0; i<1024; ++i) assert(output[i] == 0xff);
    assert(!HG_BackupRead(size-1, output, 2));
    assert(!HG_BackupRead(UINT32_MAX, output, 1));
    assert(!HG_BackupWrite(size, input, 1, 0));
    assert(!HG_BackupErase(size-1, 2));

    /* Exercise the actual SDK, including its worker and callback path. */
    OS_Init();
    caller = HG_GetThreadID(NULL);
    u16 id = OS_GetLockID();
    assert(id != OS_LOCK_ID_ERROR);
    CARD_LockBackup(id);
    assert(CARD_IdentifyBackup(CARD_BACKUP_TYPE_FLASH_4MBITS_EX));
    assert(CARD_GetBackupTotalSize() == size);
    for (unsigned i=0; i<1024; ++i) input[i] = (unsigned char)(i*13);
    CARD_WriteAndVerifyBackupAsync(0x1ff80, input, 1024, finished, &callbacks);
    assert(CARD_WaitBackupAsync());
    /* EndTask clears busy before calling back; synchronize on the callback too. */
    uint64_t start = HG_GetTicks64();
    while (!atomic_load(&callbacks) && HG_GetTicks64()-start < 1000) HG_Delay(1);
    assert(atomic_load(&callbacks) == 1 && CARD_GetResultCode() == CARD_RESULT_SUCCESS);
    assert(CARD_ReadBackup(0x1ff80, output, 1024));
    assert(!memcmp(input, output, 1024));
    output[0] ^= 1;
    assert(!CARD_VerifyBackup(0x1ff80, output, 1024));
    assert(CARD_GetResultCode() != CARD_RESULT_SUCCESS);
    assert(!HG_BackupVerify(0x1ff80, output, 1024));
    CARD_UnlockBackup(id);

    HG_BackupClose();
    assert(!HG_BackupOpen(path, size/2)); // Must preserve a differently sized file.
    assert(HG_BackupOpen(path, size));
    assert(HG_BackupRead(0x1ff80, output, 1024));
    assert(!memcmp(input, output, 1024));
    memset(input, 0xff, 1024);
    assert(HG_BackupWrite(0x1ff80, input, 1024, 1));
    assert(HG_BackupRead(0x1ff80, input, 1024));
    assert(!memcmp(input, output, 1024)); // Programming cannot turn zero bits to one.
    assert(HG_BackupErase(0x10000, 0x20000));
    assert(HG_BackupRead(0x1ff80, output, 1024));
    for (unsigned i=0; i<1024; ++i) assert(output[i] == 0xff);
    HG_BackupClose();
    assert(!HG_BackupRead(0, output, 1));
    free(input); free(output); assert(!unlink(path));
    puts("Backup: original SDK async write/verify, high pointers, erased bytes, bounds, persistence and size rejection");
    return 0;
}

extern FSArchive fsi_arc_rom;
extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);

static void start_rom_fs(void)
{
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
    SIM_pxiInit();
    assert(HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL));
    assert(HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL));
    OS_Init();
    FS_Init(1);
}

static int source_cartridge(const char *path)
{
    unsigned char reference[0x160], data[0x160];
    int rom = open(path, O_RDONLY);
    assert(rom >= 0);
    assert(read(rom, reference, sizeof reference) == sizeof reference);
    assert(HG_CartridgeInitialize(path, (void *)HW_ROM_HEADER_BUF));
    assert(!memcmp((const void *)HW_ROM_HEADER_BUF, reference, sizeof reference));
    uint32_t fnt = (uint32_t)reference[0x40] | (uint32_t)reference[0x41] << 8
        | (uint32_t)reference[0x42] << 16 | (uint32_t)reference[0x43] << 24;
    assert(pread(rom, reference, sizeof reference, fnt) == sizeof reference);
    HG_CartridgeTransfer(fnt, data, sizeof data);
    assert(!memcmp(data, reference, sizeof data));
#ifdef HG_CARTRIDGE_PLATINUM
    start_rom_fs();
    for (unsigned id = 0; id < 122; ++id) {
        FSOverlayInfo info;
        assert(FS_LoadOverlayInfo(&info, MI_PROCESSOR_ARM9, id));
        assert(info.header.id == id && FS_GetOverlayFileID(&info).file_id == id);
        assert(FS_GetOverlayAddress(&info) && FS_GetOverlayTotalSize(&info));
        assert(!info.file_pos.length);
    }
    CARD_WaitRomAsync();
#endif
    HG_CartridgeShutdown();
    assert(close(rom) == 0);
    puts("PASS source cartridge header, NitroFS and native overlay descriptors");
    return 0;
}

#ifdef HG_CARTRIDGE_PLATINUM
static void overlay_entry(void) {}
static void overlay_start(void *context) { ++*(unsigned *)context; }

static void check_overlay_archive(void) {
    FSOverlayInfo info;
    FSFile file;
    FS_InitFile(&file);
    assert(FS_LoadOverlayInfo(&info, MI_PROCESSOR_ARM9, 1));
    assert(!FS_LoadOverlayImage(&info));
    assert(!FS_LoadOverlayImageAsync(&info, &file));

    unsigned starts = 0, arena;
    const void *entries[] = {overlay_entry};
    HG_OverlayImage *image = HG_RegisterResidentOverlay(&arena, entries, 1, NULL, 0, overlay_start, &starts);
    assert(image && HG_BindOverlayID(1, image));
    for (unsigned cycle = 0; cycle < 2; ++cycle) {
        assert(FS_LoadOverlayImageAsync(&info, &file));
        assert(FS_GetLength(&file) == 256);
        assert(FS_WaitAsync(&file));
        assert(FS_CloseFile(&file));
        FS_StartOverlay(&info);
        assert(starts == cycle + 1);
        assert(FS_UnloadOverlay(MI_PROCESSOR_ARM9, 1));
    }
    assert(HG_ReleaseOverlayImage(image));
}

#endif

static int rom_fs(const char *dir)
{
    char path[4096];
    int fd = temporary_file(dir, path, sizeof path);
#ifdef HG_CARTRIDGE_PLATINUM
    const unsigned start = 0x4000, fat = 0x2000;
#else
    const unsigned start = 0x2000, fat = 0x1000;
#endif
    uint8_t rom[start * 2];
    memset(rom, 0, sizeof rom);
    cartridge_header(rom, fat);
    put32(rom + fat, start);
    put32(rom + fat + 4, start + 256);
#ifdef HG_CARTRIDGE_PLATINUM
    put32(rom + 0x3020, 1);
    put32(rom + 0x3024, 0x02200000);
    put32(rom + 0x3028, 256);
#endif
    for (unsigned i = 0; i < 256; ++i) rom[start + i] = i ^ 0xa5;
    assert(write(fd, rom, sizeof rom) == sizeof rom);
    close(fd);
    assert(HG_CartridgeInitialize(path, (void *)HW_ROM_HEADER_BUF));
    start_rom_fs();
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
        assert(!memcmp(data, rom + start, 256));
        assert(FS_ReadFile(&file, data, 32) == 0);
        assert(FS_CloseFile(&file));
    }
    free(data);
#ifdef HG_CARTRIDGE_PLATINUM
    check_overlay_archive();
#endif
    CARD_WaitRomAsync();
    HG_CartridgeShutdown();
    assert(unlink(path) == 0);
    puts("PASS native ROM: async reads, high pointers, and native overlay archive lifecycle");
    return 0;
}

/* CTest starts a separate process for each case, including the SDK workers. */
int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "disk")) return disk_format();
    if (argc == 3 && !strcmp(argv[1], "backup")) return backup(argv[2]);
    if (argc == 3 && !strcmp(argv[1], "rom")) return rom_fs(argv[2]);
    if ((argc == 3 || argc == 4) && !strcmp(argv[1], "cartridge"))
        return argc == 4 ? source_cartridge(argv[3]) : check_cartridge(argv[2]);
    return 2;
}
#endif
