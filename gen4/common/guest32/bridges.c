/* Guest32 passes the RAM context first. Each SDK group remains an independent
 * archive member so a cache call cannot admit a CPS or VCT provider. */
#include "guest32.h"

#define GUEST_ACTION(name)               \
    void guest32_##name(void *ram) {     \
        (void)ram;                       \
        name();                          \
    }

#if defined(HG_BRIDGE_MAIN_STATE)
#include <errno.h>

extern int HG_Guest32BindProvenMainState(void *ram);
extern int HG_Guest32BindTypedMainState(void *ram);

void *HG_Guest32CreateBoundMainArena(uint32_t static_end)
{
    if (!g32_valid_ds_static_end(static_end)) {
        errno = EINVAL;
        return NULL;
    }

    void *ram = g32_create_ds(static_end);
    if (ram && (!HG_Guest32BindProvenMainState(ram) || !HG_Guest32BindTypedMainState(ram))) {
        int saved_errno = errno ? errno : EINVAL;
        g32_destroy(ram);
        errno = saved_errno;
        return NULL;
    }

    return ram;
}

#elif defined(HG_BRIDGE_DWC)
/* Original DWC algorithms own their 32-byte headers; native services own RAM. MIT */
#include <stdio.h>
#include <stdlib.h>
/* Match the source-verified native NAS allocator identifier ABI. Guest entry
 * arguments below retain their original signed 32-bit representation. */
extern void DWC_SetMemFunc(void *(*)(uintptr_t, uint32_t, int), void (*)(uintptr_t, void *, uint32_t));
extern void *DWC_AllocEx(uintptr_t, uint32_t, int);
extern void DWC_Free(uintptr_t, void *, uint32_t);
extern void MIi_CpuClear32(uint32_t, void *, uint32_t);
static void *allocate(uintptr_t heap, uint32_t bytes, int alignment) {
    (void)heap;
    return g32_allocate(g32_current(), bytes, (uint32_t)alignment);
}
static void release(uintptr_t heap, void *p, uint32_t bytes) {
    (void)heap;
    g32_release(g32_current(), p, bytes);
}
void g32_dwc_bind(void) { DWC_SetMemFunc(allocate, release); }
void *g32_dwc_alloc(void *ram, int32_t heap, uint32_t bytes, int32_t alignment) {
    void *old = g32_enter(ram);
    void *p = DWC_AllocEx(heap, bytes, alignment);
    g32_leave(old); return p;
}
void g32_dwc_free(void *ram, int32_t heap, void *payload, uint32_t bytes) {
    if (payload) {
        uint32_t offset = g32_encode(ram,payload,0,0);
        if (offset < 32) abort();
        g32_resolve(ram,offset-32,32,0);
    }
    void *old = g32_enter(ram);
    DWC_Free(heap, payload, bytes);
    g32_leave(old);
}
void g32_mi_clear32(void *ram, uint32_t data, void *destination, uint32_t bytes) {
    /* The typed span is checked by the generated bridge before this call. */
    (void)ram;
    if (((uintptr_t)destination & 3) || (bytes & 3)) {
        fputs("guest32 MI: requires aligned full-word span\n",stderr); abort();
    }
    MIi_CpuClear32(data, destination, bytes);
}

#elif defined(HG_BRIDGE_WM)
/* WM guest32 calls to existing native SDK services. MIT.
 * State/command/callback providers remain original WM-core responsibilities. */
#include <nitro.h>
#include "wm_guest32_layout.h"
uint32_t HG_Wm32_OS_DisableInterrupts(void *ram)
{ (void)ram; return OS_DisableInterrupts(); }
uint32_t HG_Wm32_OS_RestoreInterrupts(void *ram, uint32_t mode)
{ (void)ram; return OS_RestoreInterrupts(mode); }

void HG_Wm32_DC_InvalidateRange(void *ram, uint32_t p, uint32_t n)
{ DC_InvalidateRange(g32_resolve(ram, p, n, 0), n); }
void HG_Wm32_DC_StoreRange(void *ram, uint32_t p, uint32_t n)
{ DC_StoreRange(g32_resolve(ram, p, n, 0), n); }
void HG_Wm32_MI_CpuCopy8(void *ram, uint32_t src, uint32_t dst, uint32_t n)
{ MI_CpuCopy8(g32_resolve(ram, src, n, 0), g32_resolve(ram, dst, n, 0), n); }
void HG_Wm32_MIi_CpuCopy32(void *ram, uint32_t src, uint32_t dst, uint32_t n)
{ MIi_CpuCopy32(g32_resolve(ram, src, n, 0), g32_resolve(ram, dst, n, 0), n); }
void HG_Wm32_MI_CpuFill8(void *ram, uint32_t dst, uint8_t value, uint32_t n)
{ MI_CpuFill8(g32_resolve(ram, dst, n, 0), value, n); }
void HG_Wm32_MIi_CpuClear32(void *ram, uint32_t value, uint32_t dst, uint32_t n)
{ MIi_CpuClear32(value, g32_resolve(ram, dst, n, 0), n); }
void HG_Wm32_RTC_Init(void *ram) { (void)ram; RTC_Init(); }
uint32_t HG_Wm32_RTC_GetTime(void *ram, uint32_t time)
{
    _Static_assert(sizeof(RTCTime) == 12, "original WM RTC record");
    return RTC_GetTime(g32_resolve(ram, time, sizeof(RTCTime), 0));
}

#elif defined(HG_BRIDGE_CACHE)
#include <nitro/os/ARM9/cache.h>

#define CACHE_RANGE(name)                                                    \
    void guest32_##name(void *ram, uint32_t address, uint32_t size) {         \
        name(g32_memory_span(ram, address, size), size);                      \
    }

GUEST_ACTION(DC_InvalidateAll)
GUEST_ACTION(DC_StoreAll)
GUEST_ACTION(DC_FlushAll)
GUEST_ACTION(DC_WaitWriteBufferEmpty)
GUEST_ACTION(IC_InvalidateAll)
CACHE_RANGE(DC_InvalidateRange)
CACHE_RANGE(DC_StoreRange)
CACHE_RANGE(DC_FlushRange)
CACHE_RANGE(IC_InvalidateRange)

#elif defined(HG_BRIDGE_CPS_RETURN) || defined(HG_BRIDGE_CPS_ARGS)
#include "cps/cps_internal.h"
#include "cps/cps_ssl_internal.h"

/* Scalar adapters only. CPS global state still requires separate admission. */
#ifdef HG_BRIDGE_CPS_RETURN
GUEST_ACTION(CPS_SocFlush)
GUEST_ACTION(CPS_SocRelease)
GUEST_ACTION(CPS_SocUnRegister)
GUEST_ACTION(CPS_SocUse)
GUEST_ACTION(CPS_TcpClose)
GUEST_ACTION(CPS_TcpShutdown)

uint32_t guest32_CPS_GetSslHandshakePriority(void *ram) {
    (void)ram;
    return CPS_GetSslHandshakePriority();
}

int32_t guest32_CPS_SocGetLength(void *ram) {
    (void)ram;
    return CPS_SocGetLength();
}

int32_t guest32_CPS_TcpConnect(void *ram) {
    (void)ram;
    return CPS_TcpConnect();
}

#else
/* Guest scalar words are 32-bit. Original narrow parameters are
 * converted according to their declared Nintendo SDK types. */

void guest32_CPS_SetSsl(void *ram, uint32_t enable) {
    (void)ram;
    CPS_SetSsl((int32_t)enable);
}

void guest32_CPS_SetSslHandshakePriority(void *ram, uint16_t priority) {
    (void)ram;
    CPS_SetSslHandshakePriority(priority);
}

void guest32_CPS_SocBind(
    void *ram, uint32_t localPort, uint16_t remotePort, uint32_t remoteIp
) {
    (void)ram;
    CPS_SocBind((uint16_t)localPort, (uint16_t)remotePort, remoteIp);
}

void guest32_CPS_SocConsume(void *ram, uint32_t length) {
    (void)ram;
    CPS_SocConsume(length);
}

#endif

#elif defined(HG_BRIDGE_VCT)
#include "vct/vct_audio_internal.h"
#include "vct/vct_ssp_internal.h"

int32_t guest32_VCT_AddConferenceClient(void *ram, uint8_t aid) {
    (void)ram;
    return VCT_AddConferenceClient((uint8_t)aid);
}

void guest32_VCT_EnableEchoCancel(void *ram, uint32_t enabled) {
    (void)ram;
    VCT_EnableEchoCancel((int32_t)enabled);
}

void guest32_VCT_EnableVAD(void *ram, uint32_t enabled) {
    (void)ram;
    VCT_EnableVAD((int32_t)enabled);
}

int32_t guest32_VCT_SetCodec(void *ram, uint32_t codec) {
    (void)ram;
    return VCT_SetCodec((int32_t)codec);
}

#else
#include <string.h>

/* Guest strings can cross device and arena boundaries. Resolve each character
 * separately until its terminator or limit, and check each bulk span as a unit. */
static uint32_t advance(uint32_t address, uint32_t delta) {
    if (delta > UINT32_MAX - address)
        __builtin_trap();
    return address + delta;
}

static unsigned char byte_at(void *ram, uint32_t address, uint32_t index) {
    return *(const unsigned char *)g32_resolve(ram, advance(address, index), 1, 0);
}

uint32_t guest32_strlen(void *ram, uint32_t address) {
    uint32_t length = 0;
    while (byte_at(ram, address, length))
        length = advance(length, 1);
    return length;
}

static int32_t compare(void *ram, uint32_t a, uint32_t b, uint64_t limit) {
    for (uint32_t i = 0; i < limit; i = advance(i, 1)) {
        unsigned char x = byte_at(ram, a, i);
        unsigned char y = byte_at(ram, b, i);
        if (!x || x != y)
            return (int32_t)x - (int32_t)y;
    }
    return 0;
}

int32_t guest32_strcmp(void *ram, uint32_t a, uint32_t b) {
    return compare(ram, a, b, UINT64_MAX);
}

int32_t guest32_strncmp(void *ram, uint32_t a, uint32_t b, uint32_t n) {
    return compare(ram, a, b, n);
}

uint32_t guest32_memcpy(void *ram, uint32_t dest, uint32_t src, uint32_t n) {
    if (n)
        memcpy(g32_memory_span(ram, dest, n), g32_memory_span(ram, src, n), n);
    return dest;
}

uint32_t guest32_memmove(void *ram, uint32_t dest, uint32_t src, uint32_t n) {
    if (n)
        memmove(g32_memory_span(ram, dest, n), g32_memory_span(ram, src, n), n);
    return dest;
}

uint32_t guest32_memset(void *ram, uint32_t dest, int32_t value, uint32_t n) {
    if (n)
        memset(g32_memory_span(ram, dest, n), value, n);
    return dest;
}

int32_t guest32_memcmp(void *ram, uint32_t a, uint32_t b, uint32_t n) {
    return n ? memcmp(g32_memory_span(ram, a, n), g32_memory_span(ram, b, n), n) : 0;
}

uint32_t guest32_strcpy(void *ram, uint32_t dest, uint32_t src) {
    return guest32_memcpy(ram, dest, src, advance(guest32_strlen(ram, src), 1));
}

uint32_t guest32_strncpy(void *ram, uint32_t dest, uint32_t src, uint32_t n) {
    unsigned char *output = g32_memory_span(ram, dest, n);
    for (uint32_t i = 0; i < n; ++i) {
        output[i] = byte_at(ram, src, i);
        if (!output[i]) {
            memset(output + i, 0, n - i);
            break;
        }
    }
    return dest;
}

uint32_t guest32_strcat(void *ram, uint32_t dest, uint32_t src) {
    uint32_t offset = guest32_strlen(ram, dest);
    uint32_t size = advance(guest32_strlen(ram, src), 1);
    unsigned char *output = g32_memory_span(ram, dest, advance(offset, size));
    memcpy(output + offset, g32_memory_span(ram, src, size), size);
    return dest;
}

uint32_t guest32_strchr(void *ram, uint32_t s, int32_t c) {
    for (uint32_t i = 0;; ++i) {
        unsigned char value = byte_at(ram, s, i);
        if (value == (unsigned char)c)
            return advance(s, i);
        if (!value)
            return 0;
    }
}

uint32_t guest32_strstr(void *ram, uint32_t haystack, uint32_t needle) {
    uint32_t h = guest32_strlen(ram, haystack);
    uint32_t n = guest32_strlen(ram, needle);
    if (!n)
        return haystack;
    if (n > h)
        return 0;
    const unsigned char *hp = g32_memory_span(ram, haystack, h);
    const unsigned char *np = g32_memory_span(ram, needle, n);
    for (uint32_t i = 0; i <= h - n; ++i)
        if (!memcmp(hp + i, np, n))
            return advance(haystack, i);
    return 0;
}
#endif
