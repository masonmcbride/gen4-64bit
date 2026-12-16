#pragma once
#include <auth/dwc_auth.h>
typedef int DWCSvlState;
enum { DWC_SVL_STATE_DIRTY, DWC_SVL_STATE_IDLE, DWC_SVL_STATE_HTTP, DWC_SVL_STATE_SUCCESS,
       DWC_SVL_STATE_ERROR, DWC_SVL_STATE_CANCELED, DWC_SVL_TOKEN_LENGTH = 300 };
typedef struct {
    int status;
    char svlhost[65], svltoken[301];
} DWCSvlResult;
BOOL DWC_Svl_Init(DWCAuthAlloc, DWCAuthFree);
void DWC_Svl_Cleanup(void);
BOOL DWC_Svl_GetTokenAsync(char *, DWCSvlResult *);
DWCSvlState DWC_Svl_Process(void);
void DWC_Svl_Abort(void);
