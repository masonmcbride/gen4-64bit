#ifndef PLATINUM_WFC_SETUP_ARCHIVE_H
#define PLATINUM_WFC_SETUP_ARCHIVE_H

#include <nitro/fs.h>

typedef struct PlatinumWfcArchive {
    FSArchive fs;
    u32 length;
    u16 lock_id;
} PlatinumWfcArchive;

// Mount the cartridge archive. Load any table cache before changing to dwc:/.
BOOL PlatinumWfcArchive_Mount(PlatinumWfcArchive *archive);
void PlatinumWfcArchive_Unmount(PlatinumWfcArchive *archive);

BOOL PlatinumWfc_RegisterDownload(void *buffer, const char *file, const u16 *title,
    const u16 *description, const char *icon, const char *palette, u32 ggid, u8 players);

#endif

