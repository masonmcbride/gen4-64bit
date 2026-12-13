#include <nitro.h>
#include <nd/DWCi_Nd.h>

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

extern u8 Wifi[];

static atomic_uint allocations;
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

typedef struct {
    int listener;
    char request[2048];
    char url[80];
    char largeHeader[1380];
    const void *payload;
    unsigned size;
    unsigned firstBytes;
    unsigned pauseMs;
    atomic_bool firstSent;
    pthread_t thread;
} Server;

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

static void *Serve(void *context)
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
    server->listener = socket(AF_INET, SOCK_STREAM, 0);
    assert(server->listener >= 0);
    struct sockaddr_in address = {.sin_len = sizeof(address), .sin_family = AF_INET,
                                  .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    assert(bind(server->listener, (struct sockaddr *)&address, sizeof(address)) == 0);
    socklen_t size = sizeof(address);
    assert(getsockname(server->listener, (struct sockaddr *)&address, &size) == 0);
    snprintf(server->url, sizeof(server->url), "http://127.0.0.1:%u/download", ntohs(address.sin_port));
    assert(listen(server->listener, 1) == 0);
    assert(!pthread_create(&server->thread, NULL, Serve, server));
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

int main(void)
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
