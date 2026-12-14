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

int HG_NetStart(void);
void HG_NetStop(void);
int HG_NetIsStarted(void);
/* Query support for the DS beacon protocol before launching radio-only features. */
int HG_NativeWirelessCanScanDSBeacons(void);
int HG_NetSocket(int domain, int type, int protocol);
int HG_NetBind(int handle, const HG_NetAddress *address);
int HG_NetConnect(int handle, const HG_NetAddress *address);
int HG_NetListen(int handle, int backlog);
int HG_NetAccept(int handle, HG_NetAddress *address);
int HG_NetGetSockName(int handle, HG_NetAddress *address);
int HG_NetRecv(int handle, void *data, int size, int flags, HG_NetAddress *from);
int HG_NetSend(int handle, const void *data, int size, int flags, const HG_NetAddress *to);
int HG_NetShutdown(int handle, int how);
int HG_NetClose(int handle);
int HG_NetFcntl(int handle, int command, int flags);
int HG_NetPoll(HG_NetPollFd *fds, uint32_t count, int64_t timeoutTicks);
/* Parse numeric IPv4; DNS names fall through to SOC_GetHostByName. */
int HG_NetParseIPv4(const char *name, uint32_t *address);
int HG_NetResolve(const char *name, uint32_t *address);
uint32_t HG_NetHostAddress(void);
#ifdef __cplusplus
}
#endif
#endif
