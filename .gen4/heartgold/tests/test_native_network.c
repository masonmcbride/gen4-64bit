#include "native_network.h"
#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static HG_NetAddress loopback(void) {
    return (HG_NetAddress){8, 2, 0, htonl(INADDR_LOOPBACK)};
}
int main(void) {
    char mapped[256];
    unsetenv("HEARTGOLD_WFC_BACKEND");
    assert(!HG_NetUseWiimmfi());
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,sizeof(mapped))==0);
    assert(!strcmp(mapped,"gpcm.gs.nintendowifi.net"));
    setenv("HEARTGOLD_WFC_BACKEND","wiimmfi",1);
    assert(HG_NetUseWiimmfi());
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,sizeof(mapped))==1);
    assert(!strcmp(mapped,"gpcm.gs.wiimmfi.de"));
    assert(HG_NetServiceHost("nas.nintendowifi.net.evil",mapped,sizeof(mapped))==0);
    assert(!strcmp(mapped,"nas.nintendowifi.net.evil"));
    assert(HG_NetServiceHost("localhost",mapped,sizeof(mapped))==0 && !strcmp(mapped,"localhost"));
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,4)<0);
    unsetenv("HEARTGOLD_WFC_BACKEND");
    assert(HG_NetSocket(2, 1, 0) < 0);
    assert(HG_NetStart() == 0 && HG_NetIsStarted());
    assert(HG_NetStart() == 0);
    uint32_t ip;
    assert(HG_NetResolve("127.0.0.1", &ip) == 0 && ip == htonl(INADDR_LOOPBACK));
    assert(HG_NetSocket(2, 9, 0) < 0);
    int listener = HG_NetSocket(2, 1, 0);
    HG_NetAddress address = loopback();
    assert(listener > 0 && HG_NetBind(listener, &address) == 0);
    assert(HG_NetGetSockName(listener, &address) == 0 && address.port);
    assert(HG_NetListen(listener, 1) == 0);
    int client = HG_NetSocket(2, 1, 0);
    assert(client > 0 && HG_NetConnect(client, &address) == 0);
    HG_NetAddress peer;
    int accepted = HG_NetAccept(listener, &peer);
    assert(accepted > 0 && peer.family == 2 && peer.length == 8);
    const char payload[] = "payroll ticket evidence";
    assert(HG_NetSend(client, payload, sizeof(payload), 0, NULL) == sizeof(payload));
    HG_NetPollFd event = {accepted, 1, 0};
    assert(HG_NetPoll(&event, 1, 523437) == 1 && (event.revents & 1));
    char buffer[64];
    assert(HG_NetRecv(accepted, buffer, sizeof(buffer), 2, NULL) == sizeof(payload));
    assert(!memcmp(buffer, payload, sizeof(payload)));
    assert(HG_NetRecv(accepted, buffer, sizeof(buffer), 0, NULL) == sizeof(payload));
    assert(HG_NetFcntl(accepted, 4, 4) == 0 && HG_NetFcntl(accepted, 3, 0) == 4);
    assert(HG_NetRecv(accepted, buffer, sizeof(buffer), 0, NULL) == -6);
    int udp = HG_NetSocket(2, 2, 0), sender = HG_NetSocket(2, 2, 0);
    HG_NetAddress target = loopback();
    assert(udp > 0 && sender > 0 && HG_NetBind(udp, &target) == 0);
    assert(HG_NetGetSockName(udp, &target) == 0);
    assert(HG_NetSend(sender, payload, sizeof(payload), 0, &target) == sizeof(payload));
    assert(HG_NetRecv(udp, buffer, sizeof(buffer), 0, &peer) == sizeof(payload));
    assert(!memcmp(buffer, payload, sizeof(payload)) && peer.port && peer.ip == target.ip);
    assert(HG_NetSend(sender, payload, 0, 0, &target) == 0);
    assert(HG_NetRecv(udp, buffer, sizeof(buffer), 0, &peer) == 0);
    assert(HG_NetRecv(udp, buffer, sizeof(buffer), 4, NULL) == -6);
    int stale = sender;
    assert(HG_NetClose(sender) == 0);
    sender = HG_NetSocket(2, 2, 0);
    assert(sender > 0 && sender != stale);
    assert(HG_NetSend(stale, payload, 1, 0, &target) == -39);
    event = (HG_NetPollFd){stale, 1, 0};
    assert(HG_NetPoll(&event, 1, -1) == 1 && event.revents == 0x80);
    assert(HG_NetClose(listener) == 0);
    int refused = HG_NetSocket(2, 1, 0);
    assert(HG_NetConnect(refused, &address) < 0);
    HG_NetStop();
    assert(!HG_NetIsStarted() && HG_NetClose(client) == -39);
    assert(HG_NetStart() == 0);
    int renewed = HG_NetSocket(2, 1, 0);
    assert(renewed > 0 && renewed != client);
    setenv("HEARTGOLD_WFC_BACKEND","local",1);
    assert(HG_NetUseLocal());
    assert(HG_NetServiceHost("nas.nintendowifi.net",mapped,sizeof(mapped))==1 && !strcmp(mapped,"127.0.0.1"));
    assert(HG_NetServiceHost("example.com",mapped,sizeof(mapped))<0);
    assert(HG_NetResolve("example.com", &ip)<0);
    HG_NetAddress outside={8,2,htons(9),htonl(0xc0000201)};
    assert(HG_NetConnect(renewed,&outside)==-28);
    int localUdp=HG_NetSocket(2,2,0);
    assert(localUdp>0 && HG_NetSend(localUdp,payload,sizeof(payload),0,&outside)==-28);
    assert(HG_NetResolve("localhost", &ip)==0 && (ntohl(ip)&0xff000000)==0x7f000000);
    unsetenv("HEARTGOLD_WFC_BACKEND");
    HG_NetStop();
    puts("PASS native macOS networking: real TCP/UDP, DNS, nonblocking I/O, polling, failure, stale handles, cleanup");
    return 0;
}
