#ifndef PLATINUM_NATIVE_HTTP_STREAM_H
#define PLATINUM_NATIVE_HTTP_STREAM_H

#include "native_http.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*HG_HttpProgress)(void *context, size_t received, int64_t expected);

/* Streams the decoded entity into body. The returned response owns only the
   HTTP status line and headers. Results follow HG_HttpFetch, with 8 for a body
   that exceeds capacity. Callbacks run on the HTTP worker, which owns body. */
int HG_HttpFetchStream(const char *url, const void *request, size_t requestSize,
                       uint32_t timeoutMs, void *body, size_t capacity,
                       HG_HttpContinue shouldContinue, HG_HttpProgress progress,
                       void *context, HG_HttpResponse *response);

#ifdef __cplusplus
}
#endif

#endif
