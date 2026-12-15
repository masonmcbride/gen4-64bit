/* Behavioral checks against the selected SDK implementations, without mocks. */
#include <nitro.h>
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

_Static_assert(_Generic(&STD_GetStringLength, u32 (*)(const char *): 1, default: 0), "u32 string length ABI");
_Static_assert(_Generic(&MATH_CountPopulation, u8 (*)(u32): 1, default: 0), "u8 population ABI");
_Static_assert(_Generic(&OS_SNPrintf, int (*)(char *, size_t, const char *, ...): 1, default: 0), "Native formatting capacity ABI");
_Static_assert(_Generic(&OS_VSNPrintf, int (*)(char *, size_t, const char *, va_list): 1, default: 0), "Native va_list ABI");

static int format(char *dst, size_t size, const char *fmt, ...)
{
    va_list args;
    va_start(args, fmt);
    int result = OS_VSNPrintf(dst, size, fmt, args);
    va_end(args);
    return result;
}

static void check_interfaces(void)
{
    assert(STD_GetStringLength("") == 0);
    assert(STD_GetStringLength("NitroSDK") == 8);
    assert(STD_GetStringLength("ab\0cd") == 2);
    const char bytes[] = {'a', '\xff', '\x80', 0};
    assert(STD_GetStringLength(bytes) == 3);
    char long_string[4097];
    memset(long_string, 'x', sizeof(long_string));
    long_string[4096] = 0;
    assert(STD_GetStringLength(long_string) == 4096);
    /* Exercise the existing SDK callers which receive the unsigned result. */
    char copy[32] = "a";
    assert(STD_ConcatenateString(copy, "bc") == copy && strcmp(copy, "abc") == 0);
    assert(STD_CopyLString(copy, "abcdef", 4) == 6 && strcmp(copy, "abc") == 0);
    assert(STD_CopyLStringZeroFill(copy, "ab", 8) == 2 && strcmp(copy, "ab") == 0);
    assert(STD_CompareLString("abcdef", "abc") == 0);

    char dst[64];
    const char *expected = "-17/42/002a/abc/Z/%";
    int result = OS_SNPrintf(dst, sizeof(dst), "%d/%u/%04x/%.3s/%c/%%", -17, 42u, 42u, "abcdef", 'Z');
    assert(result == strlen(expected) && strcmp(dst, expected) == 0);
    assert(format(dst, sizeof(dst), "%s:%d", "value", -123) == 10 && strcmp(dst, "value:-123") == 0);
    expected = "-7/-321/8589934592/-4294967297/18446744073709551615";
    result = OS_SNPrintf(dst, sizeof(dst), "%hhd/%hd/%ld/%lld/%llu", (signed char)-7,
        (short)-321, 8589934592L, -4294967297LL, 18446744073709551615ULL);
    assert(result == strlen(expected) && strcmp(dst, expected) == 0);
    /* Required-length queries, exact fit, truncation and zero/one capacity. */
    for (size_t capacity = 0; capacity <= 7; ++capacity) {
        memset(dst, 0x5a, sizeof(dst));
        assert(OS_SNPrintf(dst, capacity, "%s", "abcdef") == 6);
        assert(dst[capacity] == 0x5a);
        if (capacity) {
            assert(dst[capacity - 1] == 0);
            assert(memcmp(dst, "abcdef", capacity - 1) == 0);
        } else assert(dst[0] == 0x5a);
        memset(dst, 0x5a, sizeof(dst));
        assert(format(dst, capacity, "%s", "abcdef") == 6);
        assert(dst[capacity] == 0x5a);
        if (capacity) assert(dst[capacity - 1] == 0 && memcmp(dst, "abcdef", capacity - 1) == 0);
    }
    assert(OS_SNPrintf(NULL, 0, "%s:%u", "query", 42u) == 8);
    assert(format(NULL, 0, "%s:%u", "query", 42u) == 8);
    /* A capacity above u32 range must not wrap to zero on ARM64. Only the
     * short formatted string is accessed; no large allocation is required. */
    _Static_assert(sizeof(size_t) > sizeof(u32), "ARM64 test");
    memset(dst, 0x5a, sizeof(dst));
    assert(OS_SNPrintf(dst, (size_t)UINT32_MAX + 1, "ok") == 2 && strcmp(dst, "ok") == 0);
    assert(format(dst, (size_t)UINT32_MAX + 1, "yes") == 3 && strcmp(dst, "yes") == 0);
    assert(MATH_CountPopulation(0) == 0 && MATH_CountPopulation(UINT32_MAX) == 32);
    for (unsigned i = 0; i < 32; ++i) assert(MATH_CountPopulation(1u << i) == 1);
    assert(MATH_CountPopulation(0x55555555) == 16 && MATH_CountPopulation(0x80000001) == 2);
}

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "FAIL: %s\n", #expr); return 1; \
} } while (0)

_Static_assert(sizeof(void *) == 8, "64-bit host required");
_Static_assert(sizeof(u32) == 4 && sizeof(s32) == 4, "SDK words must stay 32-bit");
_Static_assert(FX32_SIN90 == 4096 && FX32_SIN270 == -4096,
    "Original C generator must encode positive and negative fixed-point constants");

#if !defined(__APPLE__) || !defined(__aarch64__) || defined(SDK_X86) || defined(SDK_BUILD_NX)
#error Native macOS ARM64 SDK configuration required
#endif

static int check_os(void)
{
    CHECK(OS_GetThreadInfo()->current == NULL);
    CHECK(!OS_IsVAlarmAvailable());
    puts("Calling libntr OS_Init");
    fflush(stdout);
    OS_Init();
    CHECK(OS_IsVAlarmAvailable());
    /* Native SDK allocates separate, bounded ID banks for both DS CPUs. */
    s32 ids[2][48];
    unsigned counts[2] = {0, 0};
    for (unsigned cpu = 0; cpu < 2; ++cpu) {
        s32 id;
        while ((id = OS_GetLockIDForProcessor(cpu)) != OS_LOCK_ID_ERROR) {
            CHECK(counts[cpu] < 48);
            CHECK(id >= (cpu ? OS_SUBP_LOCK_ID_START : OS_MAINP_LOCK_ID_START));
            CHECK(id <= (cpu ? OS_SUBP_LOCK_ID_END : OS_MAINP_LOCK_ID_END));
            for (unsigned i = 0; i < counts[cpu]; ++i) CHECK(ids[cpu][i] != id);
            ids[cpu][counts[cpu]++] = id;
        }
        CHECK(counts[cpu] > 0);
        for (unsigned i = 0; i < counts[cpu]; ++i) OS_ReleaseLockID(ids[cpu][i]);
        id = OS_GetLockIDForProcessor(cpu);
        CHECK(id == ids[cpu][0]);
        OS_ReleaseLockID(id);
    }
    OSThreadInfo *info = OS_GetThreadInfo();
    OSThread *launcher = info->current;
    CHECK(info->current != NULL && info->current->id == 0);
    CHECK(info->current->state == OS_THREAD_STATE_READY);
    CHECK(OS_GetSystemWork()->threadinfo_mainp == info);
    CHECK(OS_GetArenaLo(OS_ARENA_MAIN) == (void *)(HW_MAIN_MEM + 0xe3e0));
    CHECK(OS_GetArenaHi(OS_ARENA_MAIN) == (void *)HW_MAIN_MEM_MAIN_END);
    CHECK(OS_GetIrqMask() & OS_IE_FIFO_RECV);
    CHECK(!(OS_GetIrqMask() & OS_IE_V_COUNT));
    CHECK(PXI_IsCallbackReady(PXI_FIFO_TAG_OS, PXI_PROC_ARM9));
    CHECK(PXI_IsCallbackReady(PXI_FIFO_TAG_PM, PXI_PROC_ARM9));

    void *allocation = OS_AllocFromArenaLo(OS_ARENA_MAIN, 64, 4);
    CHECK(allocation != NULL);
    CHECK((uintptr_t)allocation % 4 == 0);
    memset(allocation, 0xa5, 64);
    void *lo = OS_GetArenaLo(OS_ARENA_MAIN);
    CHECK(lo == (unsigned char *)allocation + 64);
    void *aligned = OS_AllocFromArenaLo(OS_ARENA_MAIN, 1, 64);
    CHECK(aligned != NULL && (uintptr_t)aligned % 64 == 0);
    lo = OS_GetArenaLo(OS_ARENA_MAIN);
    CHECK((uintptr_t)lo % 64 == 0);
    OS_Init();
    CHECK(OS_GetArenaLo(OS_ARENA_MAIN) == lo);
    CHECK(OS_GetThreadInfo()->current == launcher);
    CHECK(((unsigned char *)allocation)[63] == 0xa5);
    OS_InitTick();
    OSTick tick = OS_GetTick();
    HG_Delay(20);
    CHECK(OS_GetTick() > tick);
    puts("libntr OS_Init: PASS (arena, allocation, launcher thread, VAlarm, IRQ and PXI callbacks; repeat initialization)");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    if (!strcmp(argv[1], "os")) return check_os();
    if (strcmp(argv[1], "interfaces")) return 2;
    check_interfaces();
    return 0;
}
