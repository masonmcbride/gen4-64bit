#include "native_network.h"
#ifdef TEST_DWC_HTTP
#include <nitro.h>
#include <nd/DWCi_Nd.h>
#include <ac/dwc_ac.h>
#include <auth/dwc_auth.h>
#include <auth/dwc_svl.h>
#include <base/dwc_memfunc.h>
#include "dwc/auth_internal.h"
extern int DWC_GetCommonValueString(char *key, char *out, char *input, int separator);
#else
#include "native_http.h"
#include "nas_nintendo_certificate.inc"
#endif
#include <arpa/inet.h>
#include <assert.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

typedef struct {
    int listener;
    unsigned delayMs;
    int status;
    atomic_bool received;
    char url[64];
    char body[512];
    char request[4096];
    char largeHeader[1380];
    const void *payload;
    unsigned size;
    unsigned firstBytes;
    unsigned pauseMs;
    atomic_bool firstSent;
    pthread_t thread;
} Server;

/* One loopback listener captures the original SDK and host requests. */
static int receive_request(Server *server, int wait_ms, int read_seconds, int optional)
{
    struct pollfd ready = {.fd = server->listener, .events = POLLIN};
    int count = poll(&ready, 1, wait_ms);
    if (optional && count <= 0) return -1;
    assert(count == 1);
    int fd = accept(server->listener, NULL, NULL);
    if (optional && fd < 0) return -1;
    assert(fd >= 0);
    int noSigPipe = 1;
    struct timeval timeout = {.tv_sec = read_seconds};
    assert(!setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, sizeof(noSigPipe)));
    assert(!setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)));

    char *request = server->request;
    size_t used = 0;
    while (used < sizeof(server->request) - 1) {
        ssize_t n = recv(fd, request + used, sizeof(server->request) - 1 - used, 0);
        if (optional && n <= 0) break;  /* cancellation or TLS client */
        assert(n > 0);
        used += n;
        request[used] = 0;
        const char *body = strstr(request, "\r\n\r\n");
        if (!body) continue;
        const char *length = strcasestr(request, "Content-Length: ");
        if (!strncmp(request, "GET ", 4) ||
            (length && used - (body + 4 - request) >= strtoul(length + 16, NULL, 10)))
            break;
    }
    atomic_store(&server->received, used != 0);
    if (server->delayMs) usleep(server->delayMs * 1000);
    return fd;
}

static void finish_request(Server *server)
{
    assert(!pthread_join(server->thread, NULL));
    close(server->listener);
}

static void listen_on_loopback(Server *server, const char *path, void *(*serve)(void *))
{
    server->listener = socket(AF_INET, SOCK_STREAM, 0);
    assert(server->listener >= 0);
    struct sockaddr_in address = {.sin_len = sizeof(address), .sin_family = AF_INET,
                                  .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    assert(bind(server->listener, (struct sockaddr *)&address, sizeof(address)) == 0);
    socklen_t size = sizeof(address);
    assert(getsockname(server->listener, (struct sockaddr *)&address, &size) == 0);
    snprintf(server->url, sizeof(server->url), "http://127.0.0.1:%u/%s", ntohs(address.sin_port), path);
    assert(listen(server->listener, 1) == 0);
    assert(pthread_create(&server->thread, NULL, serve, server) == 0);
}

#ifdef TEST_DWC_HTTP
static atomic_uint allocations;

static void *AuthAlloc(uintptr_t label, u32 size)
{
    assert(label > UINT32_MAX && size > 0);
    void *ptr = malloc((size_t)size);
    assert(ptr);
    atomic_fetch_add(&allocations, 1);
    return ptr;
}

static void *FailSecondAllocation(uintptr_t label, u32 size)
{
    return allocations ? NULL : AuthAlloc(label, size);
}

static void AuthFree(uintptr_t label, void *ptr, u32 size)
{
    assert(label > UINT32_MAX && ptr && size == 0);
    atomic_fetch_sub(&allocations, 1);
    free(ptr);
}

static void Encode(const char *value, char out[64])
{
    int size = DWC_Auth_Base64Encode(value, strlen(value), out, 63);
    assert(size > 0 && size < 64);
    out[size] = '\0';
}

static void *Serve(void *arg)
{
    Server *server = arg;
    int fd = receive_request(server, 4000, 3, 0);
    char reply[768];
    int size = snprintf(reply, sizeof(reply),
        "HTTP/1.0 200 OK\r\nContent-Length: %zu\r\nDate: Fri, 03 Mar 2006 01:28:13 GMT\r\n"
        "Set-Cookie: session-fixture\r\nConnection: close\r\n\r\n%s", strlen(server->body), server->body);
    assert(size > 0 && size < sizeof(reply));
    ssize_t sent = send(fd, reply, (size_t)size, 0);
    assert(server->delayMs || sent == size);
    close(fd);
    return NULL;
}

static void Start(Server *server)
{
    listen_on_loopback(server, "ac", Serve);
}

static void CheckRequest(Server *server, const char *action)
{
    finish_request(server);
    assert(!strncmp(server->request, "POST /ac HTTP/", 14));
    assert(strcasestr(server->request, "HTTP_X_GAMECD: CPUE\r\n"));
    char expected[80], encoded[64];
    Encode(action, encoded);
    snprintf(expected, sizeof(expected), "action=%s", encoded);
    assert(strstr(server->request, expected));
}

static void check_auth(void)
{
    /* The status parser must preserve the full address of its input. */
    char data[] = "/VER2/skip/VER/123/SCM/8", value[16];
    assert(DWC_GetCommonValueString("VER", value, data, '/') == 3 && !strcmp(value, "123"));
    assert(DWC_GetCommonValueString("SCM", value, data, '/') == 1 && !strcmp(value, "8"));
    assert(DWC_GetCommonValueString("SCN", value, data, '/') == -1);

    setenv("PLATINUM_WFC_BACKEND", "local", 1);
    memcpy((void *)(HW_ROM_HEADER_BUF + 12), "CPUE01", 6);
    OS_Init();
    RTC_Init();
    assert(HG_NetStart() == 0);

    char retcode[64], token[64], challenge[64], host[64], status[64];
    Encode("001", retcode);
    Encode("local-login-token", token);
    Encode("sample12", challenge);
    Server auth = {0};
    snprintf(auth.body, sizeof(auth.body), "returncd=%s&token=%s&challenge=%s", retcode, token, challenge);
    Start(&auth);
    DWC_Auth_SetCustomNas(auth.url);
    DWCAuthParam param = {.alloc = AuthAlloc, .free = AuthFree};
    NasHttp http;
    assert(DWC_Auth_GetError() == DWCAUTH_E_NOTINITIALIZED);
    assert(DWC_Auth_Create(&param, &http) == DWCAUTH_E_NOERR);
    assert(DWC_Auth_Create(&param, &http) == DWCAUTH_E_MEMERR);
    DWC_Auth_Join();
    assert(DWC_Auth_GetError() == DWCAUTH_E_FINISH);
    DWCAuthResult result;
    DWC_Auth_GetResult(&result);
    assert(result.returncode == 20001 && !strcmp(result.token, "local-login-token"));
    assert(!strcmp(result.challenge, "sample12") && !strcmp(result.cookie, "session-fixture"));
    DWC_Auth_Destroy();
    DWC_Auth_Destroy();
    assert(!allocations);
    CheckRequest(&auth, "acctcreate");

    Server aborted = {.delayMs = 400};
    Start(&aborted);
    DWC_Auth_SetCustomNas(aborted.url);
    assert(DWC_Auth_Create(&param, &http) == DWCAUTH_E_NOERR);
    while (!atomic_load(&aborted.received)) {
        OS_Sleep(1);
    }
    DWC_Auth_Abort();
    assert(DWC_Auth_GetError() == DWCAUTH_E_ABORT);
    DWC_Auth_Destroy();
    assert(!allocations);
    CheckRequest(&aborted, "acctcreate");

    Encode("local-download-host", host);
    Encode("service-fixture", token);
    Encode("Y", status);
    Server svl = {0};
    snprintf(svl.body, sizeof(svl.body), "returncd=%s&svchost=%s&servicetoken=%s&statusdata=%s", retcode, host, token, status);
    Start(&svl);
    DWC_Auth_SetCustomNas(svl.url);
    DWCSvlResult service;
    assert(DWC_Svl_Init(AuthAlloc, AuthFree));
    assert(DWC_Svl_Process() == DWC_SVL_STATE_IDLE);
    assert(DWC_Svl_GetTokenAsync("1234", &service));
    DWCSvlState state;
    do {
        state = DWC_Svl_Process();
        OS_Sleep(1);
    } while (state == DWC_SVL_STATE_HTTP);
    assert(state == DWC_SVL_STATE_SUCCESS && service.status);
    assert(!strcmp(service.svlhost, "local-download-host") && !strcmp(service.svltoken, "service-fixture"));
    DWC_Svl_Cleanup();
    assert(!allocations);
    CheckRequest(&svl, "SVCLOC");

    Server connection = {0}, registration = {0};
    snprintf(registration.body, sizeof(registration.body), "returncd=%s", retcode);
    Start(&connection);
    Start(&registration);
    DWC_Auth_SetCustomNas(registration.url);
    NetCheckCallbacks callbacks = {FailSecondAllocation, AuthFree, connection.url};
    assert(DWCi_NetCheck_Start(&callbacks) == 4);
    assert(!allocations && !gDwcNetCheckState.work && !gDwcNetCheckState.http);
    DWCi_NetCheck_Destroy();
    callbacks.alloc = AuthAlloc;
    assert(DWCi_NetCheck_Start(&callbacks) == 0);
    int checkState;
    do {
        checkState = DWCi_NetCheck_GetState();
        OS_Sleep(1);
    } while (checkState == 0);
    assert(checkState == 11 && DWCi_NetCheck_GetError() == 0);
    DWCi_NetCheck_Destroy();
    assert(!allocations);
    finish_request(&connection);
    assert(!strncmp(connection.request, "GET /ac HTTP/", 13));
    CheckRequest(&registration, "acctcreate");

    DWCACConfig config = {.alloc = DWC_Alloc,
                          .free = DWC_Free,
                          .option = {.skipNetCheck = TRUE}};
    assert(DWC_AC_Create(&config));
    assert(DWC_AC_Process() == 1 && DWC_AC_GetStatus() == DWC_AC_STATE_COMPLETE);
    assert(DWC_AC_Destroy() && HG_NetIsStarted());
    assert(DWC_AC_Create(&config));
    DWC_AC_SetSpecifyAp("test-ap", NULL, 0);
    assert(DWC_AC_Process() == -1 && DWC_AC_GetStatus() == DWC_AC_STATE_ERROR_START_UP);
    assert(DWC_AC_Destroy() && HG_NetIsStarted());
    assert(DWC_AC_Create(&config));
    HG_NetStop();
    assert(HG_NetIsStarted());
    assert(DWC_AC_Destroy() && !HG_NetIsStarted());
    assert(DWC_AC_Create(&config) && HG_NetIsStarted());
    assert(!HG_NetStart());
    assert(DWC_AC_Destroy() && HG_NetIsStarted());
    HG_NetStop();
}

static atomic_int completed;
static atomic_bool cleaned;
static DWCNdCallbackReason reason;
static DWCNdError error;

static void *Allocate(u32 size, int alignment)
{
    void *ptr = NULL;
    assert(!posix_memalign(&ptr, alignment < sizeof(void *) ? sizeof(void *) : alignment, size));
    atomic_fetch_add(&allocations, 1);
    return ptr;
}

static void Release(void *ptr)
{
    assert(ptr);
    atomic_fetch_sub(&allocations, 1);
    free(ptr);
}

static void Complete(DWCNdCallbackReason receivedReason, DWCNdError receivedError, int serverError)
{
    (void)serverError;
    reason = receivedReason;
    error = receivedError;
    atomic_fetch_add(&completed, 1);
}

static void Cleaned(void)
{
    atomic_store(&cleaned, TRUE);
}

static void SendBytes(int fd, const void *bytes, size_t size, BOOL allowClosed)
{
    const char *p = bytes;
    while (size) {
        ssize_t sent = send(fd, p, size, 0);
        if (sent < 0 && allowClosed) return;
        assert(sent > 0);
        size -= (size_t)sent;
        p += sent;
    }
}

static void *ServeDownload(void *context)
{
    Server *server = context;
    int client = receive_request(server, 5000, 5, 0);
    char header[1536];
    memset(server->largeHeader, 'A', sizeof(server->largeHeader) - 1);
    int headerSize = snprintf(header, sizeof(header),
        "HTTP/1.1 200 OK\r\nX-Padding: %s\r\nContent-Length: %u\r\nConnection: close\r\n\r\n",
        server->largeHeader, server->size);
    assert(headerSize > 0 && headerSize < sizeof(header));
    SendBytes(client, header, (size_t)headerSize, FALSE);
    SendBytes(client, server->payload, server->firstBytes, TRUE);
    atomic_store(&server->firstSent, TRUE);
    if (server->pauseMs) usleep(server->pauseMs * 1000);
    SendBytes(client, (const char *)server->payload + server->firstBytes,
              server->size - server->firstBytes, TRUE);
    close(client);
    return NULL;
}

static void Setup(Server *server)
{
    listen_on_loopback(server, "download", ServeDownload);
    char gameCode[] = "CPUE", password[] = "0123456789ABCDEF", token[] = "sdk-token";
    completed = 0;
    cleaned = FALSE;
    assert(DWCi_NdStartup(Allocate, Release, server->url, token, gameCode, password, Complete));
    assert(!DWCi_NdStartup(Allocate, Release, server->url, token, gameCode, password, Complete));
}

static void Check(Server *server, DWCNdCallbackReason expected, DWCNdError result, const char *action)
{
    while (!atomic_load(&completed)) OS_Sleep(1);
    assert(completed == 1 && reason == expected && error == result);
    finish_request(server);
    assert(!strncmp(server->request, "POST /download HTTP/", 20));
    assert(strstr(server->request, action) && strstr(server->request, "&token=sdk%2Dtoken"));
    DWCi_NdCleanupAsync(Cleaned);
    while (!atomic_load(&cleaned)) OS_Sleep(1);
    assert(!allocations);
}

static void check_download(void)
{
    setenv("PLATINUM_WFC_BACKEND", "local", 1);
    memcpy((void *)(HW_ROM_HEADER_BUF + 12), "CPUE01", 6);
    Wifi[0] = 1;
    OS_Init();

    Server count = {.payload = "123", .size = 3};
    Setup(&count);
    char attr[] = "x";
    assert(DWCi_NdSetAttr(attr, NULL, NULL));
    int files = -1;
    assert(DWCi_NdGetFileListNumAsync(&files));
    Check(&count, DWC_ND_CBREASON_GETFILELISTNUM, DWC_ND_ERROR_NONE, "&action=Y291bnQ%2A");
    assert(files == 123 && strstr(count.request, "&attr1=eA%2A%2A"));

    const char listBody[] = "event.pgt\tQQA*\tparam1\tparam2\tparam3\t5\r\n";
    Server list = {.payload = listBody, .size = sizeof(listBody) - 1};
    Setup(&list);
    DWCNdFileInfo file;
    assert(DWCi_NdGetFileListAsync(&file, 0, 1));
    Check(&list, DWC_ND_CBREASON_GETFILELIST, DWC_ND_ERROR_NONE, "&action=bGlzdA%2A%2A");
    assert(!strcmp(file.name, "event.pgt") && file.explain[0] == 'A' && file.size == 5);
    assert(!strcmp(file.param1, "param1") && !strcmp(file.param3, "param3"));

    static unsigned char binary[32768];
    for (unsigned i = 0; i < sizeof(binary); ++i) binary[i] = (unsigned char)i;
    file.size = sizeof(binary);
    Server contents = {.payload = binary, .size = sizeof(binary), .firstBytes = 16384, .pauseMs = 400};
    Setup(&contents);
    unsigned char buffer[sizeof(binary)] = {0};
    assert(DWCi_NdGetFileAsync(&file, (char *)buffer, sizeof(buffer)));
    u32 received = 0, expected = 0;
    while (received == 0 && !atomic_load(&completed)) {
        assert(DWCi_NdGetProgress(&received, &expected));
        OS_Sleep(1);
    }
    assert(received > 0 && received <= contents.firstBytes && expected == sizeof(binary));
    Check(&contents, DWC_ND_CBREASON_GETFILE, DWC_ND_ERROR_NONE, "&action=Y29udGVudHM%2A");
    assert(!memcmp(buffer, binary, sizeof(binary)));

    Server overflow = {.payload = binary, .size = 5};
    file.size = 4;
    Setup(&overflow);
    unsigned char guarded[5] = {0, 0, 0, 0, 0xa5};
    assert(DWCi_NdGetFileAsync(&file, (char *)guarded, 4));
    Check(&overflow, DWC_ND_CBREASON_GETFILE, DWC_ND_ERROR_BUFFULL, "&action=Y29udGVudHM%2A");
    assert(guarded[4] == 0xa5);

    Server cancel = {.payload = binary, .size = sizeof(binary), .firstBytes = 16384, .pauseMs = 250};
    file.size = sizeof(binary);
    Setup(&cancel);
    assert(DWCi_NdGetFileAsync(&file, (char *)buffer, sizeof(buffer)));
    while (!atomic_load(&cancel.firstSent)) OS_Sleep(1);
    assert(DWCi_NdCancelAsync());
    Check(&cancel, DWC_ND_CBREASON_GETFILE, DWC_ND_ERROR_CANCELED, "&action=Y29udGVudHM%2A");
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    if (!strcmp(argv[1], "auth")) check_auth();
    else if (!strcmp(argv[1], "download")) check_download();
    else return 2;
    return 0;
}

#else
/* Actual localhost HTTP endpoints: the native transport must retain errors and
 * redirects, send the real POST body, and support timeout/cancellation. */
static void *serve(void *arg) {
    Server *s = arg;
    int fd = receive_request(s, 1500, 1, 1);
    if (fd < 0) return NULL;
    char response[512];
    int size = snprintf(response, sizeof(response),
        "HTTP/1.1 %d Status\r\nContent-Length: 12\r\nLocation: /do-not-follow\r\nConnection: close\r\n\r\nreal-payload", s->status);
    assert(size > 0 && size < sizeof(response));
    send(fd, response, (size_t)size, 0);
    close(fd);
    return NULL;
}
static void start(Server *s, int status, int delay) {
    *s = (Server){.status = status, .delayMs = delay};
    listen_on_loopback(s, "test", serve);
}

static int stop(void *context) { return 0; }
static int fetch(Server *s, const char *scheme, const char *request, unsigned timeout, HG_HttpContinue cb, HG_HttpResponse *out) {
    char url[128];
    snprintf(url, sizeof(url), "%s%s", scheme, strchr(s->url, ':'));
    int result = HG_HttpFetch(url, request, timeout, cb, NULL, out);
    finish_request(s);
    return result;
}
int main(void) {
    assert(HG_HttpIsLoopbackUrl("http://127.0.0.1:5081/test"));
    assert(HG_HttpIsLoopbackUrl("https://LOCALHOST/test"));
    assert(!HG_HttpIsLoopbackUrl(NULL) && !HG_HttpIsLoopbackUrl("file://localhost/test"));
    assert(!HG_HttpIsLoopbackUrl("https://localhost.example.com/"));
    assert(!HG_HttpIsLoopbackUrl("") && !HG_HttpIsLoopbackUrl("/relative"));
    assert(!HG_HttpIsLoopbackUrl("http:///missing-host"));
    assert(!HG_HttpIsLoopbackUrl("http://user@localhost/"));
    char first[37], second[37];
    assert(HG_CreateUuidString(first) && HG_CreateUuidString(second));
    assert(strlen(first) == 36 && strlen(second) == 36 && strcmp(first, second));
    setenv(HG_WFC_BACKEND_ENV,"local",1);
    HG_HttpResponse blocked;
    assert(HG_HttpFetch("http://example.com/ac","POST /ac HTTP/1.1\r\nHost: example.com\r\n\r\n",1000,NULL,NULL,&blocked)==3);
    assert(!blocked.bytes);
    unsetenv(HG_WFC_BACKEND_ENV);
    const double validTime=1795220937;
    assert(HG_HttpValidateNintendoCertificate(nasCertificate,sizeof(nasCertificate),"nas.nintendowifi.net",validTime));
    assert(!HG_HttpValidateNintendoCertificate(nasCertificate,sizeof(nasCertificate),"example.com",validTime));
    assert(!HG_HttpValidateNintendoCertificate(nasCertificate,sizeof(nasCertificate),"nas.nintendowifi.net",0));
    assert(!HG_HttpValidateNintendoCertificate(nasCertificate,sizeof(nasCertificate),"nas.nintendowifi.net",2208988800.));
    assert(!HG_HttpValidateNintendoCertificate(nasCertificate,sizeof(nasCertificate)-1,"nas.nintendowifi.net",validTime));
    unsigned char changed[sizeof(nasCertificate)]; memcpy(changed,nasCertificate,sizeof(changed));
    changed[sizeof(changed)-1]^=1;
    assert(!HG_HttpValidateNintendoCertificate(changed,sizeof(changed),"nas.nintendowifi.net",validTime));
    memcpy(changed,nasCertificate,sizeof(changed)); changed[100]^=1;
    assert(!HG_HttpValidateNintendoCertificate(changed,sizeof(changed),"nas.nintendowifi.net",validTime));
    const char *get = "GET /test HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n";
    Server s; HG_HttpResponse out;
    const int codes[] = {200, 302, 503};
    for (size_t i = 0; i < sizeof(codes) / sizeof(codes[0]); i++) {
        int code = codes[i];
        start(&s, code, 0);
        assert(fetch(&s, "http", get, 4000, NULL, &out) == 0);
        assert(out.status == code && out.size && strstr((char *)out.bytes, "real-payload"));
        assert(atomic_load(&s.received) && strstr(s.request, "GET /test"));
        HG_HttpResponseFree(&out); assert(!out.bytes && !out.size);
    }
    start(&s, 200, 0);
    const char *post = "POST /test HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 12\r\n\r\naction=login";
    assert(fetch(&s, "http", post, 4000, NULL, &out) == 0 && out.status == 200);
    assert(strstr(s.request, "action=login")); HG_HttpResponseFree(&out);
    start(&s, 200, 200);
    assert(fetch(&s, "http", get, 4000, stop, &out) == 7 && !out.bytes);
    start(&s, 200, 200);
    assert(fetch(&s, "http", get, 30, NULL, &out) == 6 && !out.bytes);
    start(&s, 200, 0);
    assert(fetch(&s, "https", get, 2000, NULL, &out) != 0 && !out.bytes);
    puts("PASS native HTTP: real GET/POST, redirect/error status, cancellation, timeout, TLS rejects plaintext");
    return 0;
}
#endif
