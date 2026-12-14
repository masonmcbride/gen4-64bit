/* Service selection and address parsing follow each game's original middleware. */
#include "native_network.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#define strcasecmp _stricmp
#define inet_pton InetPtonA
#else
#include <arpa/inet.h>
#include <strings.h>
#endif

int HG_NetUseWiimmfi(void)
{
    const char *backend = getenv(HG_WFC_BACKEND_ENV);
    return backend && !strcmp(backend, "wiimmfi");
}

int HG_NetUseLocal(void)
{
    const char *backend = getenv(HG_WFC_BACKEND_ENV);
    return backend && !strcmp(backend, "local");
}

int HG_NetServiceHost(const char *name, char *output, size_t capacity)
{
    if (!name || !output || !capacity)
        return -28;
    const char suffix[] = ".nintendowifi.net";
    size_t length = strlen(name), suffix_length = sizeof(suffix) - 1;
    int service = length > suffix_length && !strcasecmp(name + length - suffix_length, suffix);
    if (HG_NetUseLocal()) {
        if (service || !strcasecmp(name, "sdkdev.gamespy.com") || !strcasecmp(name, "ishikawa.servebeer.com")) {
            if (capacity < sizeof("127.0.0.1"))
                return -28;
            memcpy(output, "127.0.0.1", sizeof("127.0.0.1"));
            return 1;
        }
        if (strcasecmp(name, "localhost") && strcmp(name, "127.0.0.1"))
            return -28;
    }
    if (service && HG_NetUseWiimmfi()) {
        if (length > INT_MAX)
            return -28;
        int result = snprintf(output, capacity, "%.*s.wiimmfi.de", (int)(length - suffix_length), name);
        return result < 0 || (size_t)result >= capacity ? -28 : 1;
    }
    if (length >= capacity)
        return -28;
    memcpy(output, name, length + 1);
    return 0;
}

int HG_NetParseIPv4(const char *name, uint32_t *address)
{
    if (!name || !address)
        return 0;
#ifdef HG_WFC_DECIMAL_IPV4
    /* Platinum's original CPS accepts leading zeros in decimal octets. */
    uint32_t result = 0;
    for (unsigned i = 0; i < 4; ++i) {
        const char *start = name;
        unsigned part = 0;
        while (*name >= '0' && *name <= '9') {
            part = part * 10 + (unsigned)(*name++ - '0');
            if (part > 255)
                return 0;
        }
        if (name == start || *name++ != (i == 3 ? '\0' : '.'))
            return 0;
        result = (result << 8) | part;
    }
    if (!result)
        return 0;
    *address = htonl(result);
#else
    struct in_addr parsed;
    if (inet_pton(AF_INET, name, &parsed) != 1 || !parsed.s_addr)
        return 0;
    *address = parsed.s_addr;
#endif
    return 1;
}
