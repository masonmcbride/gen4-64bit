#include "global.h"
#include "dwc/auth_internal.h"
#include "wireless/native_network.h"
#include <base/dwc_memfunc.h>

typedef struct DwcUserProfile {
    u8 prefix[0x40];
    u8 ssid[32];
    u8 suffix[0x90];
} DwcUserProfile;

_Static_assert(sizeof(DwcUserProfile) == 0xf0, "DWC connection profile record");

static DWCACConfig config;
static DwcUserProfile userProfiles[3];
static BOOL active;
static BOOL ownsTransport;
static BOOL requiresAccessPoint;
static BOOL netCheck;
static int status;

static void *AllocNetCheck(unsigned long name, long size)
{
    (void)name;
    if (config.alloc == (void *(*)(u32, s32))DWC_Alloc) {
        return DWC_Alloc(DWC_ALLOCTYPE_AC, (u32)size);
    }
    return config.alloc(DWC_ALLOCTYPE_AC, (s32)size);
}

static void FreeNetCheck(unsigned long name, void *ptr, long size)
{
    (void)name;
    if (config.free == (void (*)(u32, void *, s32))DWC_Free) {
        DWC_Free(DWC_ALLOCTYPE_AC, ptr, (u32)size);
        return;
    }
    config.free(DWC_ALLOCTYPE_AC, ptr, (s32)size);
}

BOOL DWC_AC_Create(DWCACConfig *requested)
{
    if (active || !requested || !requested->alloc || !requested->free) {
        return FALSE;
    }
    config = *requested;
    requiresAccessPoint = config.option.connectType != 0;
    ownsTransport = !HG_NetIsStarted();
    if (ownsTransport && HG_NetStart()) {
        status = DWC_AC_STATE_ERROR_SOCKET_START;
        return FALSE;
    }
    status = DWC_AC_STATE_NULL;
    active = TRUE;
    return TRUE;
}

static int Finish(int result)
{
    status = result;
    return result == DWC_AC_STATE_COMPLETE ? 1 : -1;
}

int DWC_AC_Process(void)
{
    if (!active || status < 0) {
        return -1;
    }
    if (status == DWC_AC_STATE_COMPLETE) {
        return 1;
    }
    if (!netCheck) {
        if (requiresAccessPoint || !HG_NetHostAddress()) {
            return Finish(DWC_AC_STATE_ERROR_START_UP);
        }
        if (config.option.skipNetCheck) {
            return Finish(DWC_AC_STATE_COMPLETE);
        }
        NetCheckCallbacks callbacks = {AllocNetCheck, FreeNetCheck, NULL};
        if (DWCi_NetCheck_Start(&callbacks) != 0) {
            return Finish(DWC_AC_STATE_ERROR_NETCHECK_CREATE);
        }
        status = DWC_AC_STATE_TEST;
        netCheck = TRUE;
        return 0;
    }

    int result = DWCi_NetCheck_GetState();
    if (result == 0) {
        return 0;
    }
    if (result == 11) {
        return Finish(DWC_AC_STATE_COMPLETE);
    }
    int error = DWCi_NetCheck_GetError();
    return Finish(error < DWC_AC_STATE_ERROR_FATAL ? error : -50199);
}

int DWC_AC_GetStatus(void)
{
    return status;
}

BOOL DWC_AC_Destroy(void)
{
    if (netCheck) {
        DWCi_NetCheck_Destroy();
    }
    if (active && ownsTransport) {
        HG_NetStop();
    }
    config = (DWCACConfig){0};
    MI_CpuFill8(userProfiles, 0, sizeof userProfiles);
    active = ownsTransport = netCheck = requiresAccessPoint = FALSE;
    status = DWC_AC_STATE_NULL;
    return TRUE;
}

void DWCi_AC_SetUserProfile(int index, const void *source)
{
    if (!active || !source || (unsigned)index >= sizeof userProfiles / sizeof userProfiles[0]) {
        return;
    }
    DwcUserProfile *profile = &userProfiles[index];
    MI_CpuCopy8(source, profile, sizeof(*profile));
    if (profile->ssid[0] && config.option.connectType == index + 1) {
        requiresAccessPoint = TRUE;
    }
}

void DWC_AC_SetSpecifyApEx(const void *ssid, const void *wep, int mode, const char *apSpotInfo, int type)
{
    /* A specified DS AP requires radio association. The host attachment
       cannot satisfy that request through its current network interface. */
    (void)ssid;
    (void)wep;
    (void)mode;
    (void)apSpotInfo;
    (void)type;
    requiresAccessPoint = TRUE;
}

void DWC_AC_SetSpecifyAp(const void *ssid, const void *wep, int mode)
{
    DWC_AC_SetSpecifyApEx(ssid, wep, mode, NULL, DWC_AC_AP_TYPE_USER1);
}

BOOL DWCi_NativeInetLinkReady(void)
{
    return active && status == DWC_AC_STATE_COMPLETE && HG_NetIsStarted() && HG_NetHostAddress() != 0;
}
