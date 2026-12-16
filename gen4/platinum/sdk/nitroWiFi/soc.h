#pragma once
#include <nitro.h>
#include <nitrowifi/socl_internal.h>
typedef SocConfig SOCConfig;
typedef SocInAddr SOCInAddr;
typedef SocHostEnt SOCHostEnt;
typedef SocPollFd SOCPollFD;
typedef struct { u8 len, family; u16 port; SOCInAddr addr; } SOCSockAddrIn;
enum { SOC_PF_INET = 2, SOC_AF_INET = 2, SOC_SOCK_STREAM = 1, SOC_SOCK_DGRAM = 2,
       SOC_F_GETFL = 3, SOC_F_SETFL = 4, SOC_O_NONBLOCK = 4,
       SOC_EINPROGRESS = -26, SOC_EISCONN = -30, SOC_EWOULDBLOCK = -6,
       SOC_ENETRESET = -39, SOC_POLLRDNORM = 1, SOC_POLLNVAL = 128, SOC_MSG_PEEK = 2,
       SOC_INADDR_LOOPBACK = 0x7f000001, SOC_SHUT_RDWR = 2, SOC_INFTIM = -1 };
#define SOC_HtoNl(x) __builtin_bswap32(x)
#define SOC_HtoNs(x) __builtin_bswap16(x)
#define SOC_NtoHl SOC_HtoNl
#define SOC_NtoHs SOC_HtoNs
#define SOC_Bind(fd, addr) SOC_Bind(fd, (SocAddress *)(addr), sizeof(SocAddress))
#define SOC_Accept(fd, addr) SOC_Accept(fd, (SocAddress *)(addr), sizeof(SocAddress))
#define SOC_Connect(fd, addr) SOC_Connect(fd, (SocAddress *)(addr), sizeof(SocAddress))
#define SOC_GetSockName(fd, addr) SOC_GetSockName(fd, (SocAddress *)(addr), sizeof(SocAddress))
#define SOC_RecvFrom(fd, buf, len, flags, src) SOC_RecvFrom(fd, buf, len, flags, (SocAddress *)(src))
#define SOC_SendTo(fd, buf, len, flags, dest) SOC_SendTo(fd, buf, len, flags, (SocAddress *)(dest))
#define SOC_Write(fd, buf, len) SOC_Send(fd, buf, len, 0)
#define SOC_Read(fd, buf, len) SOC_Recv(fd, buf, len, 0)
#define SOC_InetAtoN(name, dest) SOC_InetAtoN(name, (u32 *)(dest))
static inline int SOC_InetPtoN(int family, const char *name, void *dest) {
    return family == SOC_AF_INET ? !SOC_InetAtoN(name, dest) : -1;
}
static inline u32 GSI_Nitro_inet_addr(const char *name) {
    u32 addr;
    return SOC_InetAtoN(name, &addr) ? addr : 0xffffffffU;
}
#define inet_addr GSI_Nitro_inet_addr
