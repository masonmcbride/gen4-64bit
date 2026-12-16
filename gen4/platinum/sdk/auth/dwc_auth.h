#pragma once
#include <stdint.h>
#include <nitro.h>
#include <auth/util_base64.h>
/* The first argument can be a string address. Windows keeps long at 32 bits. */
typedef void *(*DWCAuthAlloc)(uintptr_t, u32);
typedef void (*DWCAuthFree)(uintptr_t, void *, u32);
typedef int DWCAuthError, DWCAuthIngamesnCheckResult;
enum { DWCAUTH_E_NOERR, DWCAUTH_E_MEMERR = 2, DWCAUTH_E_INVALIDPARAM = 6,
       DWCAUTH_E_ABORT = 20, DWCAUTH_E_FINISH, DWCAUTH_E_NOTINITIALIZED };
enum { DWC_AUTH_INGAMESN_NOT_CHECKED, DWC_AUTH_INGAMESN_VALID, DWC_AUTH_INGAMESN_INVALID };
typedef struct AuthParams {
    u16 ingamesn[26];
    char gsbrcd[12];
    DWCAuthAlloc alloc;
    DWCAuthFree free;
} DWCAuthParam;
typedef struct {
    int returncode;
    char retcode[4], datetime[15], locator[51], token[301], challenge[9], cookie[65];
} DWCAuthResult;
void DWC_Auth_SetCustomNas(const char *);
DWCAuthError DWC_Auth_Create(DWCAuthParam *, void *);
void DWC_Auth_Abort(void);
void DWC_Auth_Destroy(void);
void DWC_Auth_Join(void);
DWCAuthError DWC_Auth_GetError(void);
void DWC_Auth_GetResult(DWCAuthResult *);
extern DWCAuthIngamesnCheckResult DWCauthingamesncheckresult;
