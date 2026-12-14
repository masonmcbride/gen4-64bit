/* The settings overlay uses the original WM structures. Its Download Play
 * bridge uses libntr's MB interface, which brings in the native WM layout. */
#ifdef HG_USE_ORIGINAL_WM
#include "wifi_setup/wifi_setup.h"
#include "wifi_setup/wifi_setup_access_points.h"
#include "wifi_setup/wifi_setup_address_entry.h"
#include "wifi_setup/wifi_setup_app.h"
#include "wifi_setup/wifi_setup_connection_screens.h"
#include "wifi_setup/wifi_setup_internal.h"
#include "wifi_setup/wifi_setup_local_wireless.h"
#include "wifi_setup/wifi_setup_screens.h"
#include "wifi_setup/wifi_setup_settings.h"
#include "wifi_setup/wifi_setup_share.h"
#include "wifi_setup/wifi_setup_ui.h"
#include "wifi_setup/wifi_setup_ui_parts.h"
#include "wifi_setup/wifi_setup_wcm.h"

_Static_assert(offsetof(WifiSetupTextEntryParams, storeFuncs) == 16 && sizeof(WifiSetupTextEntryParams) == 32,
    "Native text-entry callback table layout");
_Static_assert(sizeof(WifiSetupAddressFuncs) == 40, "Native address-entry callback table layout");
_Static_assert(offsetof(WifiSetupConnectionTestParams, dmaNo) == 16 && sizeof(WifiSetupConnectionTestParams) == 24,
    "Native connection-test callback table layout");
_Static_assert(offsetof(WifiSetupConfig, debug) == 8 && sizeof(WifiSetupConfig) == 24,
    "Native settings client configuration layout");
_Static_assert(offsetof(WifiSetupSocketState, config.alloc) == 16, "Native SOC allocator layout");
_Static_assert(offsetof(WifiSetupSessionParams, ggid) == 40 && sizeof(WifiSetupSessionParams) == 48,
    "Native transfer settings layout");

// Use native header types for the DS utility's zero-initialized objects.
#include "settings_storage.inc"

int DWC_StartUtility(void *work, int language, int flags)
{
    return WifiSetupApp_Run(work, language, flags);
}

#else
#include "archive.h"
#include <nitro/mb.h>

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

_Static_assert(sizeof(MBUserInfo) == 0x16, "DS Download Play user record");
_Static_assert(MB_SYSTEM_BUF_SIZE == 0xC000, "Wi-Fi utility capacity for multiboot work");

BOOL PlatinumWfc_RegisterDownload(void *buffer, const char *file, const u16 *title,
    const u16 *description, const char *icon, const char *palette, u32 ggid, u8 players)
{
    // MB retains the descriptor until the parent session ends.
    static MBGameRegistry registry;
    registry = (MBGameRegistry){
        .romFilePathp = file,
        .gameNamep = (u16 *)title,
        .gameIntroductionp = (u16 *)description,
        .iconCharPathp = icon,
        .iconPalettePathp = palette,
        .ggid = ggid,
        .maxPlayerNum = players,
    };
    return MB_RegisterFile(&registry, buffer);
}
#endif
