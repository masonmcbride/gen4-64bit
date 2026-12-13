#include "global.h"
#include "dwc/auth_internal.h"

#include <base/dwc_memfunc.h>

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
