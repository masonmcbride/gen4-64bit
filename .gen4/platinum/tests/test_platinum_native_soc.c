#include <nitroWiFi/soc.h>

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <ntr_process.h>
#define setenv HG_SetEnv
#endif

static SOCSockAddrIn loopback(void)
{
    return (SOCSockAddrIn) {sizeof(SOCSockAddrIn), SOC_AF_INET, 0, {SOC_HtoNl(SOC_INADDR_LOOPBACK)}};
}

static void check_tcp(void)
{
    SOCSockAddrIn address = loopback();
    int listener = SOC_Socket(SOC_PF_INET, SOC_SOCK_STREAM, 0);
    assert(listener > 0 && SOC_Bind(listener, &address) == 0);
    assert(SOC_GetSockName(listener, &address) == 0 && address.port);
    assert(SOC_Listen(listener, 1) == 0);

    int client = SOC_Socket(SOC_PF_INET, SOC_SOCK_STREAM, 0);
    assert(client > 0 && SOC_Connect(client, &address) == 0);
    SOCSockAddrIn peer = loopback();
    int accepted = SOC_Accept(listener, &peer);
    assert(accepted > 0 && peer.port && peer.addr.addr == address.addr.addr);

    char byte = 'P', received = 0;
    assert(SOC_Write(client, &byte, 1) == 1);
    SOCPollFD ready = {accepted, SOC_POLLRDNORM, 0};
    assert(SOC_Poll(&ready, 1, OS_MilliSecondsToTicks(1000)) == 1);
    assert(ready.revents & SOC_POLLRDNORM);
    SOCSockAddrIn source = {0};
    assert(SOC_RecvFrom(accepted, &received, 1, SOC_MSG_PEEK, &source) == 1 && received == byte);
    assert(source.port == peer.port && source.addr.addr == peer.addr.addr);
    assert(SOC_Read(accepted, &received, 1) == 1 && received == byte);
    assert(SOC_Fcntl(accepted, SOC_F_SETFL, SOC_O_NONBLOCK) == 0);
    assert(SOC_Fcntl(accepted, SOC_F_GETFL, 0) == SOC_O_NONBLOCK);
    assert(SOC_Recv(accepted, &received, 1, 0) == SOC_EWOULDBLOCK);
    assert(SOC_Shutdown(client, SOC_SHUT_RDWR) == 0);
    assert(SOC_Close(accepted) == 0 && SOC_Close(client) == 0 && SOC_Close(listener) == 0);
}

static void check_udp_and_stale_handles(void)
{
    SOCSockAddrIn address = loopback();
    int receiver = SOC_Socket(SOC_PF_INET, SOC_SOCK_DGRAM, 0);
    int sender = SOC_Socket(SOC_PF_INET, SOC_SOCK_DGRAM, 0);
    assert(receiver > 0 && sender > 0 && SOC_Bind(receiver, &address) == 0);
    assert(SOC_GetSockName(receiver, &address) == 0);

    char byte = 'U', received = 0;
    assert(SOC_SendTo(sender, &byte, 1, 0, &address) == 1);
    SOCSockAddrIn peer = loopback();
    assert(SOC_RecvFrom(receiver, &received, 1, 0, &peer) == 1 && received == byte);
    assert(peer.port && peer.addr.addr == address.addr.addr);

    int stale = sender;
    assert(SOC_Close(sender) == 0);
    sender = SOC_Socket(SOC_PF_INET, SOC_SOCK_DGRAM, 0);
    assert(sender > 0 && sender != stale);
    assert(SOC_SendTo(stale, &byte, 1, 0, &address) == SOC_ENETRESET);
    SOCPollFD event = {stale, SOC_POLLRDNORM, 0};
    assert(SOC_Poll(&event, 1, (OSTick)SOC_INFTIM) == 1 && event.revents == SOC_POLLNVAL);
    assert(SOC_Close(receiver) == 0);
    assert(SOC_Cleanup() == 0 && SOC_Close(sender) == SOC_ENETRESET);
}

int main(void)
{
    assert(setenv("PLATINUM_WFC_BACKEND", "local", 1) == 0);
    assert(SOC_Socket(SOC_PF_INET, SOC_SOCK_STREAM, 0) == SOC_ENETRESET);
    assert(SOCL_GetHostID() == 0);
    SOCConfig config = {0};
    assert(SOC_Startup(&config) == 0);

    SOCInAddr expected = loopback().addr;
    SOCInAddr parsed = {0};
    assert((u32)SOC_GetHostID() == expected.addr && SOCL_GetHostID() == SOC_INADDR_LOOPBACK);
    assert(SOC_InetAtoN("127.0.0.1", &parsed) && parsed.addr == expected.addr);
    assert(SOC_InetAtoN("127.000.00.001", &parsed) && parsed.addr == expected.addr);
    assert(SOC_InetPtoN(SOC_AF_INET, "127.0.0.1", &parsed) == 0 && parsed.addr == expected.addr);
    assert(SOC_InetPtoN(SOC_AF_INET, "invalid", &parsed) == 1);
    SOCHostEnt *host = SOC_GetHostByName("127.0.0.1");
    assert(host && host->addrType == SOC_AF_INET && host->length == sizeof(expected.addr));
    assert(!memcmp(host->addrList[0], &expected.addr, sizeof(expected.addr)));

    check_tcp();
    check_udp_and_stale_handles();
    puts("PASS Platinum SOC over the HeartGold transport: TCP, UDP, polling and handle lifetime");
}
