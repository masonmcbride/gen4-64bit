#pragma once
#include <auth/dwc_svl.h>
typedef struct {
    DWCAuthAlloc alloc;
    DWCAuthFree free;
    u8 dmaNo, powerMode;
    struct { u8 connectType, skipNetCheck; } option;
} DWCACConfig;
enum { DWC_AC_STATE_ERROR_FATAL = -10, DWC_AC_STATE_ERROR_START_UP, DWC_AC_STATE_ERROR_SOCKET_START,
       DWC_AC_STATE_ERROR_NETCHECK_CREATE, DWC_AC_STATE_TEST = 3, DWC_AC_STATE_COMPLETE = 5 };
typedef int DWCWDSState;
enum { DWC_WDS_STATE_IDLE, DWC_WDS_STATE_PROCESS, DWC_WDS_STATE_COMPLETED, DWC_WDS_STATE_FAILED };
typedef struct { u8 ssid[32], wep[32]; int wepMode; char apnum[10]; } DWCWDSData;
BOOL DWC_AC_Create(DWCACConfig *);
int DWC_AC_Process(void);
int DWC_AC_GetStatus(void);
BOOL DWC_AC_Destroy(void);
void DWC_AC_SetSpecifyAp(const void *, const void *, int);
BOOL DWC_AC_StartupGetWDSInfo(DWCWDSData *);
void DWC_AC_CleanupGetWDSInfo(void);
DWCWDSState DWC_AC_ProcessGetWDSInfo(void);
enum { DWC_AC_AP_TYPE_USER1 = 0, DWC_AC_AP_TYPE_SHOP = 4, DWC_AC_AP_TYPE_NINTENDOSPOT = 8,
       DWC_AC_AP_TYPE_FALSE = 255 };
int DWC_AC_GetApType(void);
BOOL DWC_AC_GetApSpotInfo(u8 *);
