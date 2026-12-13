/* Native macOS transport. No radio model, simulated peer, or server-success
 * response. Only kernel socket results cross the SOC boundary. */
#include "native_network.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netdb.h>
#include <poll.h>
#include <pthread.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

_Static_assert(sizeof(HG_NetAddress) == 8 && offsetof(HG_NetAddress, ip) == 4, "SOC address ABI");
_Static_assert(sizeof(HG_NetPollFd) == 8, "SOC poll ABI");
enum { HANDLE_COUNT = 128 };
static pthread_mutex_t netLock = PTHREAD_MUTEX_INITIALIZER;
static struct { int fd, handle; } sockets[HANDLE_COUNT];
static int controlFd = -1;
static uint32_t serial;

/* Values used by the original SOCL implementations: would-block, operation
 * in progress, invalid argument, invalid socket, disconnected, transport error. */
static int error(int e) {
    switch (e) {
    case EAGAIN: return -6;
    case EINPROGRESS: case EALREADY: return -26;
    case EINVAL: case EAFNOSUPPORT: case EPROTONOSUPPORT: return -28;
    case EBADF: case ENOTSOCK: return -39;
    case ENOTCONN: return -56;
    default: return -76;
    }
}
static int finish(int fd, int result, int e) {
    close(fd);
    return result < 0 ? error(e) : result;
}
static int own(int fd) {
    pthread_mutex_lock(&netLock);
    int result = -49;
    for (int i = 0; i < HANDLE_COUNT; i++) {
        if (sockets[i].handle) continue;
        if (controlFd < 0 || serial >= INT_MAX - 65536u) break;
        result = (int)(65536u + ++serial);
        sockets[i].fd = fd;
        sockets[i].handle = result;
        break;
    }
    pthread_mutex_unlock(&netLock);
    if (result < 0) close(fd);
    return result;
}
/* Duplicate the descriptor while ownership is locked. A concurrent close can
 * never redirect an in-flight operation to a newly reused descriptor/handle. */
static int borrow(int handle) {
    int fd = -1;
    pthread_mutex_lock(&netLock);
    for (int i = 0; i < HANDLE_COUNT; i++) {
        if (sockets[i].handle != handle || handle <= 0) continue;
        fd = fcntl(sockets[i].fd, F_DUPFD_CLOEXEC, 0);
        break;
    }
    pthread_mutex_unlock(&netLock);
    return fd;
}
static int prepare(int fd) {
    if (fd < 0) return error(errno);
    int yes = 1;
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes)) < 0) {
        int e = errno; close(fd); return error(e);
    }
    return own(fd);
}
static int addressIn(const HG_NetAddress *in, struct sockaddr_in *out) {
    if (!in || in->family != 2 || in->length != 8) return 0;
    memset(out, 0, sizeof(*out));
    out->sin_len = sizeof(*out); out->sin_family = AF_INET;
    out->sin_port = in->port; out->sin_addr.s_addr = in->ip;
    return 1;
}
static void addressOut(const struct sockaddr_in *in, HG_NetAddress *out) {
    if (!out) return;
    *out = (HG_NetAddress){8, 2, in->sin_port, in->sin_addr.s_addr};
}
int HG_NetStart(void) {
    pthread_mutex_lock(&netLock);
    if (controlFd < 0) {
        controlFd = socket(AF_INET, SOCK_DGRAM, 0);
        if (controlFd >= 0 && fcntl(controlFd, F_SETFD, FD_CLOEXEC) < 0) {
            int e = errno; close(controlFd); controlFd = -1; errno = e;
        }
    }
    int result = controlFd < 0 ? error(errno) : 0;
    pthread_mutex_unlock(&netLock);
    return result;
}
int HG_NetIsStarted(void) {
    pthread_mutex_lock(&netLock); int started = controlFd >= 0;
    pthread_mutex_unlock(&netLock); return started;
}
void HG_NetStop(void) {
    pthread_mutex_lock(&netLock);
    for (int i = 0; i < HANDLE_COUNT; i++) if (sockets[i].handle) {
        shutdown(sockets[i].fd, SHUT_RDWR);
        close(sockets[i].fd); sockets[i].handle = 0;
    }
    if (controlFd >= 0) close(controlFd);
    controlFd = -1;
    pthread_mutex_unlock(&netLock);
}
int HG_NetSocket(int domain, int type, int protocol) {
    if (!HG_NetIsStarted()) return -39;
    if (domain != 2 || (type != 1 && type != 2) ||
        (protocol != 0 && protocol != (type == 1 ? IPPROTO_TCP : IPPROTO_UDP))) return -28;
    return prepare(socket(AF_INET, type == 1 ? SOCK_STREAM : SOCK_DGRAM, protocol));
}
int HG_NetBind(int handle, const HG_NetAddress *address) {
    struct sockaddr_in a;
    if (!addressIn(address, &a)) return -28;
    int fd = borrow(handle); if (fd < 0) return -39;
    int r = bind(fd, (struct sockaddr *)&a, sizeof(a)); return finish(fd, r, errno);
}
int HG_NetConnect(int handle, const HG_NetAddress *address) {
    struct sockaddr_in a;
    if (!addressIn(address, &a)) return -28;
    if (HG_NetUseLocal()) {
        if ((ntohl(a.sin_addr.s_addr)&0xff000000)!=0x7f000000) return -28;
        /* GameSpy GHTTP uses the original TCP socket path, not HG_HttpFetch.
         * Route its local HTTP connection to the existing WFC HTTP backend.
         * Preserve the original URL, Host header, and application protocol. */
        if (ntohs(a.sin_port) == 80) {
            a.sin_port = htons(9000);
        }
    }
    int fd = borrow(handle); if (fd < 0) return -39;
    int r = connect(fd, (struct sockaddr *)&a, sizeof(a)); return finish(fd, r, errno);
}
int HG_NetListen(int handle, int backlog) {
    int fd = borrow(handle); if (fd < 0) return -39;
    int r = listen(fd, backlog); return finish(fd, r, errno);
}
int HG_NetAccept(int handle, HG_NetAddress *address) {
    int fd = borrow(handle); if (fd < 0) return -39;
    struct sockaddr_in a; socklen_t size = sizeof(a);
    int accepted = accept(fd, (struct sockaddr *)&a, &size), e = errno;
    close(fd);
    if (accepted < 0) return error(e);
    if (a.sin_family != AF_INET || size != sizeof(a)) { close(accepted); return -28; }
    int result = prepare(accepted);
    if (result >= 0) addressOut(&a, address);
    return result;
}
int HG_NetGetSockName(int handle, HG_NetAddress *address) {
    if (!address) return -28;
    int fd = borrow(handle); if (fd < 0) return -39;
    struct sockaddr_in a; socklen_t size = sizeof(a);
    int r = getsockname(fd, (struct sockaddr *)&a, &size), e = errno;
    if (!r) addressOut(&a, address);
    return finish(fd, r, e);
}
int HG_NetRecv(int handle, void *data, int size, int flags, HG_NetAddress *from) {
    if (size < 0 || (!data && size) || (flags & ~6)) return -28;
    int fd = borrow(handle); if (fd < 0) return -39;
    struct sockaddr_in a; socklen_t bytes = sizeof(a);
    int nativeFlags = ((flags & 2) ? MSG_PEEK : 0) | ((flags & 4) ? MSG_DONTWAIT : 0);
    ssize_t r = recvfrom(fd, data, (size_t)size, nativeFlags, (struct sockaddr *)&a, &bytes);
    int e = errno;
    if (r >= 0 && from) addressOut(&a, from);
    return finish(fd, (int)r, e);
}
int HG_NetSend(int handle, const void *data, int size, int flags, const HG_NetAddress *to) {
    if (size < 0 || (!data && size) || (flags & ~4)) return -28;
    struct sockaddr_in a;
    if (to && !addressIn(to, &a)) return -28;
    if (to && HG_NetUseLocal() && (ntohl(a.sin_addr.s_addr)&0xff000000)!=0x7f000000) return -28;
    int fd = borrow(handle); if (fd < 0) return -39;
    ssize_t r = sendto(fd, data, (size_t)size, (flags & 4) ? MSG_DONTWAIT : 0,
                      to ? (struct sockaddr *)&a : NULL, to ? sizeof(a) : 0);
    return finish(fd, (int)r, errno);
}
int HG_NetShutdown(int handle, int how) {
    if (how < 0 || how > 2) return -28;
    int fd = borrow(handle); if (fd < 0) return -39;
    int r = shutdown(fd, how); return finish(fd, r, errno);
}
int HG_NetClose(int handle) {
    int result = -39;
    pthread_mutex_lock(&netLock);
    for (int i = 0; i < HANDLE_COUNT; i++) if (handle > 0 && sockets[i].handle == handle) {
        result = close(sockets[i].fd); int e = errno;
        sockets[i].handle = 0; if (result < 0) result = error(e); break;
    }
    pthread_mutex_unlock(&netLock); return result;
}
int HG_NetFcntl(int handle, int command, int flags) {
    int fd = borrow(handle); if (fd < 0) return -39;
    int r = fcntl(fd, F_GETFL), e = errno;
    if (r >= 0) {
        if (command == 3) r = (r & O_NONBLOCK) ? 4 : 0;
        else if (command == 4 && !(flags & ~4)) {
            r = fcntl(fd, F_SETFL, (r & ~O_NONBLOCK) | ((flags & 4) ? O_NONBLOCK : 0)); e = errno;
        } else { r = -1; e = EINVAL; }
    }
    return finish(fd, r, e);
}
int HG_NetPoll(HG_NetPollFd *fds, uint32_t count, int64_t ticks) {
    if (count > HANDLE_COUNT || (count && !fds) || ticks < -1) return -28;
    struct pollfd native[HANDLE_COUNT];
    int invalid = 0;
    for (uint32_t i = 0; i < count; i++) {
        fds[i].revents = 0;
        native[i] = (struct pollfd){borrow(fds[i].fd),
            ((fds[i].events & 1) ? POLLIN : 0) | ((fds[i].events & 8) ? POLLOUT : 0), 0};
        if (native[i].fd < 0) { fds[i].revents = 0x80; invalid++; }
    }
    int ms = ticks < 0 ? -1 : ticks > (INT_MAX * INT64_C(33513982)) / 64000 ? INT_MAX :
             (int)((ticks * 64000 + 33513981) / 33513982);
    int r = poll(native, count, invalid ? 0 : ms), e = errno;
    int hits = 0;
    for (uint32_t i = 0; i < count; i++) {
        short n = native[i].revents;
        fds[i].revents |= ((n & POLLIN) ? 1 : 0) | ((n & POLLOUT) ? 8 : 0) |
            ((n & POLLERR) ? 0x20 : 0) | ((n & POLLHUP) ? 0x40 : 0) | ((n & POLLNVAL) ? 0x80 : 0);
        if (fds[i].revents) hits++;
        if (native[i].fd >= 0) close(native[i].fd);
    }
    return r < 0 ? error(e) : hits;
}
int HG_NetUseWiimmfi(void) {
    const char *backend=getenv("HEARTGOLD_WFC_BACKEND");
    return backend && !strcmp(backend,"wiimmfi");
}
int HG_NetUseLocal(void) {
    const char *backend=getenv("HEARTGOLD_WFC_BACKEND");
    return backend && !strcmp(backend,"local");
}
int HG_NetServiceHost(const char *name, char *output, size_t capacity) {
    if (!name || !output || !capacity) return -28;
    const char *suffix=".nintendowifi.net";
    size_t length=strlen(name), suffixLength=strlen(suffix);
    if (HG_NetUseLocal()) {
        if (!strcasecmp(name, "sdkdev.gamespy.com") ||
            !strcasecmp(name, "ishikawa.servebeer.com")) {
            if (capacity < sizeof("127.0.0.1")) return -28;
            memcpy(output, "127.0.0.1", sizeof("127.0.0.1"));
            return 1;
        }
        if (length>suffixLength && !strcasecmp(name+length-suffixLength,suffix)) {
            if (capacity<sizeof("127.0.0.1")) return -28;
            memcpy(output,"127.0.0.1",sizeof("127.0.0.1")); return 1;
        }
        if (strcasecmp(name,"localhost") && strcmp(name,"127.0.0.1")) return -28;
    }
    if (HG_NetUseWiimmfi() && length>suffixLength &&
        !strcasecmp(name+length-suffixLength,suffix)) {
        int needed=snprintf(output,capacity,"%.*s.wiimmfi.de",(int)(length-suffixLength),name);
        return needed<0 || (size_t)needed>=capacity ? -28 : 1;
    }
    if (length>=capacity) return -28;
    memcpy(output,name,length+1); return 0;
}
int HG_NetParseIPv4(const char *name, uint32_t *address) {
    if (!name || !address) return 0;
    struct in_addr parsed;
    if (inet_pton(AF_INET, name, &parsed) != 1) return 0;
    if (parsed.s_addr == 0) return 0;
    *address = parsed.s_addr;
    return 1;
}
int HG_NetResolve(const char *name, uint32_t *address) {
    if (!name || !*name || !address) return -28;
    char target[256];
    if (HG_NetServiceHost(name,target,sizeof(target))<0) return -28;
    struct addrinfo hint = {0}, *found = NULL;
    hint.ai_family = AF_INET; hint.ai_socktype = SOCK_STREAM;
    int r = getaddrinfo(target, NULL, &hint, &found);
    if (r || !found) return -76;
    *address = ((struct sockaddr_in *)found->ai_addr)->sin_addr.s_addr;
    freeaddrinfo(found); return 0;
}
uint32_t HG_NetHostAddress(void) {
    /* A UDP connect asks the kernel for the selected route without sending a
     * datagram. This is an interface address, never proof of Internet login. */
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return 0;
    struct sockaddr_in a = {.sin_len = sizeof(a), .sin_family = AF_INET,
                            .sin_port = htons(9), .sin_addr.s_addr = htonl(HG_NetUseLocal() ? 0x7f000001 : 0xc0000201)};
    uint32_t result = 0; socklen_t size = sizeof(a);
    if (!connect(fd, (struct sockaddr *)&a, sizeof(a)) &&
        !getsockname(fd, (struct sockaddr *)&a, &size)) result = a.sin_addr.s_addr;
    close(fd); return result;
}
