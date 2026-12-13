#include "nd_internal.h"
#include "native_http_stream.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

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
