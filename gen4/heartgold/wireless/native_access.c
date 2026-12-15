/* HeartGold requires local Plaza authorization before starting DWC. */
#include "native_access.h"
#include <nitro.h>
#include "netcheck.h"
#include <nitrowifi/socl_internal.h>
#include <string.h>

static HGNetCheck check;

u32 HG_NativeSocHostAddress(const void *entry) {
    const SocHostEnt *host = entry;
    u32 address;
    memcpy(&address, host->addrList[0], sizeof(address));
    return address;
}

int HG_NativeACCreate(HG_NativeNetAlloc alloc, HG_NativeNetFree free) {
    if (check.active || !alloc || !free || !HG_NetIsStarted()) return 0;
    check = (HGNetCheck){.callbacks = {alloc, free, NULL}, .active = 1};
    HG_LocalPlazaJoinReset();
    return 1;
}

int HG_NativeACProcess(void) {
    return HG_ProcessNetCheck(&check, HG_LocalPlazaJoinPoll, 0, HG_AC_FAILED, HG_AC_FAILED);
}

int HG_NativeACStatus(void) { return check.active ? check.status : HG_AC_FAILED; }
int HG_NativeACIsActive(void) { return check.active; }
int HG_NativeACPhase(void) {
    if (!check.active) return 0;
    return HG_NetCheckReady(&check) ? 9 : 3;
}

int HG_NativeACDestroy(void) {
    HG_EndNetCheck(&check, DWCi_NetCheck_Abort);
    return 1;
}
