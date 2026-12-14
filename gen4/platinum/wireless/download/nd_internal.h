#ifndef PLATINUM_ND_INTERNAL_H
#define PLATINUM_ND_INTERNAL_H

#include <nitro.h>
#include <nd/DWCi_Nd.h>
#include "dwc/http_socket_internal.h"

typedef struct NdEngineWork {
    DWCNdCleanupCallback shutdownCallback;
    int hasApInfo;
    char *token;
    DWCNdAlloc allocFunc;
    char *url;
    int active;
    DWCNdCallback callback;
    int error;
    DWCNdFree freeFunc;
    int requestId;
    char *strings[3];
} NdEngineWork;

extern NdEngineWork gNdWork;
extern const char gNhttpDefaultBoundary[20];

int NdEngine_Init(DWCNdAlloc alloc, DWCNdFree release, const char *url, const char *token,
                  const char *gameCode, const char *password, DWCNdCallback callback);
void NdEngine_CleanupAsync(DWCNdCleanupCallback callback);
int NdEngine_SetAttrs(const char *a, const char *b, const char *c);
int NdEngine_GetFileListNumAsync(int *count);
int NdEngine_GetFileListAsync(DWCNdFileInfo *list, int offset, int count);
int NdEngine_GetFileAsync(DWCNdFileInfo *info, void *out, u32 capacity);
int NdEngine_GetProgress(int *received, int *total);
int NdEngine_CancelAsync(void);

typedef struct NhttpWireRequest {
    char *data;
    size_t size;
    size_t capacity;
} NhttpWireRequest;

BOOL NHTTPi_AppendWire(NhttpWireRequest *wire, const void *data, size_t size);
BOOL NHTTPi_BuildWireRequest(HttpRequest *request, NhttpWireRequest *wire);

#endif
