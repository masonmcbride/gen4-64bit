#include "nd_internal.h"
#include <limits.h>
#include <stddef.h>
#include <string.h>

_Static_assert(sizeof(DWCNdFileInfo) == 0xb0, "Download list record size");
_Static_assert(offsetof(DWCNdFileInfo, explain) == 0x22, "Download list description offset");
_Static_assert(offsetof(DWCNdFileInfo, size) == 0xac, "Download list file size offset");

NdEngineWork gNdWork;
int gNdBusy;
OSMutex gNdBusyMutex;
OSMutex gNdMutex;
char gNdGameCode[12], gNdMacAddress[20], gNdApInfo[24], gNdPassword[28], gNdUserAgent[36];
char gNdRhGameCode[12], gNdUserId[24], gNdFileListNumBuffer[128];

BOOL DWCi_NdStartup(DWCNdAlloc alloc, DWCNdFree release, char *url, char *token,
                    char *gameCode, char *password, DWCNdCallback callback)
{
    if (gNdWork.active || gNdWork.shutdownCallback || !alloc || !release || !url || !token ||
        !gameCode || !password || !callback) {
        return FALSE;
    }
    return NdEngine_Init(alloc, release, url, token, gameCode, password, callback);
}

void DWCi_NdCleanupAsync(DWCNdCleanupCallback callback)
{
    if (gNdWork.active) NdEngine_CleanupAsync(callback);
}

DWCNdError DWCi_NdGetError(void)
{
    return (DWCNdError)gNdWork.error;
}

BOOL DWCi_NdSetAttr(char *a, char *b, char *c)
{
    return gNdWork.active == 1 && NdEngine_SetAttrs(a ? a : "", b ? b : "", c ? c : "");
}

BOOL DWCi_NdGetFileListNumAsync(int *count)
{
    return gNdWork.active == 1 && count && NdEngine_GetFileListNumAsync(count);
}

BOOL DWCi_NdGetFileListAsync(DWCNdFileInfo *files, int offset, int count)
{
    return gNdWork.active == 1 && files && offset >= 0 && count >= 0 && count <= INT_MAX / 256 &&
        NdEngine_GetFileListAsync(files, offset, count);
}

BOOL DWCi_NdGetFileAsync(DWCNdFileInfo *file, char *buffer, unsigned capacity)
{
    return gNdWork.active == 1 && file && buffer && file->size <= INT_MAX &&
        memchr(file->name, 0, sizeof(file->name)) && NdEngine_GetFileAsync(file, buffer, capacity);
}

BOOL DWCi_NdCancelAsync(void)
{
    return gNdWork.active == 1 && NdEngine_CancelAsync();
}

BOOL DWCi_NdGetProgress(u32 *received, u32 *contentLength)
{
    int current = 0, total = 0;
    if (!received || !contentLength) return FALSE;
    BOOL pending = gNdWork.active == 1 && NdEngine_GetProgress(&current, &total);
    *received = current;
    *contentLength = total;
    return pending;
}
