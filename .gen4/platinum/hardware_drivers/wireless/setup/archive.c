#include "archive.h"

#include <nitro/card.h>
#include <nitro/os.h>
#include <stdint.h>

extern char gWifiSetupArchiveName[];
extern char gWifiSetupArchivePath[];
extern char gWifiSetupRomPrefix[];

static FSResult Read(FSArchive *fs, void *dst, u32 pos, u32 length) {
    const PlatinumWfcArchive *archive = (const PlatinumWfcArchive *)fs;
    if (pos > archive->length || length > archive->length - pos) {
        return FS_RESULT_FAILURE;
    }
    // libntr completes its native ROM reads directly, including FS async requests.
    CARD_ReadRom(FS_DMA_NOT_USE, (const void *)(uintptr_t)(fs->base + pos), dst, length);
    return CARD_IsPulledOut() ? FS_RESULT_FAILURE : FS_RESULT_SUCCESS;
}

static FSResult Write(FSArchive *fs, const void *src, u32 pos, u32 length) {
    return FS_RESULT_FAILURE;
}

static FSResult Process(FSFile *file, FSCommandType command) {
    const PlatinumWfcArchive *archive = (const PlatinumWfcArchive *)file->arc;
    switch (command) {
    case FS_COMMAND_ACTIVATE:
        CARD_LockRom(archive->lock_id);
        return FS_RESULT_SUCCESS;
    case FS_COMMAND_IDLE:
        CARD_UnlockRom(archive->lock_id);
        return FS_RESULT_SUCCESS;
    case FS_COMMAND_WRITEFILE:
        return FS_RESULT_UNSUPPORTED;
    default:
        return FS_RESULT_PROC_UNKNOWN;
    }
}

static BOOL TableFits(u32 offset, u32 size, u32 length) {
    return offset >= 16 && offset <= length && size >= 8 && size <= length - offset;
}

BOOL PlatinumWfcArchive_Mount(PlatinumWfcArchive *archive) {
    if (FS_FindArchive(gWifiSetupArchiveName, 3)) {
        return FALSE;
    }
    FSFile file;
    FS_InitFile(&file);
    if (!FS_OpenFile(&file, gWifiSetupArchivePath)) {
        return FALSE;
    }

    // utility.bin begins with the serialized little-endian NitroFS table extents.
    u32 header[4];
    u32 base = file.prop.file.top;
    u32 length = FS_GetLength(&file);
    s32 count = FS_ReadFile(&file, header, sizeof header);
    FS_CloseFile(&file);
    if (count != (s32)sizeof header || length > UINT32_MAX - base) {
        return FALSE;
    }
    u32 fnt_offset = header[0], fnt_size = header[1];
    u32 fat_offset = header[2], fat_size = header[3];
    if (!TableFits(fnt_offset, fnt_size, length) || !TableFits(fat_offset, fat_size, length)
        || fat_size % 8 != 0 || (u64)fnt_size + fat_size > UINT32_MAX - 63) {
        return FALSE;
    }

    FS_InitArchive(&archive->fs);
    if (!FS_RegisterArchiveName(&archive->fs, gWifiSetupArchiveName, 3)) {
        return FALSE;
    }
    s32 lock = OS_GetLockID();
    if (lock < 0) {
        FS_ReleaseArchiveName(&archive->fs);
        return FALSE;
    }
    archive->length = length;
    archive->lock_id = (u16)lock;
    FS_SetArchiveProc(&archive->fs, Process,
        FS_ARCHIVE_PROC_ACTIVATE | FS_ARCHIVE_PROC_IDLE | FS_ARCHIVE_PROC_WRITEFILE);
    if (!FS_LoadArchive(&archive->fs, base, fat_offset, fat_size, fnt_offset, fnt_size, Read, Write)) {
        PlatinumWfcArchive_Unmount(archive);
        return FALSE;
    }
    return TRUE;
}

void PlatinumWfcArchive_Unmount(PlatinumWfcArchive *archive) {
    FS_ChangeDir(gWifiSetupRomPrefix);
    FS_UnloadArchiveTables(&archive->fs);
    FS_UnloadArchive(&archive->fs);
    FS_ReleaseArchiveName(&archive->fs);
    OS_ReleaseLockID(archive->lock_id);
}
