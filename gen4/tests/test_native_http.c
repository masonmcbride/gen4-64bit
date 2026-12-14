/* Actual localhost HTTP endpoints: the native transport must retain errors and
 * redirects, send the real POST body, and support timeout/cancellation. */
#include "native_http.h"
#include "native_network.h"
#include <arpa/inet.h>
#include <assert.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "nas_nintendo_certificate.inc"

typedef struct Server {
    int fd, status, delay, captured;
    unsigned short port;
    char request[4096];
    pthread_t thread;
} Server;
static void *serve(void *arg) {
    Server *s = arg;
    struct pollfd ready = {s->fd, POLLIN, 0};
    if (poll(&ready, 1, 1500) <= 0) return NULL;
    int fd = accept(s->fd, NULL, NULL); if (fd < 0) return NULL;
    int yes = 1; setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));
    struct timeval timeout = {1, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    size_t used = 0;
    while (used < sizeof(s->request)-1) {
        ssize_t n = recv(fd, s->request+used, sizeof(s->request)-1-used, 0);
        if (n <= 0) break;
        used += n; s->request[used] = 0;
        if (strstr(s->request, "\r\n\r\n")) {
            if (strncmp(s->request, "POST", 4) || strstr(s->request, "action=login")) break;
        }
    }
    s->captured = (int)used;
    if (s->delay) usleep((unsigned)s->delay * 1000);
    char response[512];
    int size = snprintf(response, sizeof(response),
        "HTTP/1.1 %d Status\r\nContent-Length: 12\r\nLocation: /do-not-follow\r\nConnection: close\r\n\r\nreal-payload", s->status);
    send(fd, response, (size_t)size, 0); close(fd); return NULL;
}
static void start(Server *s, int status, int delay) {
    memset(s, 0, sizeof(*s)); s->status = status; s->delay = delay;
    s->fd = socket(AF_INET, SOCK_STREAM, 0); assert(s->fd >= 0);
    struct sockaddr_in a = {.sin_len = sizeof(a), .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    assert(bind(s->fd, (struct sockaddr *)&a, sizeof(a)) == 0);
    socklen_t size = sizeof(a); assert(getsockname(s->fd, (struct sockaddr *)&a, &size) == 0);
    s->port = ntohs(a.sin_port); assert(listen(s->fd, 1) == 0);
    assert(pthread_create(&s->thread, NULL, serve, s) == 0);
}
static int stop(void *context) { return 0; }
static int fetch(Server *s, const char *scheme, const char *request, unsigned timeout, HG_HttpContinue cb, HG_HttpResponse *out) {
    char url[128]; snprintf(url, sizeof(url), "%s://127.0.0.1:%u/test", scheme, s->port);
    int result = HG_HttpFetch(url, request, timeout, cb, NULL, out);
    pthread_join(s->thread, NULL); close(s->fd); return result;
}
int main(void) {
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
    for (int i = 0; i < 3; i++) {
        int code = i == 0 ? 200 : i == 1 ? 302 : 503;
        start(&s, code, 0);
        assert(fetch(&s, "http", get, 4000, NULL, &out) == 0);
        assert(out.status == code && out.size && strstr((char *)out.bytes, "real-payload"));
        assert(s.captured && strstr(s.request, "GET /test"));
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
