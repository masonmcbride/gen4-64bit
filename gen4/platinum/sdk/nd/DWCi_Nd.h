#pragma once
#include <nitro.h>
typedef int DWCNdError, DWCNdCallbackReason;
enum { DWC_ND_ERROR_NONE, DWC_ND_ERROR_ALLOC, DWC_ND_ERROR_BUSY, DWC_ND_ERROR_HTTP,
       DWC_ND_ERROR_BUFFULL, DWC_ND_ERROR_DLSERVER, DWC_ND_ERROR_CANCELED };
enum { DWC_ND_CBREASON_INITIALIZE, DWC_ND_CBREASON_GETFILELISTNUM,
       DWC_ND_CBREASON_GETFILELIST, DWC_ND_CBREASON_GETFILE };
typedef struct {
    char name[33];
    s16 explain[51];
    char param1[11], param2[11], param3[11];
    u32 size;
} DWCNdFileInfo;
typedef void *(*DWCNdAlloc)(u32, int);
typedef void (*DWCNdFree)(void *);
typedef void (*DWCNdCallback)(DWCNdCallbackReason, DWCNdError, int);
typedef void (*DWCNdCleanupCallback)(void);
BOOL DWCi_NdStartup(DWCNdAlloc, DWCNdFree, char *, char *, char *, char *, DWCNdCallback);
void DWCi_NdCleanupAsync(DWCNdCleanupCallback);
int DWCi_NdGetError(void);
BOOL DWCi_NdSetAttr(char *, char *, char *);
BOOL DWCi_NdGetFileListNumAsync(int *);
BOOL DWCi_NdGetFileListAsync(DWCNdFileInfo *, int, int);
BOOL DWCi_NdGetFileAsync(DWCNdFileInfo *, char *, unsigned);
BOOL DWCi_NdCancelAsync(void);
BOOL DWCi_NdGetProgress(u32 *, u32 *);
