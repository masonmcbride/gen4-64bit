#include "global.h"
#include "dwc/auth_internal.h"
#include "wireless/native_network.h"
#include <base/dwc_memfunc.h>
#include <stdatomic.h>
#include "crypto/rc4.h"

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

_Static_assert(sizeof(DWCAuthResult) == 0x1c4, "Platinum NAS response ABI");
_Static_assert(sizeof(DWCSvlResult) == 0x174, "Platinum service locator response ABI");

static void *AllocAuth(unsigned long label, long size)
{
    (void)label;
    return DWC_Alloc(DWC_ALLOCTYPE_AUTH, (u32)size);
}

static void FreeAuth(unsigned long label, void *ptr, long size)
{
    (void)label;
    DWC_Free(DWC_ALLOCTYPE_AUTH, ptr, (u32)size);
}

/* The Nintendo SDK passes DWC_Alloc/DWC_Free as the tagged auth allocator.
   Keep those calls typed on ARM64 and keep tags available to custom allocators. */
static void AdaptAllocators(DWCAuthAlloc *alloc, DWCAuthFree *release)
{
    if (*alloc == (DWCAuthAlloc)DWC_Alloc) {
        *alloc = AllocAuth;
    }
    if (*release == (DWCAuthFree)DWC_Free) {
        *release = FreeAuth;
    }
}

void DWC_Auth_SetCustomNas(const char *url)
{
    DWCi_Auth_SetServerUrl(url);
}

DWCAuthError DWC_Auth_Create(DWCAuthParam *param, void *http)
{
    if (!param || !param->alloc || !param->free || !http) {
        return DWCAUTH_E_INVALIDPARAM;
    }
    /* The game owns its SDK HTTP object. The port owns its differently laid
       out HTTP connection inside the auth work block. No caller reads that
       connection directly. */
    AuthParams nativeParam = *param;
    AdaptAllocators(&nativeParam.alloc, &nativeParam.free);
    return (DWCAuthError)DWCi_Auth_Start(&nativeParam, NULL);
}

void DWC_Auth_Abort(void)
{
    DWCi_Auth_Abort();
}

void DWC_Auth_Destroy(void)
{
    DWCi_Auth_Destroy();
}

void DWC_Auth_Join(void)
{
    DWCi_Auth_Join();
}

DWCAuthError DWC_Auth_GetError(void)
{
    return (DWCAuthError)DWCi_Auth_GetState();
}

void DWC_Auth_GetResult(DWCAuthResult *result)
{
    DWCi_Auth_GetResult(result);
}

BOOL DWC_Svl_Init(DWCAuthAlloc alloc, DWCAuthFree release)
{
    if (!alloc || !release) {
        return FALSE;
    }
    AdaptAllocators(&alloc, &release);
    return DWCi_Svl_Init(alloc, release);
}

void DWC_Svl_Cleanup(void)
{
    if (gDwcSvcLocWork) {
        DWC_Svl_Abort();
        DWCi_Svl_Cleanup();
    }
}

BOOL DWC_Svl_GetTokenAsync(char *service, DWCSvlResult *result)
{
    if (!gDwcSvcLocWork || !service || !result || strlen(service) != 4) {
        return FALSE;
    }
    return DWCi_Svl_GetTokenAsync(service, result);
}

DWCSvlState DWC_Svl_Process(void)
{
    return (DWCSvlState)DWCi_Svl_Process();
}

void DWC_Svl_Abort(void)
{
    if (gDwcSvcLocWork && gDwcSvcLocWork->http.thread.id) {
        DWCi_Http_Abort(&gDwcSvcLocWork->http);
    }
}

/* Wireless Distribution System access point discovery. */
extern int HG_Arm7WirelessIsReady(void);

typedef enum {
    WDS_INIT, WDS_WAIT, WDS_START_SCAN, WDS_CHECK_TIME, WDS_END_SCAN,
    WDS_SELECT_AP, WDS_END, WDS_COMPLETE, WDS_FAILED,
} WdsStep;

typedef struct {
    _Alignas(32) u8 wm[WM_SYSTEM_BUF_SIZE];
    _Alignas(32) u8 scan[1024];
    MATHCRC16Table crc;
    WdsBeacon beacons[WDS_MAX_RESULTS];
    unsigned count;
    unsigned nextSlot;
    BOOL initialized;
    BOOL selected;
    OSTick started;
    WMScanExParam scanParams;
    DWCWDSData *output;
    DWCWDSData result;
    atomic_int step;
} WdsSurvey;

static WdsSurvey *survey;

static BOOL Accept(WMErrCode status)
{
    return status == WM_ERRCODE_OPERATING || status == WM_ERRCODE_SUCCESS;
}

static void OnInit(void *argument)
{
    const WMCallback *result = argument;
    survey->initialized = result->errcode == WM_ERRCODE_SUCCESS;
    atomic_store(&survey->step, survey->initialized ? WDS_START_SCAN : WDS_FAILED);
}

static void RecordBeacon(WdsSurvey *work, const WMBssDesc *source)
{
    WdsBeacon beacon;
    if (!DWCi_WdsDecodeBeacon(&beacon, source, &work->crc)) return;
    for (unsigned i = 0; i < work->count; ++i) {
        if (work->beacons[i].group == beacon.group) return;
    }
    work->beacons[work->nextSlot] = beacon;
    work->nextSlot = (work->nextSlot + 1) % WDS_MAX_RESULTS;
    if (work->count < WDS_MAX_RESULTS) work->count++;
}

static void OnScan(void *argument)
{
    const WMStartScanExCallback *scan = argument;
    DC_InvalidateRange(survey->scan, sizeof(survey->scan));
    if (scan->errcode == WM_ERRCODE_SUCCESS && scan->state == WM_STATECODE_PARENT_FOUND) {
        unsigned count = scan->bssDescCount < WM_SCAN_EX_PARENT_MAX ? scan->bssDescCount : WM_SCAN_EX_PARENT_MAX;
        for (unsigned i = 0; i < count; ++i) {
            RecordBeacon(survey, scan->bssDesc[i]);
        }
    }
    atomic_store(&survey->step, WDS_CHECK_TIME);
}

static void OnEndScan(void *argument)
{
    const WMCallback *result = argument;
    atomic_store(&survey->step, result->errcode == WM_ERRCODE_SUCCESS ? WDS_SELECT_AP : WDS_END);
}

static void OnEnd(void *argument)
{
    const WMCallback *result = argument;
    survey->initialized = FALSE;
    atomic_store(&survey->step, result->errcode == WM_ERRCODE_SUCCESS && survey->selected ? WDS_COMPLETE : WDS_FAILED);
}

BOOL DWC_AC_StartupGetWDSInfo(DWCWDSData *output)
{
    if (survey || !output || !HG_Arm7WirelessIsReady()) return FALSE;

    WdsSurvey *work = DWC_AllocEx(DWC_ALLOCTYPE_AC, sizeof(*work), 32);
    if (!work) return FALSE;
    memset(work, 0, sizeof(*work));
    work->output = output;
    atomic_init(&work->step, WDS_INIT);
    MATHi_CRC16InitTableRev(&work->crc, 0xa001);
    survey = work;
    return TRUE;
}

DWCWDSState DWC_AC_ProcessGetWDSInfo(void)
{
    WdsSurvey *work = survey;
    if (!work) return DWC_WDS_STATE_FAILED;

    switch ((WdsStep)atomic_load(&work->step)) {
    case WDS_INIT:
        atomic_store(&work->step, WDS_WAIT);
        if (!Accept(WM_Initialize(work->wm, OnInit, 0))) atomic_store(&work->step, WDS_FAILED);
        break;

    case WDS_START_SCAN:
        work->scanParams.scanBuf = (WMBssDesc *)work->scan;
        work->scanParams.scanBufSize = sizeof(work->scan);
        work->scanParams.channelList = WM_GetAllowedChannel();
        work->scanParams.maxChannelTime = WM_GetDispersionScanPeriod();
        work->scanParams.scanType = WM_SCANTYPE_PASSIVE;
        memset(work->scanParams.bssid, 0xff, sizeof(work->scanParams.bssid));
        atomic_store(&work->step, WDS_WAIT);
        if (!Accept(WM_StartScanEx(OnScan, &work->scanParams))) {
            atomic_store(&work->step, WDS_END);
        } else if (work->started == 0) {
            work->started = OS_GetTick();
        }
        break;

    case WDS_CHECK_TIME:
        atomic_store(&work->step, OS_TicksToMilliSeconds(OS_GetTick() - work->started) >= 3000 ?
            WDS_END_SCAN : WDS_START_SCAN);
        break;

    case WDS_END_SCAN:
        atomic_store(&work->step, WDS_WAIT);
        if (!Accept(WM_EndScan(OnEndScan))) atomic_store(&work->step, WDS_END);
        break;

    case WDS_SELECT_AP:
        work->selected = DWCi_WdsChooseAp(&work->result, work->beacons, work->count);
        atomic_store(&work->step, WDS_END);
        break;

    case WDS_END:
        atomic_store(&work->step, WDS_WAIT);
        if (!Accept(WM_End(OnEnd))) atomic_store(&work->step, WDS_FAILED);
        break;

    case WDS_COMPLETE:
        *work->output = work->result;
        return DWC_WDS_STATE_COMPLETED;

    case WDS_FAILED:
        return DWC_WDS_STATE_FAILED;

    case WDS_WAIT:
        break;
    }
    return DWC_WDS_STATE_PROCESS;
}

void DWC_AC_CleanupGetWDSInfo(void)
{
    if (survey && ((WdsStep)atomic_load(&survey->step) == WDS_COMPLETE ||
                   (WdsStep)atomic_load(&survey->step) == WDS_FAILED)) {
        if (survey->initialized && WM_Finish() != WM_ERRCODE_SUCCESS) return;
        DWC_Free(DWC_ALLOCTYPE_AC, survey, 0);
        survey = NULL;
    }
}

enum {
    WDS_AP_NUMBER_OFFSET = 32,
    WDS_WEP_OFFSET = 68,
    WDS_WEP_MODE_OFFSET = 101,
    WDS_FLAGS_OFFSET = 102,
    WDS_CRC_OFFSET = 110,
};

extern const u8 platinumWdsKeyPrefix[4];

_Static_assert(offsetof(WMBssDesc, gameInfo.userGameInfo) == 80, "WDS beacon data offset");
_Static_assert(offsetof(WMBssDesc, gameInfo.tgid) == 72, "WDS beacon group offset");

BOOL DWCi_WdsDecodeBeacon(WdsBeacon *result, const WMBssDesc *descriptor, const MATHCRC16Table *crc)
{
    if (!descriptor || descriptor->length * 2 < offsetof(WMBssDesc, gameInfo.userGameInfo) + WDS_PAYLOAD_SIZE ||
        descriptor->gameInfo.magicNumber != 1 || descriptor->gameInfo.ggid != 0x857) {
        return FALSE;
    }

    u8 key[8];
    memcpy(key, platinumWdsKeyPrefix, 4);
    memcpy(key + 4, descriptor->bssid + 2, 4);
    CRYPTORC4FastContext context;
    CRYPTO_RC4FastInit(&context, key, sizeof(key));
    CRYPTO_RC4FastDecrypt(&context, descriptor->gameInfo.userGameInfo, WDS_PAYLOAD_SIZE, result->payload);

    u16 check = result->payload[WDS_CRC_OFFSET] | (result->payload[WDS_CRC_OFFSET + 1] << 8);
    if (check && MATH_CalcCRC16(crc, result->payload, WDS_CRC_OFFSET) != check) {
        return FALSE;
    }
    u8 encodedRssi = (u8)descriptor->rssi;
    result->strength = (encodedRssi >> 2) + ((encodedRssi & 2) ? 0 : 25);
    result->group = descriptor->gameInfo.tgid;
    return TRUE;
}

static BOOL ValidAp(const u8 *payload)
{
    if (!(payload[WDS_FLAGS_OFFSET] & 2) || payload[WDS_WEP_MODE_OFFSET] > 3) {
        return FALSE;
    }
    for (unsigned i = 0; i < sizeof(((DWCWDSData *)0)->apnum); ++i) {
        u8 c = payload[WDS_AP_NUMBER_OFFSET + i];
        if (c < 0x20 || c > 0x7e) return FALSE;
    }
    return TRUE;
}

BOOL DWCi_WdsChooseAp(DWCWDSData *output, const WdsBeacon *beacons, unsigned count)
{
    const WdsBeacon *chosen = NULL;
    for (unsigned i = 0; i < count; ++i) {
        const WdsBeacon *beacon = &beacons[i];
        if ((!chosen || beacon->strength >= chosen->strength) && ValidAp(beacon->payload)) {
            chosen = beacon;
        }
    }
    if (!chosen) return FALSE;

    memcpy(output->ssid, chosen->payload, sizeof(output->ssid));
    memcpy(output->wep, chosen->payload + WDS_WEP_OFFSET, sizeof(output->wep));
    memcpy(output->apnum, chosen->payload + WDS_AP_NUMBER_OFFSET, sizeof(output->apnum));
    output->wepMode = chosen->payload[WDS_WEP_MODE_OFFSET];
    return TRUE;
}


/* HeartGold's host transport has no Nintendo DS firmware AP slot or hotspot record. */
u8 DWC_AC_GetApType(void)
{
    return DWC_AC_AP_TYPE_FALSE;
}

BOOL DWC_AC_GetApSpotInfo(u8 *apSpotInfo)
{
    (void)apSpotInfo;
    return FALSE;
}
