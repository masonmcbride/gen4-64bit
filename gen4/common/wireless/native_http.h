#ifndef HG_NATIVE_HTTP_H
#define HG_NATIVE_HTTP_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef int (*HG_HttpContinue)(void *context);
typedef struct HG_HttpResponse { unsigned char *bytes; size_t size; int status; } HG_HttpResponse;
/* Returns the original NAS transport result: 0 completed, 2 DNS, 3 connect/TLS,
 * 4 memory/size, 5 I/O, 6 timeout, 7 cancellation. HTTP errors retain their real
 * status and body for the original protocol parser. */
int HG_HttpFetch(const char *url, const char *request, uint32_t timeoutMs,
                 HG_HttpContinue shouldContinue, void *context, HG_HttpResponse *response);

typedef void (*HG_HttpProgress)(void *context, size_t received, int64_t expected);

/* Streams the decoded entity into body. The returned response owns only the
   HTTP status line and headers. Results follow HG_HttpFetch, with 8 for a body
   that exceeds capacity. Callbacks run on the HTTP worker, which owns body. */
int HG_HttpFetchStream(const char *url, const void *request, size_t requestSize,
                       uint32_t timeoutMs, void *body, size_t capacity,
                       HG_HttpContinue shouldContinue, HG_HttpProgress progress,
                       void *context, HG_HttpResponse *response);

void HG_HttpResponseFree(HG_HttpResponse *response);
#ifdef _WIN32
int HG_HttpIsLoopbackUrl(const char *url);
int HG_HttpOpenLoopbackUrl(const char *url);
int HG_CreateUuidString(char out[37]);
#endif
/* Strict original Nintendo NAS trust. unixTime makes validity regression
 * checks deterministic; production always supplies the current clock. */
int HG_HttpValidateNintendoCertificate(const void *der, size_t size, const char *hostname, double unixTime);
#ifdef __cplusplus
}
#endif
#endif
