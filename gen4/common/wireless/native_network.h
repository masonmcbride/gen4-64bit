#ifndef HG_NATIVE_NETWORK_H
#define HG_NATIVE_NETWORK_H
#include <stdint.h>
#ifndef HG_WFC_BACKEND_ENV
#define HG_WFC_BACKEND_ENV "HEARTGOLD_WFC_BACKEND"
#endif
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Explicit endpoint selection affects transport names only, never responses. */
int HG_NetUseWiimmfi(void);
int HG_NetUseLocal(void);
int HG_NetServiceHost(const char *name, char *output, size_t capacity);

/* SOC's IPv4 address and poll records contain no host pointers. Addresses and
 * ports remain in network byte order; socket values are owned integer handles. */
typedef struct HG_NetAddress {
    uint8_t length, family;
    uint16_t port;
    uint32_t ip;
} HG_NetAddress;
typedef struct HG_NetPollFd { int32_t fd; int16_t events, revents; } HG_NetPollFd;

/* The loader, access controller and socket library can start in any order.
 * Each holds one claim. Only the last release shuts down the transport. */
typedef enum { HG_NET_SOC = 1, HG_NET_AC = 2, HG_NET_WVR = 4 } HG_NetClient;
int HG_NetAcquire(HG_NetClient client); /* 0 acquired, 1 already held, negative error */
int HG_NetRelease(HG_NetClient client); /* 0 released, 1 already absent */
void HG_NativeWirelessInitialize(void);
int HG_NetStart(void);
void HG_NetStop(void);
int HG_NetIsStarted(void);
/* Query support for the DS beacon protocol before launching radio-only features. */
int HG_NativeWirelessCanScanDSBeacons(void);
int HG_NetSocket(int domain, int type, int protocol);
/* SOC passes two distinct SDK types with the same wire representation.
 * Copy their records at the transport boundary, including unaligned buffers. */
#define HG_CHECK_SOC_LAYOUT(Address, Length, Ip, Poll) \
    _Static_assert(sizeof(Address) == sizeof(HG_NetAddress) && \
                   offsetof(Address, Length) == offsetof(HG_NetAddress, length) && \
                   offsetof(Address, family) == offsetof(HG_NetAddress, family) && \
                   offsetof(Address, port) == offsetof(HG_NetAddress, port) && \
                   offsetof(Address, Ip) == offsetof(HG_NetAddress, ip), "SOC IPv4 layout"); \
    _Static_assert(sizeof(Poll) == sizeof(HG_NetPollFd) && \
                   offsetof(Poll, fd) == offsetof(HG_NetPollFd, fd) && \
                   offsetof(Poll, events) == offsetof(HG_NetPollFd, events) && \
                   offsetof(Poll, revents) == offsetof(HG_NetPollFd, revents), "SOC poll layout")

int HG_NetBind(int handle, const void *address);
int HG_NetConnect(int handle, const void *address);
int HG_NetListen(int handle, int backlog);
int HG_NetAccept(int handle, void *address);
int HG_NetGetSockName(int handle, void *address);
int HG_NetRecv(int handle, void *data, int size, int flags, void *from);
int HG_NetSend(int handle, const void *data, int size, int flags, const void *to);
int HG_NetShutdown(int handle, int how);
int HG_NetClose(int handle);
int HG_NetFcntl(int handle, int command, int flags);
int HG_NetPoll(void *fds, uint32_t count, int64_t timeoutTicks);
/* Parse numeric IPv4; DNS names fall through to SOC_GetHostByName. */
int HG_NetParseIPv4(const char *name, uint32_t *address);
int HG_NetResolve(const char *name, uint32_t *address);
uint32_t HG_NetHostAddress(void);
#ifdef __cplusplus
}
#endif
#endif
