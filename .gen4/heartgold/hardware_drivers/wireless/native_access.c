/* Host network attachment replaces DS AP scanning/association. Keep Nintendo's
 * actual HTTP connection test: CONNECTED is never reported from a route alone. */
#include "native_access.h"
#include "native_network.h"
#include "local_plaza_join.h"
#include <nitro.h>
#include <dwc/auth_internal.h>
#include <nitrowifi/socl_internal.h>
#include <stdio.h>
#include <string.h>

static NetCheckCallbacks callbacks;
static int active, checking, status, finished;

u32 HG_NativeSocHostAddress(const void *entry) {
    const SocHostEnt *host = entry;
    u32 address;
    memcpy(&address, host->addrList[0], sizeof(address));
    return address;
}

int HG_NativeACCreate(HG_NativeNetAlloc alloc, HG_NativeNetFree free) {
    if (active || !alloc || !free || !HG_NetIsStarted()) return 0;
    callbacks = (NetCheckCallbacks){alloc, free, NULL};
    active = 1; checking = 0; status = 0; finished = 0;
    HG_LocalPlazaJoinReset();
    return 1;
}
int HG_NativeACProcess(void) {
    if (!active) return -1;
    if (finished) return status == 5 ? 1 : -1;
    if (!checking) {
        int authorization = HG_LocalPlazaJoinPoll();
        if (!authorization) return 0;
        if (authorization < 0) { status = -50199; finished = 1; return -1; }
        if (!HG_NetHostAddress()) {
            fputs("Native internet: no usable host IPv4 route\n", stderr);
            status = -50199; finished = 1; return -1;
        }
        status = 3;
        if (DWCi_NetCheck_Start(&callbacks) != 0) {
            fputs("Native internet: original HTTP connection test could not start\n", stderr);
            status = -50199; finished = 1; return -1;
        }
        checking = 1;
        fputs("Native internet: host route available; running original HTTP connection test\n", stderr);
        return 0;
    }
    int result = DWCi_NetCheck_GetState();
    if (!result) return 0;
    int code = DWCi_NetCheck_GetError();
    /* 11 is the original NetCheck success state, not a synthesized HTTP reply. */
    status = result == 11 ? 5 : code < -10 ? code : -50199;
    finished = 1;
    fprintf(stderr, "Native internet: original HTTP connection test state=%d error=%d\n", result, code);
    return status == 5 ? 1 : -1;
}
int HG_NativeACStatus(void) { return active ? status : -50199; }
int HG_NativeACIsActive(void) { return active; }
int HG_NativeACPhase(void) {
    if (!active) return 0;
    return finished && status == 5 && HG_NetHostAddress() ? 9 : 3;
}
int HG_NativeACDestroy(void) {
    if (!active) return 1;
    if (gDwcNetCheckState.work) {
        if (checking && !finished) DWCi_NetCheck_Abort();
        DWCi_NetCheck_Destroy();
    }
    active = checking = finished = status = 0;
    callbacks = (NetCheckCallbacks){0};
    return 1;
}
