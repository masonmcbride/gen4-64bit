/* Exercise the shared WinSock transport through the original SOC handle ABI. */
#include "native_network.h"
#include <assert.h>
#include <stdio.h>

int main(void)
{
    uint32_t loopback;
    assert(HG_NetParseIPv4("127.0.0.1", &loopback));
    assert(HG_NetSocket(2, 1, 0) == -39);
    assert(HG_NetStart() == 0 && HG_NetIsStarted());
    HG_NetAddress address = {8, 2, 0, loopback};
    int listener = HG_NetSocket(2, 1, 0);
    assert(listener > 0 && HG_NetBind(listener, &address) == 0);
    assert(HG_NetGetSockName(listener, &address) == 0 && address.port);
    assert(HG_NetListen(listener, 1) == 0);
    int client = HG_NetSocket(2, 1, 0);
    assert(client > 0 && HG_NetConnect(client, &address) == 0);
    HG_NetAddress peer;
    int server = HG_NetAccept(listener, &peer);
    assert(server > 0 && peer.port && peer.ip == loopback);
    char byte = 0;
    assert(HG_NetRecv(server, &byte, 1, 4, NULL) == -6);
    assert(HG_NetSend(client, "A", 1, 4, NULL) == 1);
    HG_NetPollFd ready = {server, 1, 0};
    assert(HG_NetPoll(&ready, 1, 524000) == 1 && ready.revents == 1);
    HG_NetAddress remote;
    assert(HG_NetRecv(server, &byte, 1, 2, &remote) == 1 && byte == 'A');
    assert(remote.ip == peer.ip && remote.port == peer.port);
    assert(HG_NetRecv(server, &byte, 1, 0, NULL) == 1 && byte == 'A');
    assert(HG_NetFcntl(server, 4, 4) == 0 && HG_NetFcntl(server, 3, 0) == 4);
    assert(HG_NetRecv(server, &byte, 1, 0, NULL) == -6);
    assert(HG_NetClose(server) == 0 && HG_NetClose(client) == 0 && HG_NetClose(listener) == 0);

    int receiver = HG_NetSocket(2, 2, 0);
    int sender = HG_NetSocket(2, 2, 0);
    address.port = 0;
    assert(receiver > 0 && sender > 0 && HG_NetBind(receiver, &address) == 0);
    assert(HG_NetGetSockName(receiver, &address) == 0 && address.port);
    assert(HG_NetSend(sender, "B", 1, 0, &address) == 1);
    assert(HG_NetRecv(receiver, &byte, 1, 0, &remote) == 1 && byte == 'B' && remote.ip == loopback);
    assert(HG_NetClose(sender) == 0);
    int next_sender = HG_NetSocket(2, 2, 0);
    assert(next_sender > 0 && sender != next_sender);
    ready = (HG_NetPollFd){sender, 1, 0};
    assert(HG_NetPoll(&ready, 1, -1) == 1 && ready.revents == 0x80);
    HG_NetStop();
    assert(!HG_NetIsStarted() && HG_NetClose(next_sender) == -39);
    puts("WinSock SOC transport: PASS (TCP, UDP, nonblocking, poll and handle lifetime)");
    return 0;
}
