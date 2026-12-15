#include "native_http.h"
#include "native_network.h"
#ifdef _WIN32
#include <winsock2.h>
#include "desktop.h"
#define setenv HG_SetEnv
#define unsetenv HG_UnsetEnv
#else
#include <arpa/inet.h>
#include <unistd.h>
#include "native_access.h"
#endif
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static HG_NetAddress loopback(void) {
    return (HG_NetAddress){8, 2, 0, htonl(INADDR_LOOPBACK)};
}

void check_soc_transport(void) {
    char mapped[256];
    /* Compare the library's configured backend against the independent cartridge selection. */
#ifdef HG_CARTRIDGE_PLATINUM
    const char *setting = "PLATINUM_WFC_BACKEND", *other = "HEARTGOLD_WFC_BACKEND";
#else
    const char *setting = "HEARTGOLD_WFC_BACKEND", *other = "PLATINUM_WFC_BACKEND";
#endif
    assert(setenv(setting, "local", 1) == 0 && setenv(other, "wiimmfi", 1) == 0);
    assert(HG_NetUseLocal() && !HG_NetUseWiimmfi());
    HG_HttpResponse response = {0};
    const char *url = "http://example.com/";
    const char *get = "GET / HTTP/1.1\r\n\r\n";
    assert(HG_HttpFetch(url, get, 100, NULL, NULL, &response) == 3);
    assert(HG_HttpFetch(url, "GET /\r\n\r\n", 100, NULL, NULL, &response) == 5);
    assert(HG_HttpFetch("http://127.0.0.1/", "GET / HTTP/1.1\r\nbad\r\n\r\n", 100, NULL, NULL, &response) == 5);
    assert(HG_HttpFetchStream(url, get, strlen(get), 100, NULL, 1, NULL, NULL, NULL, &response) == 5);
    assert(!response.bytes && !response.size && !response.status);
    assert(unsetenv(setting) == 0 && unsetenv(other) == 0);
    assert(!HG_NetUseLocal() && !HG_NetUseWiimmfi());
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,sizeof(mapped))==0);
    assert(!strcmp(mapped,"gpcm.gs.nintendowifi.net"));
    setenv(HG_WFC_BACKEND_ENV,"wiimmfi",1);
    assert(HG_NetUseWiimmfi());
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,sizeof(mapped))==1);
    assert(!strcmp(mapped,"gpcm.gs.wiimmfi.de"));
    assert(HG_NetServiceHost("nas.nintendowifi.net.evil",mapped,sizeof(mapped))==0);
    assert(!strcmp(mapped,"nas.nintendowifi.net.evil"));
    assert(HG_NetServiceHost("localhost",mapped,sizeof(mapped))==0 && !strcmp(mapped,"localhost"));
    assert(HG_NetServiceHost("gpcm.gs.nintendowifi.net",mapped,4)<0);
    unsetenv(HG_WFC_BACKEND_ENV);
    uint32_t loopback_ip;
    assert(HG_NetParseIPv4("127.0.0.1", &loopback_ip) && loopback_ip == htonl(INADDR_LOOPBACK));
    assert(HG_NetSocket(2, 1, 0) == -39);
    assert(HG_NetAcquire(HG_NET_WVR) == 0);
    assert(HG_NetAcquire(HG_NET_WVR) == 1);
    assert(HG_NetStart() == 0 && HG_NetIsStarted());
    assert(HG_NetRelease(HG_NET_WVR) == 0 && HG_NetIsStarted());
    assert(HG_NetRelease(HG_NET_WVR) == 1 && HG_NetIsStarted());
    assert(HG_NetStart() == 0);
    uint32_t ip;
    assert(HG_NetResolve("127.0.0.1", &ip) == 0 && ip == htonl(INADDR_LOOPBACK));
    assert(HG_NetSocket(2, 9, 0) < 0);
    int listener = HG_NetSocket(2, 1, 0);
    HG_NetAddress address = loopback();
    assert(listener > 0 && HG_NetBind(listener, &address) == 0);
    assert(HG_NetGetSockName(listener, &address) == 0 && address.port);
    // A packet can carry an unaligned SDK record. Only the eight wire bytes may change.
    _Alignas(8) unsigned char record[10] = {1, [9] = 2};
    assert(HG_NetGetSockName(listener, record + 1) == 0);
    assert(!memcmp(record + 1, &address, sizeof(address)) && record[0] == 1 && record[9] == 2);
    HG_NetPollFd invalid = {-1, 1, 0};
    memcpy(record + 1, &invalid, sizeof(invalid));
    assert(HG_NetPoll(record + 1, 129, 0) == -28 && !memcmp(record + 1, &invalid, sizeof(invalid)));
    assert(HG_NetPoll(record + 1, 1, 0) == 1);
    invalid.revents = 0x80;
    assert(!memcmp(record + 1, &invalid, sizeof(invalid)) && record[0] == 1 && record[9] == 2);
    assert(HG_NetListen(listener, 1) == 0);
    /* Repeat the same exchange with a larger payload, leaving that pair
       open to verify that stopping the session invalidates live handles. */
    const char payload[] = "payroll ticket evidence";
    char byte, buffer[64];
    HG_NetAddress peer, remote;
    int client = 0;
    for (int large = 0; large < 2; ++large) {
        client = HG_NetSocket(2, 1, 0);
        assert(client > 0 && HG_NetConnect(client, &address) == 0);
        int accepted = HG_NetAccept(listener, &peer);
        assert(accepted > 0 && peer.family == 2 && peer.length == 8);
        assert(peer.port && peer.ip == loopback_ip);
        const char *data = large ? payload : "A";
        int length = large ? sizeof(payload) : 1;
        int capacity = large ? sizeof(buffer) : 1;
        int flags = large ? 0 : 4;
        if (!large) assert(HG_NetRecv(accepted, buffer, 1, 4, NULL) == -6);
        assert(HG_NetSend(client, data, length, flags, NULL) == length);
        HG_NetPollFd ready = {accepted, 1, 0};
        assert(HG_NetPoll(&ready, 1, large ? 523437 : 524000) == 1);
        assert(large ? (ready.revents & 1) : ready.revents == 1);
        assert(HG_NetRecv(accepted, buffer, capacity, 2, large ? NULL : &remote) == length);
        assert(!memcmp(buffer, data, length));
        if (!large) assert(remote.ip == peer.ip && remote.port == peer.port);
        memset(buffer, 0, sizeof(buffer));
        assert(HG_NetRecv(accepted, buffer, capacity, 0, NULL) == length);
        assert(!memcmp(buffer, data, length));
        assert(HG_NetFcntl(accepted, 4, 4) == 0 && HG_NetFcntl(accepted, 3, 0) == 4);
        assert(HG_NetRecv(accepted, buffer, capacity, 0, NULL) == -6);
        if (!large) assert(HG_NetClose(accepted) == 0 && HG_NetClose(client) == 0);
    }
    int udp = HG_NetSocket(2, 2, 0), sender = HG_NetSocket(2, 2, 0);
    HG_NetAddress target = loopback();
    assert(udp > 0 && sender > 0 && HG_NetBind(udp, &target) == 0);
    assert(HG_NetGetSockName(udp, &target) == 0 && target.port);
    assert(HG_NetSend(sender, "B", 1, 0, &target) == 1);
    assert(HG_NetRecv(udp, &byte, 1, 0, &remote) == 1 && byte == 'B' && remote.ip == loopback_ip);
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
    HG_NetPollFd event = {stale, 1, 0};
    assert(HG_NetPoll(&event, 1, -1) == 1 && event.revents == 0x80);
    assert(HG_NetClose(listener) == 0);
    int refused = HG_NetSocket(2, 1, 0);
    assert(HG_NetConnect(refused, &address) < 0);
    HG_NetPollFd pair[] = {{stale, 1, 0}, {client, 8, 0}};
    assert(HG_NetPoll(pair, 2, -1) == 2 && pair[0].revents == 0x80 && (pair[1].revents & 8));
    HG_NetStop();
    assert(!HG_NetIsStarted() && HG_NetClose(client) == -39 && HG_NetClose(sender) == -39);
    assert(HG_NetStart() == 0);
    int renewed = HG_NetSocket(2, 1, 0);
    assert(renewed > 0 && renewed != client);
    setenv(HG_WFC_BACKEND_ENV,"local",1);
    assert(HG_NetUseLocal());
    assert(HG_NetServiceHost("nas.nintendowifi.net",mapped,sizeof(mapped))==1 && !strcmp(mapped,"127.0.0.1"));
    assert(HG_NetServiceHost("example.com",mapped,sizeof(mapped))<0);
    assert(HG_NetResolve("example.com", &ip)<0);
    HG_NetAddress outside={8,2,htons(9),htonl(0xc0000201)};
    assert(HG_NetConnect(renewed,&outside)==-28);
    int localUdp=HG_NetSocket(2,2,0);
    assert(localUdp>0 && HG_NetSend(localUdp,payload,sizeof(payload),0,&outside)==-28);
    assert(HG_NetResolve("localhost", &ip)==0 && (ntohl(ip)&0xff000000)==0x7f000000);
    unsetenv(HG_WFC_BACKEND_ENV);
    HG_NetStop();
    puts("PASS native TCP/UDP, DNS, nonblocking I/O, polling, failure, stale handles and cleanup");
}

#ifndef _WIN32
int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--transport")) {
        check_soc_transport();
        return 0;
    }
    if (!HG_NetUseLocal()) { fputs("Use HEARTGOLD_WFC_BACKEND=local\n",stderr); return 3; }
    if (argc==2 && !strcmp(argv[1],"--casesignal")) {
        unsetenv("HEARTGOLD_CASESIGNAL");
        if (HG_LocalPlazaCaseSignalMessage(1,34)) return 2;
        setenv("HEARTGOLD_CASESIGNAL","0",1);
        if (HG_LocalPlazaCaseSignalMessage(1,19)) return 2;
        setenv("HEARTGOLD_CASESIGNAL","1",1);
        if (HG_LocalPlazaCaseSignalMessage(0,19) || HG_LocalPlazaCaseSignalMessage(1,18)) return 2;
        const char *label=HG_LocalPlazaCaseSignalMessage(1,34);
        const char *response=HG_LocalPlazaCaseSignalMessage(1,19);
        if (!label || strcmp(label,"CaseSignal") || !response || !strstr(response,"browser")) return 2;
        puts("CaseSignal native counter trigger passed.");
        return 0;
    }
    HG_LocalPlazaJoinReset();
    for (int attempt=0;attempt<1900;attempt++) {
        int status=HG_LocalPlazaJoinPoll();
        if (status) {
            puts(status>0 ? "CaseSignal join authorized; lobby admission remains separate." : "CaseSignal join denied.");
            return status>0 ? 0 : 2;
        }
        usleep(100000);
    }
    fputs("Local join authorization timed out\n",stderr); return 4;
}
#endif
