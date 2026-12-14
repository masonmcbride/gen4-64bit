/* WinSock transport for the original SOC IPv4 and integer-handle ABI. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include "native_network.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(HG_NetAddress) == 8 && offsetof(HG_NetAddress, ip) == 4, "SOC address ABI");
_Static_assert(sizeof(HG_NetPollFd) == 8, "SOC poll ABI");

enum { HANDLE_COUNT = 128 };
static SRWLOCK session_lock = SRWLOCK_INIT;
static SOCKET control_socket = INVALID_SOCKET;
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
    case WSAEWOULDBLOCK: return -6;
    case WSAEINPROGRESS: case WSAEALREADY: return -26;
    case WSAEINVAL: case WSAEAFNOSUPPORT: case WSAEPROTONOSUPPORT: return -28;
    case WSAEBADF: case WSAENOTSOCK: return -39;
    case WSAENOTCONN: return -56;
    default: return -76;
    }
}

static SOCKET open_socket(int type, int protocol)
{
    return WSASocketW(AF_INET, type, protocol, NULL, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
}

int HG_NetStart(void)
{
    AcquireSRWLockExclusive(&session_lock);
    if (control_socket == INVALID_SOCKET) {
        WSADATA data;
        if (WSAStartup(MAKEWORD(2, 2), &data) == 0) {
            control_socket = open_socket(SOCK_DGRAM, IPPROTO_UDP);
            if (control_socket == INVALID_SOCKET)
                WSACleanup();
        }
    }
    int result = control_socket == INVALID_SOCKET ? -76 : 0;
    ReleaseSRWLockExclusive(&session_lock);
    return result;
}

void HG_NetStop(void)
{
    AcquireSRWLockExclusive(&session_lock);
    if (control_socket != INVALID_SOCKET) {
        for (unsigned i = 0; i < HANDLE_COUNT; ++i) {
            if (sockets[i].handle) {
                shutdown(sockets[i].socket, SD_BOTH);
                closesocket(sockets[i].socket);
                sockets[i].handle = 0;
            }
        }
        closesocket(control_socket);
        control_socket = INVALID_SOCKET;
        WSACleanup();
    }
    ReleaseSRWLockExclusive(&session_lock);
}

int HG_NetIsStarted(void)
{
    AcquireSRWLockShared(&session_lock);
    int started = control_socket != INVALID_SOCKET;
    ReleaseSRWLockShared(&session_lock);
    return started;
}

int HG_NativeWirelessCanScanDSBeacons(void)
{
    return 0;
}

static struct SocketEntry *find_socket(int handle)
{
    for (unsigned i = 0; i < HANDLE_COUNT; ++i)
        if (handle > 0 && sockets[i].handle == handle)
            return &sockets[i];
    return NULL;
}

static int own_socket(SOCKET socket, int type, int nonblocking)
{
    if (socket == INVALID_SOCKET)
        return map_error(WSAGetLastError());
    int handle = -49;
    AcquireSRWLockExclusive(&session_lock);
    if (control_socket != INVALID_SOCKET && serial < INT_MAX - 65536u) {
        for (unsigned i = 0; i < HANDLE_COUNT; ++i) {
            if (!sockets[i].handle) {
                handle = (int)(65536u + ++serial);
                sockets[i] = (struct SocketEntry){socket, handle, type, nonblocking};
                break;
            }
        }
    }
    ReleaseSRWLockExclusive(&session_lock);
    if (handle < 0)
        closesocket(socket);
    return handle;
}

/* An operation holds its own Winsock descriptor so closing a DS handle
 * cannot redirect it to another socket. Protocol state remains shared. */
static struct SocketEntry borrow_socket(int handle)
{
    struct SocketEntry copy = {INVALID_SOCKET, 0, 0, 0};
    AcquireSRWLockShared(&session_lock);
    struct SocketEntry *entry = find_socket(handle);
    WSAPROTOCOL_INFOW protocol;
    if (entry && WSADuplicateSocketW(entry->socket, GetCurrentProcessId(), &protocol) == 0) {
        copy = *entry;
        copy.socket = WSASocketW(FROM_PROTOCOL_INFO, FROM_PROTOCOL_INFO, FROM_PROTOCOL_INFO,
                                 &protocol, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
    }
    ReleaseSRWLockShared(&session_lock);
    return copy;
}

static int finish(SOCKET socket, int result)
{
    int error = result < 0 ? WSAGetLastError() : 0;
    closesocket(socket);
    return result < 0 ? map_error(error) : result;
}

static int address_in(const HG_NetAddress *in, struct sockaddr_in *out)
{
    if (!in || in->family != 2 || in->length != sizeof(*in))
        return 0;
    *out = (struct sockaddr_in){0};
    out->sin_family = AF_INET;
    out->sin_port = in->port;
    out->sin_addr.s_addr = in->ip;
    return 1;
}

static void address_out(const struct sockaddr_in *in, HG_NetAddress *out)
{
    if (out)
        *out = (HG_NetAddress){8, 2, in->sin_port, in->sin_addr.s_addr};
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

int HG_NetBind(int handle, const HG_NetAddress *address)
{
    struct sockaddr_in native;
    if (!address_in(address, &native))
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    return socket == INVALID_SOCKET ? -39 : finish(socket, bind(socket, (struct sockaddr *)&native, sizeof(native)));
}

int HG_NetConnect(int handle, const HG_NetAddress *address)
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

int HG_NetAccept(int handle, HG_NetAddress *address)
{
    struct SocketEntry listener = borrow_socket(handle);
    if (listener.socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in peer;
    int size = sizeof(peer);
    SOCKET socket = accept(listener.socket, (struct sockaddr *)&peer, &size);
    int error = socket == INVALID_SOCKET ? WSAGetLastError() : 0;
    closesocket(listener.socket);
    if (error)
        return map_error(error);
    if (size != sizeof(peer) || peer.sin_family != AF_INET ||
        !SetHandleInformation((HANDLE)socket, HANDLE_FLAG_INHERIT, 0)) {
        closesocket(socket);
        return -28;
    }
    int accepted = own_socket(socket, SOCK_STREAM, listener.nonblocking);
    if (accepted >= 0)
        address_out(&peer, address);
    return accepted;
}

int HG_NetGetSockName(int handle, HG_NetAddress *address)
{
    if (!address)
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    if (socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in native;
    int size = sizeof(native);
    int result = getsockname(socket, (struct sockaddr *)&native, &size);
    if (!result)
        address_out(&native, address);
    return finish(socket, result);
}

/* Winsock provides no MSG_DONTWAIT. Submit overlapped I/O and cancel a request
 * that would otherwise wait. Wait for cancellation before releasing buffers. */
static int finish_transfer(SOCKET socket, int result, DWORD transferred, WSAOVERLAPPED *operation)
{
    int error = result < 0 ? WSAGetLastError() : 0;
    if (operation) {
        if (error == WSA_IO_PENDING) {
            CancelIoEx((HANDLE)socket, operation);
            DWORD flags;
            if (WSAGetOverlappedResult(socket, operation, &transferred, TRUE, &flags))
                error = 0;
            else {
                error = WSAGetLastError();
                if (error == WSA_OPERATION_ABORTED)
                    error = WSAEWOULDBLOCK;
            }
        }
        WSACloseEvent(operation->hEvent);
    }
    return error ? map_error(error) : (int)transferred;
}

int HG_NetRecv(int handle, void *data, int size, int flags, HG_NetAddress *from)
{
    if (size < 0 || (!data && size) || (flags & ~6))
        return -28;
    struct SocketEntry entry = borrow_socket(handle);
    if (entry.socket == INVALID_SOCKET)
        return -39;
    struct sockaddr_in source = {0};
    int source_size = sizeof(source);
    DWORD received = 0, native_flags = flags & 2 ? MSG_PEEK : 0;
    WSABUF buffer = {(ULONG)size, data};
    WSAOVERLAPPED storage = {0}, *operation = NULL;
    if (flags & 4) {
        storage.hEvent = WSACreateEvent();
        if (storage.hEvent == WSA_INVALID_EVENT)
            return finish(entry.socket, -1);
        operation = &storage;
    }
    int result = entry.type == SOCK_STREAM
        ? WSARecv(entry.socket, &buffer, 1, &received, &native_flags, operation, NULL)
        : WSARecvFrom(entry.socket, &buffer, 1, &received, &native_flags,
                      (struct sockaddr *)&source, &source_size, operation, NULL);
    result = finish_transfer(entry.socket, result, received, operation);
    if (result >= 0 && from) {
        if (entry.type == SOCK_STREAM)
            getpeername(entry.socket, (struct sockaddr *)&source, &source_size);
        *from = (HG_NetAddress){0};
        if (source_size == sizeof(source) && source.sin_family == AF_INET)
            address_out(&source, from);
    }
    closesocket(entry.socket);
    return result;
}

int HG_NetSend(int handle, const void *data, int size, int flags, const HG_NetAddress *to)
{
    if (size < 0 || (!data && size) || (flags & ~4))
        return -28;
    struct sockaddr_in destination;
    if (to && (!address_in(to, &destination) ||
               (HG_NetUseLocal() && (ntohl(destination.sin_addr.s_addr) & 0xff000000u) != 0x7f000000u)))
        return -28;
    SOCKET socket = borrow_socket(handle).socket;
    if (socket == INVALID_SOCKET)
        return -39;
    DWORD sent = 0;
    WSABUF buffer = {(ULONG)size, (char *)data};
    WSAOVERLAPPED storage = {0}, *operation = NULL;
    if (flags & 4) {
        storage.hEvent = WSACreateEvent();
        if (storage.hEvent == WSA_INVALID_EVENT)
            return finish(socket, -1);
        operation = &storage;
    }
    int result = to ? WSASendTo(socket, &buffer, 1, &sent, 0, (struct sockaddr *)&destination,
                               sizeof(destination), operation, NULL)
                    : WSASend(socket, &buffer, 1, &sent, 0, operation, NULL);
    result = finish_transfer(socket, result, sent, operation);
    closesocket(socket);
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
    AcquireSRWLockExclusive(&session_lock);
    struct SocketEntry *entry = find_socket(handle);
    int result = -39;
    if (entry) {
        result = closesocket(entry->socket);
        if (result < 0)
            result = map_error(WSAGetLastError());
        else
            entry->handle = 0;
    }
    ReleaseSRWLockExclusive(&session_lock);
    return result;
}

int HG_NetFcntl(int handle, int command, int flags)
{
    AcquireSRWLockExclusive(&session_lock);
    struct SocketEntry *entry = find_socket(handle);
    int result = -39;
    if (entry) {
        result = -28;
        if (command == 3)
            result = entry->nonblocking ? 4 : 0;
        else if (command == 4 && !(flags & ~4)) {
            u_long mode = flags != 0;
            result = ioctlsocket(entry->socket, FIONBIO, &mode);
            if (result == 0)
                entry->nonblocking = mode;
            else
                result = map_error(WSAGetLastError());
        }
    }
    ReleaseSRWLockExclusive(&session_lock);
    return result;
}

int HG_NetPoll(HG_NetPollFd *fds, uint32_t count, int64_t ticks)
{
    if (count > HANDLE_COUNT || (count && !fds) || ticks < -1)
        return -28;
    WSAPOLLFD native[HANDLE_COUNT];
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
        native[valid++] = (WSAPOLLFD){socket, ((fds[i].events & 1) ? POLLRDNORM : 0) |
                                            ((fds[i].events & 8) ? POLLWRNORM : 0), 0};
    }
    int ms = ticks < 0 ? -1 : ticks > (INT_MAX * INT64_C(33513982)) / 64000 ? INT_MAX :
             (int)((ticks * 64000 + 33513981) / 33513982);
    if (!count)
        Sleep(ms < 0 ? INFINITE : (DWORD)ms);
    int result = valid ? WSAPoll(native, valid, hits ? 0 : ms) : 0;
    int error = result < 0 ? WSAGetLastError() : 0;
    for (unsigned i = 0; i < valid; ++i) {
        short ready = native[i].revents;
        fds[positions[i]].revents = ((ready & POLLRDNORM) ? 1 : 0) | ((ready & POLLWRNORM) ? 8 : 0) |
                                   ((ready & POLLERR) ? 0x20 : 0) | ((ready & POLLHUP) ? 0x40 : 0) |
                                   ((ready & POLLNVAL) ? 0x80 : 0);
        hits += fds[positions[i]].revents != 0;
        closesocket(native[i].fd);
    }
    return error ? map_error(error) : hits;
}

int HG_NetResolve(const char *name, uint32_t *address)
{
    char target[256];
    if (!name || !*name || !address || HG_NetServiceHost(name, target, sizeof(target)) < 0)
        return -28;
    if (HG_NetParseIPv4(target, address))
        return 0;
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
    address.sin_family = AF_INET;
    address.sin_port = htons(9);
    address.sin_addr.s_addr = htonl(HG_NetUseLocal() ? 0x7f000001u : 0xc0000201u);
    uint32_t result = 0;
    int size = sizeof(address);
    if (!connect(socket, (struct sockaddr *)&address, size) &&
        !getsockname(socket, (struct sockaddr *)&address, &size))
        result = address.sin_addr.s_addr;
    closesocket(socket);
    return result;
}
