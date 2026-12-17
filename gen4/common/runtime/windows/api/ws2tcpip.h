/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>
#include <winsock2.h>
typedef int socklen_t;
struct addrinfo {
    int ai_flags, ai_family, ai_socktype, ai_protocol;
    size_t ai_addrlen;
    char *ai_canonname;
    struct sockaddr *ai_addr;
    struct addrinfo *ai_next;
};
GEN4_IMPORT(ws2_32, int, getaddrinfo, const char *, const char *, const struct addrinfo *, struct addrinfo **);
GEN4_IMPORT(ws2_32, void, freeaddrinfo, struct addrinfo *);
GEN4_IMPORT(ws2_32, int, inet_pton, int, const char *, void *);
#define InetPtonA inet_pton
