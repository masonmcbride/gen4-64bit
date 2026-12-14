#ifndef GEN4_RUNTIME_H
#define GEN4_RUNTIME_H
#include <nitro.h>
#include "../audio/native_audio.h"
#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    const char *save;
    const char *firmware;
} Gen4Profile;

const char *Gen4_DefaultCartridge(const char *game, const char *executable);
int Gen4_ResolveProfile(const char *game, const char *prefix, const char *executable, Gen4Profile *profile);

void WMi_PortAcknowledge(void);
int HG_Arm7TakeAcknowledgement(void);

#ifdef HG_GUEST32_H
/* The ARM7 owner releases the shared callback slot at a guest safe point. */
static inline int HG_Arm7ConsumeWmAcknowledgement(void *arena)
{
    if (!HG_Arm7TakeAcknowledgement()) return 0;
    uint16_t *control = g32_resolve(arena, UINT32_C(0x027fff96), sizeof(*control), 0);
    *control &= UINT16_C(0xfffe);
    return 1;
}
#endif

#ifdef __cplusplus
}
#endif
#endif
