/* WM data sharing needs the original DS structures. The SOC and WDS tests
 * compile against the native SDK layout in a separate executable. */
#ifdef HG_USE_ORIGINAL_WM
#include <nitro.h>
#include <nitro/wm/wm_internal.h>
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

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

static void check_wm_data_sharing(void)
{
    gWmWork.sys = &work;
    gWmWork.initialized = TRUE;
    CheckChild();
    CheckParentWithoutChildren();
}

#include "guest32/guest32.h"
#include "guest32/guest32_device.h"
#include "../common/runtime/runtime.h"
#include <string.h>

static const uint32_t wmWork = 0x060188a0;
static const uint32_t callbackFlag = 0x027fff96;
static const uint32_t callbackAddress = 0x02000200;
static const uint32_t workBuffer = 0x02000100;
static unsigned sends, waits, locks;
static unsigned mailbox;
static uint8_t ext[0x2000];

extern uint32_t platinum_arm7_WMSP_GetBuffer4Callback2Wm9(void *arena);
extern void platinum_arm7_WMSP_ReturnResult2Wm9(void *arena, uint32_t callback);

static void *ExtSpan(void *context, uint32_t address, uint32_t size)
{
    (void)context;
    if (address < wmWork || (uint64_t)address + size > wmWork + sizeof(ext)) return NULL;
    return &ext[address - wmWork];
}

static int ReadExt(void *context, uint32_t address, uint32_t size, uint64_t *value)
{
    void *span = ExtSpan(context, address, size);
    if (!span || size > sizeof(*value)) return 0;
    *value = 0;
    memcpy(value, span, size);
    return 1;
}

static int WriteExt(void *context, uint32_t address, uint32_t size, uint64_t value)
{
    void *span = ExtSpan(context, address, size);
    if (!span || size > sizeof(value)) return 0;
    memcpy(span, &value, size);
    return 1;
}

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
    G32_Device device = {.context = ext, .begin = wmWork, .end = wmWork + sizeof(ext), .span = ExtSpan,
                         .read = ReadExt, .write = WriteExt};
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
}
#else
#include <nitroWiFi/soc.h>

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <ntr_process.h>
#define setenv HG_SetEnv

/* The isolated socket probe must never reset the emulated cartridge. */
_Noreturn void HG_NativeResetCartridge(u32 parameter)
{
    (void)parameter;
    abort();
}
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

static void check_native_soc(void)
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

#ifndef _WIN32

#include "global.h"
#include "crypto/rc4.h"

#include <assert.h>
#include <string.h>

extern const u8 platinumWdsKeyPrefix[4];

static void MakeBeacon(WMBssDesc *beacon, const MATHCRC16Table *crc, const char *ssid, u16 group, u16 rssi)
{
    memset(beacon, 0, sizeof(*beacon));
    beacon->length = sizeof(*beacon) / 2;
    beacon->rssi = rssi;
    beacon->bssid[5] = 1;
    beacon->gameInfo.magicNumber = 1;
    beacon->gameInfo.ggid = 0x857;
    beacon->gameInfo.tgid = group;
    u8 payload[WDS_PAYLOAD_SIZE] = {0};
    memcpy(payload, ssid, strlen(ssid));
    memcpy(payload + 32, "SPOT000001", 10);
    memcpy(payload + 68, "sample", 6);
    payload[101] = 3;
    payload[102] = 2;
    u16 check = MATH_CalcCRC16(crc, payload, 110);
    payload[110] = (u8)check;
    payload[111] = (u8)(check >> 8);

    u8 key[8];
    memcpy(key, platinumWdsKeyPrefix, 4);
    memcpy(key + 4, beacon->bssid + 2, 4);
    CRYPTORC4FastContext context;
    CRYPTO_RC4FastInit(&context, key, sizeof(key));
    CRYPTO_RC4FastEncrypt(&context, payload, sizeof(payload), beacon->gameInfo.userGameInfo);
}

static void check_wfc_wds(void)
{
    MATHCRC16Table crc;
    MATHi_CRC16InitTableRev(&crc, 0xa001);
    WMBssDesc descriptor;
    WdsBeacon options[3];
    MakeBeacon(&descriptor, &crc, "first", 1, 16);
    assert(DWCi_WdsDecodeBeacon(&options[0], &descriptor, &crc));
    assert(options[0].group == 1 && options[0].strength == 29);
    MakeBeacon(&descriptor, &crc, "second", 2, 20);
    assert(DWCi_WdsDecodeBeacon(&options[1], &descriptor, &crc));
    assert(options[1].group == 2 && options[1].strength == 30);
    MakeBeacon(&descriptor, &crc, "third", 3, 22);
    assert(DWCi_WdsDecodeBeacon(&options[2], &descriptor, &crc));
    assert(options[2].strength == 5);
    descriptor.gameInfo.userGameInfo[7] ^= 0x100;
    WdsBeacon ignored;
    assert(!DWCi_WdsDecodeBeacon(&ignored, &descriptor, &crc));
    descriptor.gameInfo.ggid = 0;
    assert(!DWCi_WdsDecodeBeacon(&ignored, &descriptor, &crc));

    DWCWDSData result = {0};
    assert(DWCi_WdsChooseAp(&result, options, 3));
    assert(!memcmp(result.ssid, "second", 6) && !memcmp(result.apnum, "SPOT000001", 10));
    assert(result.wepMode == 3 && !memcmp(result.wep, "sample", 6));
    options[1].payload[32] = 0;
    options[0].payload[101] = 4;
    assert(DWCi_WdsChooseAp(&result, options, 3));
    assert(!memcmp(result.ssid, "third", 5));

    assert(!DWC_AC_StartupGetWDSInfo(&result));
    assert(DWC_AC_ProcessGetWDSInfo() == DWC_WDS_STATE_FAILED);
    DWC_AC_CleanupGetWDSInfo();
}

#include <nitro.h>
#include <nitroWiFi/cps.h>
#include <ac/dwc_ac.h>

#include <assert.h>
#include <stdint.h>

extern BOOL DWC_Auth_SetNasTimeDiff(const char *serverDate);
extern BOOL DWCnastimediffvalid;
extern s64 DWCnastimediffbase;
extern s64 DWCnastimediff;

RTCResult RTC_GetDateTime(RTCDate *date, RTCTime *time)
{
    *date = (RTCDate) {.year = 6, .month = 3, .day = 4};
    *time = (RTCTime) {.hour = 1, .minute = 28, .second = 13};
    return RTC_RESULT_SUCCESS;
}

static void check_wfc_state(void)
{
    u8 spotInfo[10] = {0xa5};
    assert(DWC_AC_GetApType() == DWC_AC_AP_TYPE_FALSE);
    assert(!DWC_AC_GetApSpotInfo(spotInfo) && spotInfo[0] == 0xa5);

    assert(CPS_GetSslHandshakePriority() == UINT32_MAX);
    CPS_SetSslHandshakePriority(20);
    assert(CPS_GetSslHandshakePriority() == 20);

    assert(!DWCnastimediffvalid);
    assert(!DWC_Auth_SetNasTimeDiff("Fri, 03 Unk 2006 01:28:13 GMT"));
    assert(!DWCnastimediffvalid);
    assert(DWC_Auth_SetNasTimeDiff("Fri, 03 Mar 2006 01:28:13 GMT"));
    assert(DWCnastimediffvalid && DWCnastimediff == 86400);

    RTCDate date;
    RTCTime time;
    assert(RTC_GetDateTime(&date, &time) == RTC_RESULT_SUCCESS);
    assert(DWCnastimediffbase == RTC_ConvertDateTimeToSecond(&date, &time));
    assert(!DWC_Auth_SetNasTimeDiff("Fri, 03 Mar 2006 01-28-13 GMT"));
    assert(DWCnastimediffvalid && DWCnastimediff == 86400);
}

#include "archive.h"

#include <nitro.h>
#include <nitro/mb.h>
#include <ntr_host.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);
extern char *gWifiSetupMessageBankPaths[];
extern char *gWifiSetupFontPaths[];
extern char *gWifiSetupWhStateNames[];
extern void WifiSetupArchive_Load(void);
extern void WifiSetupArchive_Unload(void);
extern void WifiSetupHeap_Init(void *heap);
extern void WifiSetupHeap_Destroy(void);
extern void *WifiSetupFile_Load(const char *path, u32 *size, int alignment);
extern void WifiSetupFile_Free(void *data);

static u32 ReadLE32(const u8 *bytes) {
    return (u32)bytes[0] | ((u32)bytes[1] << 8) | ((u32)bytes[2] << 16) | ((u32)bytes[3] << 24);
}

static void CompareFiles(FSArchive *archive, const u8 *reference, u32 length, u8 *buffer) {
    FSFileID first;
    assert(FS_ConvertPathToFileID(&first, "dwc:/char/eb2Ap.nsc.l"));
    assert(first.arc == archive && first.file_id == 0);
    assert(FS_ConvertPathToFileID(&first, "char/eb2Ap.nsc.l"));
    assert(first.arc == archive && first.file_id == 0);
    assert((uintptr_t)gWifiSetupMessageBankPaths[1] > UINT32_MAX);
    assert(strcmp(gWifiSetupMessageBankPaths[1], "msg/eng.bmg.l") == 0);
    assert(FS_ConvertPathToFileID(&first, gWifiSetupMessageBankPaths[1]));
    assert(first.arc == archive);
    assert(FS_ConvertPathToFileID(&first, gWifiSetupFontPaths[0]));
    assert(first.arc == archive);
    assert(strcmp(gWifiSetupWhStateNames[0], "DWCi_MOV_WH_SYSSTATE_STOP") == 0);
    assert(strcmp(gWifiSetupWhStateNames[55], "DWCi_MOV_WH_ERRCODE_NO_RADIO") == 0);

    u32 fat = ReadLE32(reference + 8);
    u32 fat_size = ReadLE32(reference + 12);
    assert(fat_size == 394 * 8 && fat + fat_size <= length);
    for (u32 i = 0; i < fat_size / 8; ++i) {
        u32 top = ReadLE32(reference + fat + i * 8);
        u32 bottom = ReadLE32(reference + fat + i * 8 + 4);
        assert(top <= bottom && bottom <= length);

        FSFile file;
        FS_InitFile(&file);
        FSFileID id = {.arc = archive, .file_id = i};
        assert(FS_OpenFileFast(&file, id));
        u32 size = bottom - top;
        assert(FS_GetLength(&file) == size);
        assert(FS_ReadFileAsync(&file, buffer, size) == (s32)size);
        assert(FS_WaitAsync(&file));
        assert(memcmp(reference + top, buffer, size) == 0);
        assert(FS_CloseFile(&file));
    }
}

static void CheckDownloadSegment(void) {
    FSFile child;
    FS_InitFile(&child);
    assert(FS_OpenFile(&child, "dwc:/move/child.srl"));
    u8 header[0x160];
    assert(FS_ReadFile(&child, header, sizeof header) == sizeof header);
    assert(FS_SeekFile(&child, 0, FS_SEEK_SET));
    u32 size = MB_GetSegmentLength(&child);
    assert(size >= ReadLE32(header + 0x2c) + ReadLE32(header + 0x3c) + sizeof header);
    assert(FS_GetPosition(&child) == 0);
    void *segment = malloc(size);
    assert(segment && (uintptr_t)segment > UINT32_MAX);
    assert(MB_ReadSegment(&child, segment, size));
    assert(memcmp(segment, header, sizeof header) == 0);
    assert(FS_GetPosition(&child) == 0);
    assert(FS_CloseFile(&child));
    free(segment);
}

static void check_archive(int argc, char **argv) {
    assert(argc == 3);
    u32 oam[10] = {0};
    MIi_CpuClearFast(0x200, oam, 9 * sizeof(u32));
    for (unsigned i = 0; i < 9; ++i) {
        assert(oam[i] == 0x200);
    }
    assert(oam[9] == 0);

    FILE *source = fopen(argv[2], "rb");
    assert(source);
    assert(fseek(source, 0, SEEK_END) == 0);
    long length = ftell(source);
    assert(length == 929852);
    assert(fseek(source, 0, SEEK_SET) == 0);
    u8 *reference = malloc(length);
    u8 *buffer = malloc(length);
    assert(reference && buffer && (uintptr_t)buffer > UINT32_MAX);
    assert(fread(reference, 1, length, source) == (size_t)length);
    assert(fclose(source) == 0);

    assert(HG_CartridgeInitialize(argv[1], (void *)HW_ROM_HEADER_BUF));
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
    SIM_pxiInit();
    assert(HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL));
    assert(HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL));
    OS_Init();
    FS_Init(FS_DMA_NOT_USE);

    PlatinumWfcArchive archive;
    assert(PlatinumWfcArchive_Mount(&archive));
    assert(archive.length == length);
    assert(!PlatinumWfcArchive_Mount(&archive));
    PlatinumWfcArchive duplicate;
    assert(!PlatinumWfcArchive_Mount(&duplicate));
    assert(FS_ChangeDir("dwc:/"));
    CompareFiles(&archive.fs, reference, length, buffer);
    PlatinumWfcArchive_Unmount(&archive);
    assert(!FS_FindArchive("dwc", 3));

    void *heap = aligned_alloc(32, 0x40000);
    assert(heap && (uintptr_t)heap > UINT32_MAX);
    u32 first_file = ReadLE32(reference + ReadLE32(reference + 8));
    u32 decoded_size = ReadLE32(reference + first_file) >> 8;
    u8 *decoded = malloc(decoded_size);
    assert(decoded);
    MI_UncompressLZ8(reference + first_file, decoded);
    for (unsigned cycle = 0; cycle < 2; ++cycle) {
        WifiSetupHeap_Init(heap);
        WifiSetupArchive_Load();
        FSArchive *fs = FS_FindArchive("dwc", 3);
        assert(fs && FS_IsArchiveTableLoaded(fs));
        assert((uintptr_t)fs->load_mem > UINT32_MAX);
        CompareFiles(fs, reference, length, buffer);
        CheckDownloadSegment();
        for (unsigned i = 0; i < 48; ++i) {
            u32 size;
            void *data = WifiSetupFile_Load("char/eb2Ap.nsc.l", &size, 4);
            assert(data && size == decoded_size);
            assert(memcmp(decoded, data, size) == 0);
            WifiSetupFile_Free(data);
        }
        WifiSetupArchive_Unload();
        assert(!FS_FindArchive("dwc", 3));
        WifiSetupHeap_Destroy();
    }
    FSFile file;
    FS_InitFile(&file);
    assert(FS_OpenFile(&file, "dwc/utility.bin"));
    assert(FS_CloseFile(&file));

    CARD_WaitRomAsync();
    HG_CartridgeShutdown();
    free(decoded);
    free(heap);
    free(buffer);
    free(reference);
    puts("PASS Wi-Fi setup cartridge archive: 394 files read with ROM and cached tables");
}
#endif
#endif

int main(int argc, char **argv)
{
#ifdef _WIN32
    check_native_soc();
#elif defined(HG_USE_ORIGINAL_WM)
    assert(argc == 2);
    if (!strcmp(argv[1], "wm_data_sharing")) check_wm_data_sharing();
    else if (!strcmp(argv[1], "arm7_wm_ack")) check_arm7_wm_ack();
    else return 2;
#else
    assert(argc >= 2);
    if (!strcmp(argv[1], "wfc_archive")) check_archive(argc - 1, argv + 1);
    else if (!strcmp(argv[1], "native_soc")) check_native_soc();
    else if (!strcmp(argv[1], "wfc_wds")) check_wfc_wds();
    else if (!strcmp(argv[1], "wfc_state")) check_wfc_state();
    else return 2;
#endif
    return 0;
}
