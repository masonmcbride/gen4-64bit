#ifndef PLATINUM_WFC_DOWNLOAD_PLAY_H
#define PLATINUM_WFC_DOWNLOAD_PLAY_H

#include <nitro/types.h>

BOOL PlatinumWfc_RegisterDownload(void *buffer, const char *file, const u16 *title,
    const u16 *description, const char *icon, const char *palette, u32 ggid, u8 players);

#endif
