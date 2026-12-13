#include <nitro/mb.h>
#include "download_play.h"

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
