/* Build against each title's allocator ABI and original DWC provider. */
#pragma once
#include "native_network.h"
#include <dwc/auth_internal.h>
#include <stdio.h>

enum { HG_AC_TEST = 3, HG_AC_COMPLETE = 5, HG_AC_FAILED = -50199 };

typedef struct {
    NetCheckCallbacks callbacks;
    NetCheckWork *work;
    int status, active;
} HGNetCheck;

/* A positive authorization permits the route check. Only an explicit SDK
 * skip option or the original NetCheck success state can complete it. */
static inline int HG_ProcessNetCheck(HGNetCheck *check, int (*authorize)(void),
                                     int skip, int route_error, int start_error) {
    if (!check->active || check->status < 0) return -1;
    if (check->work && check->work != gDwcNetCheckState.work) {
        check->status = HG_AC_FAILED;
        return -1;
    }
    if (check->status == HG_AC_COMPLETE) return 1;
    if (check->work) {
        int state = DWCi_NetCheck_GetState();
        if (!state) return 0;
        int error = DWCi_NetCheck_GetError();
        check->status = state == 11 ? HG_AC_COMPLETE : error < -10 ? error : HG_AC_FAILED;
        fprintf(stderr, "Native internet: original HTTP connection test state=%d error=%d\n", state, error);
        return check->status == HG_AC_COMPLETE ? 1 : -1;
    }
    int permission = authorize();
    if (!permission) return 0;
    if (permission < 0 || !HG_NetHostAddress()) {
        if (permission > 0) fputs("Native internet: no usable host IPv4 route\n", stderr);
        check->status = route_error;
        return -1;
    }
    if (skip) {
        check->status = HG_AC_COMPLETE;
        return 1;
    }
    check->status = HG_AC_TEST;
    if (DWCi_NetCheck_Start(&check->callbacks) != 0) {
        fputs("Native internet: original HTTP connection test could not start\n", stderr);
        check->status = start_error;
        return -1;
    }
    fputs("Native internet: running original HTTP connection test\n", stderr);
    check->work = gDwcNetCheckState.work;
    return 0;
}

static inline int HG_NetCheckReady(const HGNetCheck *check)
{
    return check->active && check->status == HG_AC_COMPLETE &&
           (!check->work || check->work == gDwcNetCheckState.work) &&
           HG_NetIsStarted() && HG_NetHostAddress();
}

/* The SDK has one global slot. A failed start confers no ownership.
 * Some SDK versions cancel in Destroy, others need an explicit abort. */
static inline void HG_EndNetCheck(HGNetCheck *check, void (*cancel)(void))
{
    if (check->work && check->work == gDwcNetCheckState.work) {
        if (cancel && check->status == HG_AC_TEST) cancel();
        DWCi_NetCheck_Destroy();
    }
    *check = (HGNetCheck){0};
}
