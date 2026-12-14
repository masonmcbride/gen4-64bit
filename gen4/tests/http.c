#include <nitro.h>
#include <nd/DWCi_Nd.h>
#include <nitroWiFi/socket.h>
#include <nitroWiFi/ssl.h>
#include <auth/dwc_auth.h>
#include <auth/dwc_svl.h>
#include <base/dwc_memfunc.h>
#include <native_network.h>
#include "dwc/auth_internal.h"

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

static atomic_uint allocations;

static void *AuthAlloc(unsigned long label, long size)
{
    assert(label > UINT32_MAX && size > 0);
    void *ptr = malloc((size_t)size);
    assert(ptr);
    atomic_fetch_add(&allocations, 1);
    return ptr;
}

static void AuthFree(unsigned long label, void *ptr, long size)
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

typedef struct {
    int listener;
    unsigned delayMs;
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

static void *Serve(void *arg)
{
    Server *server = arg;
    struct pollfd ready = {.fd = server->listener, .events = POLLIN};
    assert(poll(&ready, 1, 4000) == 1);
    int fd = accept(server->listener, NULL, NULL);
    assert(fd >= 0);
    int noSigPipe = 1;
    assert(setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, sizeof(noSigPipe)) == 0);
    struct timeval timeout = {.tv_sec = 3};
    assert(setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);

    size_t used = 0;
    while (used < sizeof(server->request) - 1) {
        ssize_t count = recv(fd, server->request + used, sizeof(server->request) - 1 - used, 0);
        assert(count > 0);
        used += (size_t)count;
        char *end = strstr(server->request, "\r\n\r\n");
        char *length = strstr(server->request, "Content-Length: ");
        if (end && (!strncmp(server->request, "GET ", 4) ||
                    (length && strlen(end + 4) >= strtoul(length + 16, NULL, 10)))) {
            break;
        }
    }
    atomic_store(&server->received, TRUE);
    if (server->delayMs) {
        usleep((useconds_t)server->delayMs * 1000);
    }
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

static void Start(Server *server)
{
    listen_on_loopback(server, "ac", Serve);
}

static void CheckRequest(Server *server, const char *action)
{
    assert(pthread_join(server->thread, NULL) == 0);
    close(server->listener);
    assert(!strncmp(server->request, "POST /ac HTTP/", 14));
    assert(strcasestr(server->request, "HTTP_X_GAMECD: CPUE\r\n"));
    char expected[80], encoded[64];
    Encode(action, encoded);
    snprintf(expected, sizeof(expected), "action=%s", encoded);
    assert(strstr(server->request, expected));
}

static void check_auth(void)
{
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
    DWCHttp http;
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
    NetCheckCallbacks callbacks = {AuthAlloc, AuthFree, connection.url};
    assert(DWCi_NetCheck_Start(&callbacks) == 0);
    int checkState;
    do {
        checkState = DWCi_NetCheck_GetState();
        OS_Sleep(1);
    } while (checkState == 0);
    assert(checkState == 11 && DWCi_NetCheck_GetError() == 0);
    DWCi_NetCheck_Destroy();
    assert(!allocations);
    assert(!pthread_join(connection.thread, NULL));
    close(connection.listener);
    assert(!strncmp(connection.request, "GET /ac HTTP/", 13));
    CheckRequest(&registration, "acctcreate");

    DWCACConfig config = {.alloc = (void *(*)(u32, s32))DWC_Alloc,
                          .free = (void (*)(u32, void *, s32))DWC_Free,
                          .option = {.skipNetCheck = TRUE}};
    assert(DWC_AC_Create(&config));
    assert(DWC_AC_Process() == 1 && DWC_AC_GetStatus() == DWC_AC_STATE_COMPLETE);
    assert(DWC_AC_Destroy() && HG_NetIsStarted());
    assert(DWC_AC_Create(&config));
    DWC_AC_SetSpecifyAp("test-ap", NULL, 0);
    assert(DWC_AC_Process() == -1 && DWC_AC_GetStatus() == DWC_AC_STATE_ERROR_START_UP);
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
    struct pollfd ready = {.fd = server->listener, .events = POLLIN};
    assert(poll(&ready, 1, 5000) == 1);
    int client = accept(server->listener, NULL, NULL);
    assert(client >= 0);
    int noSigPipe = 1;
    setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, sizeof(noSigPipe));
    struct timeval timeout = {.tv_sec = 5};
    setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    size_t used = 0;
    while (used < sizeof(server->request) - 1) {
        ssize_t count = recv(client, server->request + used, sizeof(server->request) - 1 - used, 0);
        assert(count > 0);
        used += (size_t)count;
        char *end = strstr(server->request, "\r\n\r\n");
        char *length = strcasestr(server->request, "Content-Length: ");
        if (end && length && strlen(end + 4) >= strtoul(length + 16, NULL, 10)) break;
    }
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
    assert(!pthread_join(server->thread, NULL));
    close(server->listener);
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
