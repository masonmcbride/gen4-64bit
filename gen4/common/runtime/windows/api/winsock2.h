/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>

typedef uintptr_t SOCKET;
typedef unsigned long u_long;
typedef struct { uint64_t data[51]; } WSADATA;
typedef struct { DWORD data[157]; } WSAPROTOCOL_INFOW;
typedef struct { ULONG len; char *buf; } WSABUF;
typedef struct { SOCKET fd; short events, revents; } WSAPOLLFD;
typedef OVERLAPPED WSAOVERLAPPED;
typedef void (WINAPI *WSACompletion)(DWORD, DWORD, WSAOVERLAPPED *, DWORD);
struct in_addr { ULONG s_addr; };
struct sockaddr { WORD sa_family; char data[14]; };
struct sockaddr_in { short sin_family; WORD sin_port; struct in_addr sin_addr; BYTE padding[8]; };
#define MAKEWORD(lo,hi) ((WORD)((BYTE)(lo) | ((BYTE)(hi) << 8)))
#define INVALID_SOCKET ((SOCKET)-1)
#define INADDR_LOOPBACK 0x7f000001UL
#define WSA_INVALID_EVENT NULL
#define FIONBIO ((LONG)0x8004667e)
enum {
    AF_INET = 2, SOCK_STREAM = 1, SOCK_DGRAM = 2, IPPROTO_TCP = 6, IPPROTO_UDP = 17,
    WSA_FLAG_OVERLAPPED = 1, WSA_FLAG_NO_HANDLE_INHERIT = 128, FROM_PROTOCOL_INFO = -1,
    MSG_PEEK = 2, WSA_IO_PENDING = 997, WSA_OPERATION_ABORTED = 995,
    WSAEBADF = 10009, WSAEINVAL = 10022, WSAEWOULDBLOCK = 10035, WSAEINPROGRESS = 10036,
    WSAEALREADY = 10037, WSAENOTSOCK = 10038, WSAEPROTONOSUPPORT = 10043,
    WSAEAFNOSUPPORT = 10047, WSAENOTCONN = 10057, POLLRDNORM = 0x100, POLLWRNORM = 0x10,
    POLLERR = 1, POLLHUP = 2, POLLNVAL = 4
};
GEN4_IMPORT(ws2_32, int, WSAStartup, WORD, WSADATA *);
GEN4_IMPORT(ws2_32, int, WSACleanup, void);
GEN4_IMPORT(ws2_32, int, WSAGetLastError, void);
GEN4_IMPORT(ws2_32, SOCKET, WSASocketW, int, int, int, WSAPROTOCOL_INFOW *, UINT, DWORD);
GEN4_IMPORT(ws2_32, int, WSADuplicateSocketW, SOCKET, DWORD, WSAPROTOCOL_INFOW *);
GEN4_IMPORT(ws2_32, int, closesocket, SOCKET);
GEN4_IMPORT(ws2_32, int, shutdown, SOCKET, int);
GEN4_IMPORT(ws2_32, int, bind, SOCKET, const struct sockaddr *, int);
GEN4_IMPORT(ws2_32, int, connect, SOCKET, const struct sockaddr *, int);
GEN4_IMPORT(ws2_32, int, listen, SOCKET, int);
GEN4_IMPORT(ws2_32, SOCKET, accept, SOCKET, struct sockaddr *, int *);
GEN4_IMPORT(ws2_32, int, getsockname, SOCKET, struct sockaddr *, int *);
GEN4_IMPORT(ws2_32, int, getpeername, SOCKET, struct sockaddr *, int *);
GEN4_IMPORT(ws2_32, int, ioctlsocket, SOCKET, LONG, ULONG *);
GEN4_IMPORT(ws2_32, ULONG, htonl, ULONG);
GEN4_IMPORT(ws2_32, ULONG, ntohl, ULONG);
GEN4_IMPORT(ws2_32, WORD, htons, WORD);
GEN4_IMPORT(ws2_32, HANDLE, WSACreateEvent, void);
GEN4_IMPORT(ws2_32, BOOL, WSACloseEvent, HANDLE);
GEN4_IMPORT(ws2_32, int, WSARecv, SOCKET, WSABUF *, DWORD, DWORD *, DWORD *, WSAOVERLAPPED *, WSACompletion);
GEN4_IMPORT(ws2_32, int, WSARecvFrom, SOCKET, WSABUF *, DWORD, DWORD *, DWORD *, struct sockaddr *, int *, WSAOVERLAPPED *, WSACompletion);
GEN4_IMPORT(ws2_32, int, WSASend, SOCKET, WSABUF *, DWORD, DWORD *, DWORD, WSAOVERLAPPED *, WSACompletion);
GEN4_IMPORT(ws2_32, int, WSASendTo, SOCKET, WSABUF *, DWORD, DWORD *, DWORD, const struct sockaddr *, int, WSAOVERLAPPED *, WSACompletion);
GEN4_IMPORT(ws2_32, BOOL, WSAGetOverlappedResult, SOCKET, WSAOVERLAPPED *, DWORD *, BOOL, DWORD *);
GEN4_IMPORT(ws2_32, int, WSAPoll, WSAPOLLFD *, ULONG, int);
