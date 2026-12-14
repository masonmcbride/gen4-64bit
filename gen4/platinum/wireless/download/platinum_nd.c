#include "nd_internal.h"
#include <limits.h>
#include <stddef.h>
#include "native_http.h"
#include <stdlib.h>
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

HttpSocketWork gNhttpWork;
OSThread gNhttpThread;
OSMutex gNhttpMutex;
OSMessageQueue gNhttpMessageQueue;
OSMessage gNhttpMessages[1];

BOOL NHTTPi_AppendWire(NhttpWireRequest *wire, const void *data, size_t size)
{
    if (size > SIZE_MAX - wire->size || wire->size + size > INT_MAX) {
        return FALSE;
    }
    size_t needed = wire->size + size;
    if (needed > wire->capacity) {
        size_t capacity = wire->capacity ? wire->capacity * 2 : 1024;
        if (capacity < needed) capacity = needed;
        char *bytes = realloc(wire->data, capacity);
        if (!bytes) return FALSE;
        wire->data = bytes;
        wire->capacity = capacity;
    }
    memcpy(wire->data + wire->size, data, size);
    wire->size = needed;
    return TRUE;
}

static int ContinueRequest(void *context)
{
    HttpRequest *request = context;
    return !atomic_load(&request->cancel);
}

static void RecordProgress(void *context, size_t received, int64_t expected)
{
    HttpRequest *request = context;
    NHTTPi_Lock();
    request->response->bodyLength = (int)received;
    request->contentLength = expected > INT_MAX || expected < 0 ? -1 : (int)expected;
    NHTTPi_Unlock();
}

static BOOL StoreHeaders(HttpResponse *response, const unsigned char *header, size_t length)
{
    size_t count = length < sizeof(response->bytes) ? length : sizeof(response->bytes);
    memcpy(response->bytes, header, count);
    HttpResponseChunk **link = &response->chunks;
    for (size_t offset = count; offset < length; offset += count) {
        HttpResponseChunk *chunk = gNhttpWork.allocFunc(sizeof(*chunk), _Alignof(HttpResponseChunk));
        if (!chunk) return FALSE;
        chunk->next = NULL;
        *link = chunk;
        link = &chunk->next;
        size_t remaining = length - offset;
        count = remaining < sizeof(chunk->bytes) ? remaining : sizeof(chunk->bytes);
        memcpy(chunk->bytes, header + offset, count);
    }
    response->headerLength = (int)length;
    return TRUE;
}

static int TransferRequest(HttpRequest *request)
{
    NhttpWireRequest wire = {0};
    if (!NHTTPi_BuildWireRequest(request, &wire)) {
        free(wire.data);
        return 1;
    }
    HttpResponse *result = request->response;
    HG_HttpResponse native = {0};
    int error = HG_HttpFetchStream(request->url, wire.data, wire.size, 60000, result->body,
                                  result->bodyCapacity, ContinueRequest, RecordProgress, request, &native);
    free(wire.data);
    if (error == 0) {
        error = StoreHeaders(result, native.bytes, native.size) ? 0 : 1;
    } else if (error == 8) {
        error = 6;
    } else if (error == 7) {
        error = 8;
    } else if (error == 2) {
        error = 4;
    } else if (error == 3) {
        error = 5;
    } else {
        error = 10;
    }
    HG_HttpResponseFree(&native);
    return error;
}

void NHTTPi_ThreadMain(void *context)
{
    (void)context;
    while (!atomic_load(&gNhttpWork.quit)) {
        NHTTPi_Lock();
        HttpJob *job = NHTTPi_PopJob();
        gNhttpWork.currentJob = job;
        NHTTPi_Unlock();
        if (!job) {
            NHTTPi_WaitForJob();
            continue;
        }
        HttpRequest *request = job->request;
        int error = atomic_load(&request->cancel) ? 8 : TransferRequest(request);
        NHTTPi_Lock();
        if (atomic_load(&request->cancel)) error = 8;
        gNhttpWork.currentJob = NULL;
        gNhttpWork.freeFunc(job);
        if (error) gNhttpWork.error = error;
        NHTTPi_Unlock();

        HttpResponse *response = request->response;
        response->success = error == 0;
        HttpSocketCallback callback = request->callback;
        void *param = request->param;
        NHTTPi_DestroyRequest(request);
        callback(error, response, param);
    }
}
