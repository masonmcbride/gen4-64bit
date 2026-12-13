#include "platinum_wds.h"
#include <base/dwc_memfunc.h>
#include <stdatomic.h>
#include <string.h>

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
