#include <nitro.h>
#include "../common/wireless/mb_native.h"
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifdef HG_USE_ORIGINAL_WM
#include <nitro/wm/wm_internal.h>

_Static_assert(sizeof(WMDataSet) == 512 && offsetof(WMDataSet, data) == 4, "DS MP data set");
_Static_assert(offsetof(WMDataSharingInfo, dataLength) == 0x810, "DS data-length offset");

static WmStatus status;
static WmSystemWork work = {.status = &status};

static void CheckChild(void)
{
    status.state = WM_STATE_MP_CHILD;
    work.aid = 2;
    WMDataSharingInfo info;
    const u16 port = 3;
    assert(WM_StartDataSharing(&info, port, 1, 4, TRUE) == WM_ERRCODE_SUCCESS);
    assert(info.aidBitmap == 5 && info.stationNumber == 2 && info.dataSetLength == 12);
    assert(work.portCallbacks[port] && work.portCallbackArgs[port] == &info);
    assert((uintptr_t)work.portCallbackArgs[port] > UINT32_MAX);

    WMDataSet packet = {.aidBitmap = 1, .receivedBitmap = 1, .data = {10, 11, 20, 21}};
    WmPortEvent event = {.state = WM_EVENT_PORT_RECEIVE, .port = port,
                         .data = &packet, .arg = &info, .length = 12, .seqNo = 42};
    work.portCallbacks[port](&event);
    assert(info.writeIndex == 0);

    packet.aidBitmap = 5;
    packet.receivedBitmap = 5;
    work.portCallbacks[port](&event);
    assert(info.writeIndex == 1 && info.seqNum[0] == 21);
    u16 *parent = WM_GetSharedDataAddress(&info, &info.ds[0], 0);
    u16 *child = WM_GetSharedDataAddress(&info, &info.ds[0], 2);
    assert(parent && child == parent + 2 && parent[0] == 10 && child[1] == 21);
    assert(!WM_GetSharedDataAddress(&info, &info.ds[0], 1));
    info.ds[0].receivedBitmap = 1;
    assert(!WM_GetSharedDataAddress(&info, &info.ds[0], 2));

    assert(WM_EndDataSharing(&info) == WM_ERRCODE_SUCCESS);
    assert(!work.portCallbacks[port] && !work.portCallbackArgs[port]);
    assert(WM_EndDataSharing(&info) == WM_ERRCODE_ILLEGAL_STATE);
}

static void CheckParentWithoutChildren(void)
{
    status.state = WM_STATE_MP_PARENT;
    work.aid = 0;
    WMDataSharingInfo info;
    const u16 port = 1;
    assert(WM_StartDataSharing(&info, port, 3, 256, FALSE) == WM_ERRCODE_INVALID_PARAM);
    assert(info.aidBitmap == 0);
    assert(WM_StartDataSharing(&info, port, 1, 4, FALSE) == WM_ERRCODE_SUCCESS);
    assert(info.seqNum[0] == 0xffff && info.sendIndex == 1);
    assert(info.stationNumber == 1 && info.writeIndex == 1);
    WMDataSet received;
    u16 local[] = {42, 43};
    assert(WM_StepDataSharing(&info, local, &received) == WM_ERRCODE_SUCCESS);
    assert(WM_StepDataSharing(&info, local, &received) == WM_ERRCODE_SUCCESS);
    u16 *shared = WM_GetSharedDataAddress(&info, &received, 0);
    assert(shared && shared[0] == 42 && shared[1] == 43);
    assert(WM_EndDataSharing(&info) == WM_ERRCODE_SUCCESS);
}

static WmPortEvent notice;
static unsigned notifications;
static void capture_notice(void *message)
{
    notice = *(WmPortEvent *)message;
    ++notifications;
}

static void unexpected_command(PXIFifoTag tag, uPtr word, BOOL error)
{
    assert(0 && "event delivery should not issue an ARM7 command");
}

static void check_port_notices(void)
{
    // Use the callback registered by WM_Init. Inject the two original reply layouts.
    static _Alignas(32) u8 buffer[0xf00];
    PXI_Init();
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_WM, unexpected_command);
    assert(WM_Init(buffer, 0) == WM_ERRCODE_SUCCESS);
    assert(WM_SetPortCallback(3, capture_notice, &notice) == WM_ERRCODE_SUCCESS);
    assert(notifications == 1 && notice.state == WM_EVENT_PORT_INIT);
    PXIFifoCallback receive = PXI_WIN_GetCallback(PXI_FIFO_TAG_WM);
    assert(receive);
    u16 *reply = (u16 *)gWmWork.sys->fifoBuffer;
    reply[0] = WM_API_START_PARENT;
    reply[4] = WM_EVENT_CONNECTED;
    reply[5] = 0x1234; reply[6] = 0x5678; reply[7] = 0x9abc;
    reply[8] = 2; reply[9] = 17;
    for (unsigned i = 0; i < 12; ++i) reply[10 + i] = i + 10;
    reply[22] = 96; reply[23] = 48;
    receive(PXI_FIFO_TAG_WM, (uPtr)reply, FALSE);
    assert(notifications == 2 && notice.state == WM_EVENT_CONNECTED);
    assert(notice.port == 3 && notice.arg == &notice && notice.aid == 2 && notice.myAid == 0);
    assert(notice.connectedAids == 4 && notice.reason == 17 && notice.seqNo == 0xffff);
    assert(notice.maxSendDataSize == 96 && notice.maxRecvDataSize == 48);
    assert(!memcmp(notice.macAddress, reply + 5, 6) && !memcmp(notice.ssid, reply + 10, 24));

    reply[0] = WM_API_START_CONNECT;
    reply[4] = WM_EVENT_DISCONNECTED;
    reply[5] = 3; reply[6] = 15;
    reply[11] = 120; reply[12] = 64;
    receive(PXI_FIFO_TAG_WM, (uPtr)reply, FALSE);
    assert(notifications == 3 && notice.state == WM_EVENT_DISCONNECTED && notice.myAid == 3);
    assert(notice.maxSendDataSize == 64 && notice.maxRecvDataSize == 120);
    assert(!memcmp(notice.macAddress, reply + 8, 6));
    for (unsigned i = 0; i < 12; ++i) assert(!notice.ssid[i]);
    assert(WM_Finish() == WM_ERRCODE_SUCCESS);
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_WM, NULL);
}

static void check_wm_data_sharing(void)
{
    check_port_notices();
    gWmWork.sys = &work;
    gWmWork.initialized = TRUE;
    CheckChild();
    CheckParentWithoutChildren();
}
#endif

/* Production WVR/PXI consumer and real host sockets, with no test backend. */
#include "native_network.h"

extern void SIM_pxiInit(void), SIM_procPXI(void), SIM_procPXI7to9(void);
static int completions;
static WVRResult result;
static void *argument;
static void done(void *arg, WVRResult status) {
    completions++; result = status; argument = arg;
}
static void check_word_fills(void)
{
    const u32 pattern = 0x13579BDF;
    u32 words[19];
    for (unsigned count = 0; count <= 17; count++) {
        for (int fast = 0; fast <= 1; fast++) {
            memset(words, 0x5a, sizeof(words));
            (fast ? MIi_CpuClearFast : MIi_CpuClear32)(pattern, words + 1, count * sizeof(u32));
            for (unsigned i = 0; i < 19; i++)
                assert(words[i] == (i && i <= count ? pattern : 0x5a5a5a5a));
        }
    }
}

static void check_wvr(void)
{
    SIM_pxiInit();
    OS_Init();
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_DISABLE);
    HG_NativeWirelessInitialize();
    assert(PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM7));
    assert(!HG_NativeWirelessCanScanDSBeacons());
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WM, PXI_PROC_ARM7));
    assert(!HG_NetIsStarted());
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_NONE, done, NULL) == WVR_RESULT_INVALID_PARAM);
    assert(!completions);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, &completions) == WVR_RESULT_OPERATING);
    assert(!HG_NetIsStarted() && !completions);
    assert(WVR_TerminateAsync(done, NULL) == WVR_RESULT_ILLEGAL_STATUS);
    SIM_procPXI();
    assert(HG_NetIsStarted() && !completions);
    SIM_procPXI7to9();
    assert(completions == 1 && result == WVR_RESULT_SUCCESS && argument == &completions);
    s32 competitor = OS_GetLockID();
    assert(competitor > 0 && !OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    int socket = HG_NetSocket(2, 2, 0);
    assert(socket > 0);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_ILLEGAL_STATUS);
    assert(WVR_TerminateAsync(done, NULL) == WVR_RESULT_OPERATING);
    SIM_procPXI();
    assert(!HG_NetIsStarted() && HG_NetClose(socket) < 0 && completions == 1);
    assert(!OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    SIM_procPXI7to9();
    assert(completions == 2 && result == WVR_RESULT_SUCCESS && argument == NULL);
    assert(OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_VRAM_LOCKED);
    OSi_UnlockVram(GX_VRAM_D, (u16)competitor);
    for (unsigned i = 0; i < 2; ++i) {
        GXVRamARM7 bank = i ? GX_VRAM_ARM7_256_CD : GX_VRAM_ARM7_128_C;
        assert(WVR_StartUpAsync(bank, NULL, NULL) == WVR_RESULT_OPERATING);
        assert(reg_GX_VRAMCNT_C == 0x82);
        if (i) assert(reg_GX_VRAMCNT_D == 0x8A);
        SIM_procPXI();
        SIM_procPXI7to9();
        assert(HG_NetIsStarted() && !OSi_TryLockVram(GX_VRAM_C, (u16)competitor));
        assert(WVR_TerminateAsync(NULL, NULL) == WVR_RESULT_OPERATING);
        SIM_procPXI();
        SIM_procPXI7to9();
        assert(!HG_NetIsStarted() && OSi_TryLockVram(bank, (u16)competitor));
        OSi_UnlockVram(bank, (u16)competitor);
    }
    OS_ReleaseLockID((u16)competitor);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_OPERATING);
    SIM_procPXI(); SIM_procPXI7to9();
    assert(completions == 3 && result == WVR_RESULT_SUCCESS && HG_NetIsStarted());
    assert(!HG_NetStart());
    socket = HG_NetSocket(2, 2, 0);
    assert(socket > 0);
    assert(WVR_TerminateAsync(NULL, NULL) == WVR_RESULT_OPERATING);
    SIM_procPXI();
    SIM_procPXI7to9();
    assert(HG_NetIsStarted() && HG_NetClose(socket) == 0);
    HG_NetStop();
    assert(!HG_NetIsStarted());
    puts("PASS production native wireless: real socket initialization, queued completion, VRAM ownership, terminate/restart");
}

#if defined(GEN4_TEST_WM_SERVICES) || !defined(GEN4_TEST_WVR)
#include "guest32/guest32.h"
#endif

#ifdef GEN4_TEST_WM_SERVICES
#include "wm_guest32_layout.h"
extern void HG_Wm32_MI_CpuCopy8(void *, uint32_t, uint32_t, uint32_t);
extern void HG_Wm32_MIi_CpuCopy32(void *, uint32_t, uint32_t, uint32_t);
extern void HG_Wm32_MI_CpuFill8(void *, uint32_t, uint8_t, uint32_t);
extern void HG_Wm32_MIi_CpuClear32(void *, uint32_t, uint32_t, uint32_t);
extern void HG_Wm32_DC_StoreRange(void *, uint32_t, uint32_t);
extern void HG_Wm32_DC_InvalidateRange(void *, uint32_t, uint32_t);
static void check_guest_services(void)
{
    void *ram = g32_create(65536, 4096); assert(ram);
    unsigned char *src = g32_allocate(ram, 64, 32), *dst = g32_allocate(ram, 64, 32);
    assert(src && dst && (uintptr_t)src > UINT32_MAX && (uintptr_t)dst > UINT32_MAX);
    uint32_t s = g32_encode(ram, src, 64, 0), d = g32_encode(ram, dst, 64, 0);
    for (unsigned i = 0; i < 64; i++) src[i] = i;
    HG_Wm32_MI_CpuCopy8(ram, s, d, 64); assert(!memcmp(src, dst, 64));
    HG_Wm32_MI_CpuFill8(ram, d, 0x67, 64);
    for (unsigned i = 0; i < 64; i++) assert(dst[i] == 0x67);
    HG_Wm32_MIi_CpuCopy32(ram, s, d, 64); assert(!memcmp(src, dst, 64));
    const uint32_t patterns[] = {0, 0x13579bdf};
    for (unsigned n = 0; n < 2; n++) {
        HG_Wm32_MIi_CpuClear32(ram, patterns[n], d, 64);
        for (unsigned i = 0; i < 64; i += 4) {
            uint32_t word;
            memcpy(&word, dst + i, sizeof(word));
            assert(word == patterns[n]);
        }
    }
    HG_Wm32_DC_StoreRange(ram, d, 64); HG_Wm32_DC_InvalidateRange(ram, d, 64);
    g32_destroy(ram);
}
#elif !defined(GEN4_TEST_WVR)
#include "../common/runtime/arm7.h"
#include "../common/wireless/radio.h"

extern uint16_t platinum_arm7_WMSP_GetAllowedChannel(void *arena, uint16_t channels);

static void check_arm7_radio(void)
{
    static HG_VirtualRadio radio;
    HG_WifiMac mac;
    HG_WifiMacReset(&mac);
    assert(HG_RadioInit(&radio));
    mac.radio = &radio;
    void *arena = g32_create_ds(G32_MAIN_RAM_BASE + 4096);
    G32_Device device = HG_WifiGuest32Device(&mac);
    assert(g32_bind_device(arena, &device));

    /* The original SDK selects the center and two outer channels. Tune
     * through the ARM7 bus so retuning also exercises stale frame removal. */
    assert(platinum_arm7_WMSP_GetAllowedChannel(arena, 0xe000) == 0);
    uint16_t channels = platinum_arm7_WMSP_GetAllowedChannel(arena, 0x07ff);
    assert(channels == 0x0421);
    const uint8_t beacon[36] = {0x80};
    for (unsigned channel = 1; channel <= 13; ++channel) {
        if (!(channels & (1u << (channel - 1)))) continue;
        g32_write_bits(arena, HG_WIFI_REG_BASE + 0x17e, 2, channel, 0);
        g32_write_bits(arena, HG_WIFI_REG_BASE + 0x17c, 2, 5, 0);
        assert(radio.channel == channel && !radio.count);
        assert(HG_RadioInject(&radio, channel, -40, beacon, sizeof(beacon), channel));
    }
    HG_RadioFrame frame;
    assert(HG_RadioReceive(&radio, &frame) && frame.channel == 11 && radio.dropped == 2);
    g32_unbind_device(arena);
    g32_destroy(arena);
    HG_RadioDestroy(&radio);
}

static const uint32_t wmWork = 0x060188a0;
static const uint32_t callbackFlag = 0x027fff96;
static const uint32_t callbackAddress = 0x02000200;
static const uint32_t workBuffer = 0x02000100;
static unsigned sends, waits, locks;
static unsigned mailbox;
enum { wmWorkSize = 0x2000 };

extern uint32_t platinum_arm7_WMSP_GetBuffer4Callback2Wm9(void *arena);
extern void platinum_arm7_WMSP_ReturnResult2Wm9(void *arena, uint32_t callback);

void platinum_arm7_OS_LockMutex(void *arena, uint32_t mutex)
{
    (void)arena;
    assert(mutex == wmWork + 5416 && locks == 0);
    locks++;
}

void platinum_arm7_OS_UnlockMutex(void *arena, uint32_t mutex)
{
    (void)arena;
    assert(mutex == wmWork + 5416 && locks == 1);
    locks--;
}

int platinum_arm7_PXI_SendWordByFifo(void *arena, uint32_t tag, uint32_t data, uint32_t error)
{
    (void)arena;
    assert(tag == 10 && error == 0 && locks == 1 && data == callbackAddress);
    if (++sends == 1) return -1;
    mailbox = data;
    return 0;
}

void platinum_arm7_SVC_WaitByLoop(void *arena, uint32_t delay)
{
    assert(delay == 256);
    waits++;
    (void)HG_Arm7ConsumeWmAcknowledgement(arena);
}

static void check_arm7_wm_ack(void)
{
    void *arena = g32_create_ds(G32_MAIN_RAM_BASE + 4096);
    static HG_Arm7Bus bus;
    G32_Device device = HG_Arm7Device(&bus, arena, NULL, NULL);
    assert(device.context);
    assert(device.span(device.context, wmWork, wmWorkSize) == &bus.ext[wmWork - 0x06000000]);
    assert(!device.span(device.context, 0x0601ffff, 2));
    assert(!device.span(device.context, 0x0380fffe, 4));
    /* Restrict the guest callback to its original 8 KiB window. */
    device.begin = wmWork;
    device.end = wmWork + wmWorkSize;
    device.low_end = 0;
    device.poll = NULL;
    assert(g32_bind_device(arena, &device));
    g32_write_bits(arena, callbackFlag, 2, 4, 0);
    g32_write_bits(arena, wmWork + 5452, 4, workBuffer, 0);
    g32_write_bits(arena, workBuffer + 8, 4, callbackAddress, 0);

    uint32_t result = platinum_arm7_WMSP_GetBuffer4Callback2Wm9(arena);
    assert(result == callbackAddress && locks == 1);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    platinum_arm7_WMSP_ReturnResult2Wm9(arena, result);
    assert(mailbox == callbackAddress && sends == 2 && waits == 1 && locks == 0);

    WMi_PortAcknowledge();
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    result = platinum_arm7_WMSP_GetBuffer4Callback2Wm9(arena);
    assert(result == callbackAddress && waits == 2 && locks == 1);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    platinum_arm7_WMSP_ReturnResult2Wm9(arena, result);
    WMi_PortAcknowledge();
    assert(HG_Arm7ConsumeWmAcknowledgement(arena) == 1);
    assert(HG_Arm7ConsumeWmAcknowledgement(arena) == 0);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 4);
    g32_unbind_device(arena);
    g32_destroy(arena);
    HG_RadioDestroy(&bus.radio);
}

#endif

int main(int argc, char **argv)
{
#ifdef GEN4_TEST_WM_SERVICES
    if (argc == 2 && !strcmp(argv[1], "guest32")) {
        check_guest_services();
        return 0;
    }
#endif
#ifdef GEN4_TEST_WVR
    if (argc != 1) return 2;
#else
    assert(argc == 2);
    if (!strcmp(argv[1], "arm7_wm_ack")) {
        check_arm7_wm_ack();
        return 0;
    }
    if (!strcmp(argv[1], "arm7_radio")) {
        check_arm7_radio();
        return 0;
    }
    if (strcmp(argv[1], "wm_data_sharing")) return 2;
#endif
    /* The four-byte fields can reference different host objects. Forgetting
       one work area must not invalidate the adjacent task. */
    Task tasks[2] = {0};
    MB_PTR(tasks, 4) = &tasks[1];
    MB_PTR(&tasks[1], 4) = &tasks[0];
    assert(MB_PTR(&tasks[0], 4) == &tasks[1] && !tasks[0].flags);
    MB_NativeForget(tasks, sizeof(Task));
    assert(!MB_PTR(tasks, 4) && MB_PTR(&tasks[1], 4) == &tasks[0]);
    MB_NativeForget(tasks, sizeof tasks);
    check_word_fills();
    check_wvr();
#ifdef HG_USE_ORIGINAL_WM
    check_wm_data_sharing();
#endif
    return 0;
}
