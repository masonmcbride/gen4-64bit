/* Native IPv4 transport for the DS SOC integer-handle ABI. */
#include "native_network.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#define strcasecmp _stricmp
#define inet_pton InetPtonA
#define NET_ERROR(code) WSA##code
static SRWLOCK session_lock = SRWLOCK_INIT;
static void lock_session(void) { AcquireSRWLockExclusive(&session_lock); }
static void unlock_session(void) { ReleaseSRWLockExclusive(&session_lock); }
static int socket_error(void) { return WSAGetLastError(); }
static SOCKET open_socket(int type, int protocol)
{
    return WSASocketW(AF_INET, type, protocol, NULL, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
}

static SOCKET duplicate_socket(SOCKET fd)
{
    WSAPROTOCOL_INFOW protocol;
    if (WSADuplicateSocketW(fd, GetCurrentProcessId(), &protocol))
        return INVALID_SOCKET;
    return WSASocketW(FROM_PROTOCOL_INFO, FROM_PROTOCOL_INFO, FROM_PROTOCOL_INFO,
                      &protocol, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
}
#else
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <pthread.h>
#include <strings.h>
#include <unistd.h>
typedef int SOCKET;
#define INVALID_SOCKET (-1)
#define closesocket close
#define NET_ERROR(code) code
static pthread_mutex_t session_lock = PTHREAD_MUTEX_INITIALIZER;
static void lock_session(void) { pthread_mutex_lock(&session_lock); }
static void unlock_session(void) { pthread_mutex_unlock(&session_lock); }
static int socket_error(void) { return errno; }
static SOCKET duplicate_socket(SOCKET fd) { return fcntl(fd, F_DUPFD_CLOEXEC, 0); }
static SOCKET open_socket(int type, int protocol)
{
    int fd = socket(AF_INET, type, protocol);
    if (fd >= 0 && fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    return fd;
}
#endif

int HG_NetUseWiimmfi(void)
{
    const char *backend = getenv(HG_WFC_BACKEND_ENV);
    return backend && !strcmp(backend, "wiimmfi");
}

int HG_NetUseLocal(void)
{
    const char *backend = getenv(HG_WFC_BACKEND_ENV);
    return backend && !strcmp(backend, "local");
}

int HG_NetServiceHost(const char *name, char *output, size_t capacity)
{
    if (!name || !output || !capacity)
        return -28;
    const char suffix[] = ".nintendowifi.net";
    size_t length = strlen(name), suffix_length = sizeof(suffix) - 1;
    int service = length > suffix_length && !strcasecmp(name + length - suffix_length, suffix);
    if (HG_NetUseLocal()) {
        if (service || !strcasecmp(name, "sdkdev.gamespy.com") || !strcasecmp(name, "ishikawa.servebeer.com")) {
            if (capacity < sizeof("127.0.0.1"))
                return -28;
            memcpy(output, "127.0.0.1", sizeof("127.0.0.1"));
            return 1;
        }
        if (strcasecmp(name, "localhost") && strcmp(name, "127.0.0.1"))
            return -28;
    }
    if (service && HG_NetUseWiimmfi()) {
        if (length > INT_MAX)
            return -28;
        int result = snprintf(output, capacity, "%.*s.wiimmfi.de", (int)(length - suffix_length), name);
        return result < 0 || (size_t)result >= capacity ? -28 : 1;
    }
    if (length >= capacity)
        return -28;
    memcpy(output, name, length + 1);
    return 0;
}

int HG_NetParseIPv4(const char *name, uint32_t *address)
{
    if (!name || !address)
        return 0;
#ifdef HG_WFC_DECIMAL_IPV4
    /* Platinum's original CPS accepts leading zeros in decimal octets. */
    uint32_t result = 0;
    for (unsigned i = 0; i < 4; ++i) {
        const char *start = name;
        unsigned part = 0;
        while (*name >= '0' && *name <= '9') {
            part = part * 10 + (unsigned)(*name++ - '0');
            if (part > 255)
                return 0;
        }
        if (name == start || *name++ != (i == 3 ? '\0' : '.'))
            return 0;
        result = (result << 8) | part;
    }
    if (!result)
        return 0;
    *address = htonl(result);
#else
    struct in_addr parsed;
    if (inet_pton(AF_INET, name, &parsed) != 1 || !parsed.s_addr)
        return 0;
    *address = parsed.s_addr;
#endif
    return 1;
}

_Static_assert(sizeof(HG_NetAddress) == 8 && offsetof(HG_NetAddress, ip) == 4, "SOC address ABI");
_Static_assert(sizeof(HG_NetPollFd) == 8, "SOC poll ABI");

enum { HANDLE_COUNT = 128 };
static SOCKET control_socket = INVALID_SOCKET;
static unsigned clients;
static uint32_t serial;
static struct SocketEntry {
    SOCKET socket;
    int handle;
    int type;
    int nonblocking;
} sockets[HANDLE_COUNT];

static int map_error(int error)
{
    switch (error) {
    case NET_ERROR(EWOULDBLOCK): return -6;
    case NET_ERROR(EINPROGRESS): case NET_ERROR(EALREADY): return -26;
    case NET_ERROR(EINVAL): case NET_ERROR(EAFNOSUPPORT): case NET_ERROR(EPROTONOSUPPORT): return -28;
    case NET_ERROR(EBADF): case NET_ERROR(ENOTSOCK): return -39;
    case NET_ERROR(ENOTCONN): return -56;
    default: return -76;
    }
}

int HG_NetAcquire(HG_NetClient client)
{
    lock_session();
    int result = (clients & client) != 0;
    if (control_socket == INVALID_SOCKET) {
#ifdef _WIN32
        WSADATA data;
        if (WSAStartup(MAKEWORD(2, 2), &data) != 0) {
            unlock_session();
            return -76;
        }
#endif
        control_socket = open_socket(SOCK_DGRAM, IPPROTO_UDP);
        if (control_socket == INVALID_SOCKET) {
#ifdef _WIN32
            WSACleanup();
            result = -76;
#else
            result = map_error(errno);
#endif
        }
    }
    if (!result) clients |= client;
    unlock_session();
    return result;
}

int HG_NetRelease(HG_NetClient client)
{
    lock_session();
    int absent = (clients & client) == 0;
    clients &= ~client;
    if (!clients && control_socket != INVALID_SOCKET) {
        for (unsigned i = 0; i < HANDLE_COUNT; ++i) {
            if (!sockets[i].handle)
                continue;
            shutdown(sockets[i].socket, 2);
            closesocket(sockets[i].socket);
            sockets[i].handle = 0;
        }
        closesocket(control_socket);
        control_socket = INVALID_SOCKET;
#ifdef _WIN32
        WSACleanup();
#endif
    }
    unlock_session();
    return absent;
}

int HG_NetStart(void)
{
    int result = HG_NetAcquire(HG_NET_SOC);
    return result < 0 ? result : 0;
}

void HG_NetStop(void)
{
    HG_NetRelease(HG_NET_SOC);
}

int HG_NetIsStarted(void)
{
    lock_session();
    int started = control_socket != INVALID_SOCKET;
    unlock_session();
    return started;
}

int HG_NativeWirelessCanScanDSBeacons(void) { return 0; }

static struct SocketEntry *find_socket(int handle)
{
    for (unsigned i = 0; i < HANDLE_COUNT; ++i)
        if (handle > 0 && sockets[i].handle == handle)
            return &sockets[i];
    return NULL;
}

static int own_socket(SOCKET fd, int type, int nonblocking)
{
    if (fd == INVALID_SOCKET)
        return map_error(socket_error());
#ifndef _WIN32
    int enabled = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof(enabled)) < 0) {
        int error = errno;
        close(fd);
        return map_error(error);
    }
#endif
    int handle = -49;
    lock_session();
    if (control_socket != INVALID_SOCKET && serial < INT_MAX - 65536u) {
        for (unsigned i = 0; i < HANDLE_COUNT; ++i) {
            if (!sockets[i].handle) {
                handle = (int)(65536u + ++serial);
                sockets[i] = (struct SocketEntry){fd, handle, type, nonblocking};
                break;
            }
        }
    }
    unlock_session();
    if (handle < 0)
        closesocket(fd);
    return handle;
}

/* Duplicate under the lock. Closing a DS handle must never redirect an
 * in-flight operation to a different connection which reused the descriptor. */
static struct SocketEntry borrow_socket(int handle)
{
    struct SocketEntry copy = {INVALID_SOCKET, 0, 0, 0};
    lock_session();
    struct SocketEntry *entry = find_socket(handle);
    if (entry) {
        copy = *entry;
        copy.socket = duplicate_socket(entry->socket);
    }
    unlock_session();
    return copy;
}

static int finish(SOCKET socket, int result)
{
    int error = result < 0 ? socket_error() : 0;
    closesocket(socket);
    return result < 0 ? map_error(error) : result;
}

static int address_in(const void *record, struct sockaddr_in *out)
{
    HG_NetAddress in;
    if (!record) return 0;
    memcpy(&in, record, sizeof(in));
    if (in.family != 2 || in.length != sizeof(in))
        return 0;
    *out = (struct sockaddr_in){0};
#ifndef _WIN32
    out->sin_len = sizeof(*out);
#endif
    out->sin_family = AF_INET;
    out->sin_port = in.port;
    out->sin_addr.s_addr = in.ip;
    return 1;
}

static void address_out(const struct sockaddr_in *in, void *out)
{
    HG_NetAddress address = {8, 2, in->sin_port, in->sin_addr.s_addr};
    if (out) memcpy(out, &address, sizeof(address));
}

int HG_NetSocket(int domain, int type, int protocol)
{
    if (!HG_NetIsStarted())
        return -39;
    if (domain != 2 || (type != 1 && type != 2) ||
        (protocol && protocol != (type == 1 ? IPPROTO_TCP : IPPROTO_UDP)))
        return -28;
    int kind = type == 1 ? SOCK_STREAM : SOCK_DGRAM;
    return own_socket(open_socket(kind, protocol), kind, 0);
}

int HG_NetBind(int handle, const void *address)
{
    struct sockaddr_in native;
    if (!address_in(address, &native))
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    return socket == INVALID_SOCKET ? -39 : finish(socket, bind(socket, (struct sockaddr *)&native, sizeof(native)));
}

int HG_NetConnect(int handle, const void *address)
{
    struct sockaddr_in native;
    if (!address_in(address, &native))
        return -28;
    if (HG_NetUseLocal()) {
        if ((ntohl(native.sin_addr.s_addr) & 0xff000000u) != 0x7f000000u)
            return -28;
        if (native.sin_port == htons(80))
            native.sin_port = htons(9000);
    }
    SOCKET socket = borrow_socket(handle).socket;
    return socket == INVALID_SOCKET ? -39 : finish(socket, connect(socket, (struct sockaddr *)&native, sizeof(native)));
}

int HG_NetListen(int handle, int backlog)
{
    SOCKET socket = borrow_socket(handle).socket;
    return socket == INVALID_SOCKET ? -39 : finish(socket, listen(socket, backlog));
}

int HG_NetAccept(int handle, void *address)
{
    struct SocketEntry listener = borrow_socket(handle);
    if (listener.socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in peer;
    socklen_t size = sizeof(peer);
    SOCKET socket = accept(listener.socket, (struct sockaddr *)&peer, &size);
    int error = socket == INVALID_SOCKET ? socket_error() : 0;
    closesocket(listener.socket);
    if (error)
        return map_error(error);
#ifdef _WIN32
    int private_fd = SetHandleInformation((HANDLE)socket, HANDLE_FLAG_INHERIT, 0);
#else
    int private_fd = fcntl(socket, F_SETFD, FD_CLOEXEC) >= 0;
#endif
    if (size != sizeof(peer) || peer.sin_family != AF_INET || !private_fd) {
        closesocket(socket);
        return -28;
    }
    int accepted = own_socket(socket, SOCK_STREAM, listener.nonblocking);
    if (accepted >= 0)
        address_out(&peer, address);
    return accepted;
}

int HG_NetGetSockName(int handle, void *address)
{
    if (!address)
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    if (socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in native;
    socklen_t size = sizeof(native);
    int result = getsockname(socket, (struct sockaddr *)&native, &size);
    if (!result)
        address_out(&native, address);
    return finish(socket, result);
}

/* The DS nonblocking flag applies to one operation. On Winsock, wait for
 * cancellation before the caller regains ownership of its buffers. */
static int transfer(struct SocketEntry entry, void *data, int size, int flags,
                    int receive, struct sockaddr_in *address)
{
    SOCKET fd = entry.socket;
    socklen_t length = sizeof(*address);
#ifdef _WIN32
    WSABUF buffer = {(ULONG)size, data};
    DWORD bytes = 0, options = flags & 2 ? MSG_PEEK : 0;
    WSAOVERLAPPED storage = {0}, *operation = NULL;
    if (flags & 4) {
        storage.hEvent = WSACreateEvent();
        if (storage.hEvent == WSA_INVALID_EVENT)
            return map_error(WSAGetLastError());
        operation = &storage;
    }
    int result;
    if (receive) {
        result = entry.type == SOCK_STREAM
            ? WSARecv(fd, &buffer, 1, &bytes, &options, operation, NULL)
            : WSARecvFrom(fd, &buffer, 1, &bytes, &options, (struct sockaddr *)address, &length, operation, NULL);
    } else {
        result = address
            ? WSASendTo(fd, &buffer, 1, &bytes, 0, (struct sockaddr *)address, length, operation, NULL)
            : WSASend(fd, &buffer, 1, &bytes, 0, operation, NULL);
    }
    int error = result < 0 ? WSAGetLastError() : 0;
    if (operation) {
        if (error == WSA_IO_PENDING) {
            CancelIoEx((HANDLE)fd, operation);
            error = WSAGetOverlappedResult(fd, operation, &bytes, TRUE, &options) ? 0 : WSAGetLastError();
            if (error == WSA_OPERATION_ABORTED)
                error = WSAEWOULDBLOCK;
        }
        WSACloseEvent(operation->hEvent);
    }
    if (error)
        return map_error(error);
#else
    int options = (flags & 4) ? MSG_DONTWAIT : 0;
    ssize_t bytes = receive
        ? recvfrom(fd, data, size, options | ((flags & 2) ? MSG_PEEK : 0), (struct sockaddr *)address, &length)
        : sendto(fd, data, size, options, (struct sockaddr *)address, address ? length : 0);
    if (bytes < 0)
        return map_error(errno);
#endif
    if (receive && length != sizeof(*address))
        address->sin_family = 0;
    return (int)bytes;
}

int HG_NetRecv(int handle, void *data, int size, int flags, void *from)
{
    if (size < 0 || (!data && size) || (flags & ~6))
        return -28;
    struct SocketEntry entry = borrow_socket(handle);
    if (entry.socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in source = {0};
    int result = transfer(entry, data, size, flags, 1, &source);
    if (result >= 0 && from) {
        socklen_t length = sizeof(source);
        if (source.sin_family != AF_INET && entry.type == SOCK_STREAM)
            getpeername(entry.socket, (struct sockaddr *)&source, &length);
        if (length == sizeof(source) && source.sin_family == AF_INET)
            address_out(&source, from);
        else
            memset(from, 0, sizeof(HG_NetAddress));
    }
    closesocket(entry.socket);
    return result;
}

int HG_NetSend(int handle, const void *data, int size, int flags, const void *to)
{
    if (size < 0 || (!data && size) || (flags & ~4))
        return -28;
    struct sockaddr_in destination;
    if (to && (!address_in(to, &destination) ||
               (HG_NetUseLocal() && (ntohl(destination.sin_addr.s_addr) & 0xff000000u) != 0x7f000000u)))
        return -28;
    struct SocketEntry entry = borrow_socket(handle);
    if (entry.socket == INVALID_SOCKET)
        return -39;
    int result = transfer(entry, (void *)data, size, flags, 0, to ? &destination : NULL);
    closesocket(entry.socket);
    return result;
}

int HG_NetShutdown(int handle, int how)
{
    if (how < 0 || how > 2)
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    return socket == INVALID_SOCKET ? -39 : finish(socket, shutdown(socket, how));
}

int HG_NetClose(int handle)
{
    lock_session();
    struct SocketEntry *entry = find_socket(handle);
    int result = -39;
    if (entry) {
        result = closesocket(entry->socket);
        if (result < 0)
            result = map_error(socket_error());
        else
            entry->handle = 0;
    }
    unlock_session();
    return result;
}

int HG_NetFcntl(int handle, int command, int flags)
{
    lock_session();
    struct SocketEntry *entry = find_socket(handle);
    int result = -39;
    if (entry) {
        result = -28;
        if (command == 3)
            result = entry->nonblocking ? 4 : 0;
        else if (command == 4 && !(flags & ~4)) {
            int mode = flags != 0;
#ifdef _WIN32
            u_long enabled = mode;
            result = ioctlsocket(entry->socket, FIONBIO, &enabled);
#else
            int saved = fcntl(entry->socket, F_GETFL);
            result = saved < 0 ? -1 : fcntl(entry->socket, F_SETFL, (saved & ~O_NONBLOCK) | (mode ? O_NONBLOCK : 0));
#endif
            if (result == 0)
                entry->nonblocking = mode;
            else
                result = map_error(socket_error());
        }
    }
    unlock_session();
    return result;
}

int HG_NetPoll(void *records, uint32_t count, int64_t ticks)
{
    if (count > HANDLE_COUNT || (count && !records) || ticks < -1)
        return -28;
    HG_NetPollFd fds[HANDLE_COUNT];
    if (count) memcpy(fds, records, count * sizeof(*fds));
#ifdef _WIN32
    typedef WSAPOLLFD PollEntry;
    const short readable = POLLRDNORM, writable = POLLWRNORM;
#else
    typedef struct pollfd PollEntry;
    const short readable = POLLIN, writable = POLLOUT;
#endif
    PollEntry native[HANDLE_COUNT];
    unsigned positions[HANDLE_COUNT];
    unsigned valid = 0;
    int hits = 0;
    for (unsigned i = 0; i < count; ++i) {
        SOCKET socket = borrow_socket(fds[i].fd).socket;
        fds[i].revents = 0;
        if (socket == INVALID_SOCKET) {
            fds[i].revents = 0x80;
            ++hits;
            continue;
        }
        positions[valid] = i;
        short events = ((fds[i].events & 1) ? readable : 0) | ((fds[i].events & 8) ? writable : 0);
        native[valid++] = (PollEntry){socket, events, 0};
    }
    int ms = ticks < 0 ? -1 : ticks > (INT_MAX * INT64_C(33513982)) / 64000 ? INT_MAX :
             (int)((ticks * 64000 + 33513981) / 33513982);
#ifdef _WIN32
    if (!count)
        Sleep(ms < 0 ? INFINITE : (DWORD)ms);
    int result = valid ? WSAPoll(native, valid, hits ? 0 : ms) : 0;
#else
    int result = poll(native, valid, hits ? 0 : ms);
#endif
    int error = result < 0 ? socket_error() : 0;
    for (unsigned i = 0; i < valid; ++i) {
        short ready = native[i].revents;
        fds[positions[i]].revents = ((ready & readable) ? 1 : 0) | ((ready & writable) ? 8 : 0) |
                                   ((ready & POLLERR) ? 0x20 : 0) | ((ready & POLLHUP) ? 0x40 : 0) |
                                   ((ready & POLLNVAL) ? 0x80 : 0);
        hits += fds[positions[i]].revents != 0;
        closesocket(native[i].fd);
    }
    if (!error && count) memcpy(records, fds, count * sizeof(*fds));
    return error ? map_error(error) : hits;
}

int HG_NetResolve(const char *name, uint32_t *address)
{
    char target[256];
    if (!name || !*name || !address || HG_NetServiceHost(name, target, sizeof(target)) < 0)
        return -28;
#if defined(_WIN32) || defined(HG_WFC_DECIMAL_IPV4)
    if (HG_NetParseIPv4(target, address))
        return 0;
#endif
    struct addrinfo hints = {0}, *found = NULL;
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(target, NULL, &hints, &found) || !found)
        return -76;
    *address = ((struct sockaddr_in *)found->ai_addr)->sin_addr.s_addr;
    freeaddrinfo(found);
    return 0;
}

uint32_t HG_NetHostAddress(void)
{
    SOCKET socket = open_socket(SOCK_DGRAM, IPPROTO_UDP);
    if (socket == INVALID_SOCKET)
        return 0;
    struct sockaddr_in address = {0};
#ifndef _WIN32
    address.sin_len = sizeof(address);
#endif
    address.sin_family = AF_INET;
    address.sin_port = htons(9);
    address.sin_addr.s_addr = htonl(HG_NetUseLocal() ? 0x7f000001u : 0xc0000201u);
    uint32_t result = 0;
    socklen_t size = sizeof(address);
    if (!connect(socket, (struct sockaddr *)&address, size) &&
        !getsockname(socket, (struct sockaddr *)&address, &size))
        result = address.sin_addr.s_addr;
    closesocket(socket);
    return result;
}
