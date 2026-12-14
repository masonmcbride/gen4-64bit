/* Run one independent Win32 check per invocation. Never open a player profile. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <assert.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ntr_host.h>
#include <ntr_process.h>
#include "native_network.h"
#include "overlay_native.h"
#include "g2.h"

static void check_process(void) {
  uint32_t size = 0;
  assert(HG_GetExecutablePath(NULL, &size) == -1 && size > 1);
  char *path = malloc(size);
  assert(path);
  uint32_t short_size = 1;
  assert(HG_GetExecutablePath(path, &short_size) == -1 && short_size == size);
  assert(HG_GetExecutablePath(path, &size) == 0 &&
         strstr(path, "test_windows_heartgold.exe"));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "first", 1) == 0);
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 0) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "first"));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 1) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "second"));
  assert(HG_UnsetEnv("GEN4_PROCESS_TEST") == 0 && !getenv("GEN4_PROCESS_TEST"));
  free(path);
  puts("Win32 process path sizing and reset environment protocol: PASS");
}

/* Exercise the shared WinSock transport through the original SOC handle ABI. */

static void check_soc_transport(void)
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
}

/* Disposable save only. Verify the reference flash and preservation contract.
 */
int HG_BackupSync(void);
static void check_backup(int argc, char **argv) {
  assert(argc == 2);
  char path[4096];
  snprintf(path, sizeof path, "%s/backup-%lu.tmp", argv[1],
           GetCurrentProcessId());
  /* CREATE_NEW inside HG_BackupOpen prevents replacing an existing file. */
  assert(GetFileAttributesA(path) == INVALID_FILE_ATTRIBUTES);
  assert(HG_BackupOpen(path, 8192));
  assert(HG_BackupSize() == 8192);
  unsigned char bytes[8], input[8];
  memset(input, 0x5a, sizeof input);
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0xff);
  assert(!HG_BackupRead(8191, bytes, 2));
  assert(!HG_BackupErase(8191, 2));
  assert(HG_BackupWrite(8184, input, 8, 0));
  assert(HG_BackupVerify(8184, input, 8));
  HANDLE competing =
      CreateFileA(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                  OPEN_EXISTING, 0, NULL);
  assert(competing == INVALID_HANDLE_VALUE &&
         GetLastError() == ERROR_SHARING_VIOLATION);
  memset(input, 0xf0, 8);
  assert(HG_BackupWrite(8184, input, 8, 1));
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0x50);
  assert(HG_BackupSync());
  HG_BackupClose();
  assert(!HG_BackupOpen(path, 4096)); /* Wrong size cannot truncate the save. */
  assert(HG_BackupOpen(path, 8192));
  assert(HG_BackupRead(8184, input, 8));
  assert(!memcmp(bytes, input, 8));
  assert(HG_BackupErase(8184, 8));
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0xff);
  HG_BackupClose();
  assert(DeleteFileA(path));
  puts("Win32 backup: preservation, exclusive writer, boundaries, "
       "program/erase and persistence PASS");
}

/* Exercise the cartridge transport with a disposable synthetic NitroFS header. */

static void put32(uint8_t *bytes, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        bytes[i] = (uint8_t)(value >> (8 * i));
}

static void write_fixture(const char *path, const void *bytes, size_t count)
{
    FILE *file = fopen(path, "wb");
    assert(file);
    assert(fwrite(bytes, 1, count, file) == count);
    assert(fclose(file) == 0);
}

static void check_cartridge(int argc, char **argv)
{
    char path[MAX_PATH];
    assert(argc == 2 && GetTempFileNameA(argv[1], "ntr", 0, path));
    uint8_t image[16384] = {0};
    put32(image + 0x40, 0x200);
    put32(image + 0x48, 0x2000);
    put32(image + 0x50, 0x3000);
#ifdef HG_CARTRIDGE_PLATINUM
    memcpy(image + 12, "CPUE01", 6);
    put32(image + 0x44, 7092);
    put32(image + 0x4c, 3696);
    put32(image + 0x54, 3904);
#else
    memcpy(image + 12, "ADAJ01", 6);
    put32(image + 0x44, 2902);
    put32(image + 0x4c, 3072);
#endif
    put32(image + 0x15c, 12345);
    uint8_t header[0x160];
    memset(header, 0xa5, sizeof header);
    write_fixture(path, image, 1);
    assert(!HG_CartridgeInitialize(path, header));
    for (size_t i = 0; i < sizeof header; ++i)
        assert(header[i] == 0xa5);

    put32(image + 0x2000, 9);
    put32(image + 0x2004, 8);
    write_fixture(path, image, sizeof image);
    assert(!HG_CartridgeInitialize(path, header));
    put32(image + 0x2004, 10);
    write_fixture(path, image, sizeof image);
    assert(HG_CartridgeInitialize(path, header));
    assert(!HG_CartridgeInitialize(path, header));
    assert(memcmp(header, image, sizeof header) == 0);
    assert(HG_CartridgeIdentity() == (12345 ^ sizeof image));
    HG_CartridgeTransfer(0x2000, header, sizeof header);
    assert(memcmp(header, image + 0x2000, sizeof header) == 0);
    HG_CartridgeShutdown();
    assert(DeleteFileA(path));
    puts("Windows cartridge header, malformed extent rejection and readback passed");
}

static void resident(void) {}
static void check_overlay(int argc, char **argv) {
  assert(argc == 3);
  unsigned arena, state = 99, initial = 7;
  const void *entries[] = {resident};
  HG_OverlayData data = {&state, &initial, sizeof state};
  HG_OverlayImage *a =
      HG_RegisterResidentOverlay(&arena, entries, 1, &data, 1, NULL, NULL);
  assert(a && HG_BindOverlayID(39, a) && HG_LoadOverlayImage(a));
  assert(state == 7 && HG_StartOverlayImage(a));
  uint64_t generation = HG_OverlayGeneration(a);
  assert(HG_AcquireOverlayEntry(a, generation, &arena, resident));
  assert(!HG_UnloadOverlayImage(a) && errno == EBUSY);
  HG_ReleaseOverlayEntry(a);
  assert(HG_UnloadOverlayImage(a));
  state = 88;
  assert(HG_LoadOverlayImage(a) && state == 7 && HG_StartOverlayImage(a));
  assert(!HG_AcquireOverlayEntry(a, generation, &arena, resident));
  assert(HG_UnloadOverlayImage(a) && HG_ReleaseOverlayImage(a));
  HMODULE library = LoadLibraryA(argv[1]);
  assert(library);
  int *initialized = (void *)GetProcAddress(library, "overlay_initialized");
  int *bss = (void *)GetProcAddress(library, "overlay_bss");
  int (*callback)(void) = (void *)GetProcAddress(library, "overlay_callback");
  assert(initialized && bss && callback && *bss == 0);
  HG_OverlayImage *image = HG_InspectOverlayImage(initialized);
  assert(image);
  assert(!HG_InspectOverlayImage(initialized) && errno == EEXIST);
  for (int cycle = 0; cycle < 4; ++cycle) {
    assert(HG_LoadOverlayImage(image));
    assert(*initialized == 0x12345678 && *bss == 0);
    assert(HG_StartOverlayImage(image) && *bss == 1 &&
           callback() == 0x12345679);
    *initialized = 23;
    *bss = 17;
    assert(HG_UnloadOverlayImage(image));
  }
  assert(HG_ReleaseOverlayImage(image));
  assert(FreeLibrary(library));
  library = LoadLibraryA(argv[2]);
  assert(library);
  initialized = (void *)GetProcAddress(library, "overlay_initialized");
  assert(initialized && !HG_InspectOverlayImage(initialized) &&
         errno == ENOTSUP);
  assert(FreeLibrary(library));
  puts("Windows resident and PE overlay state, constructors, ownership, "
       "generations: PASS");
}

static atomic_uint pcm_frames;

static void render(int16_t *samples, size_t frames)
{
    assert(frames > 0);
    memset(samples, 0, frames * 2 * sizeof *samples);
    atomic_fetch_add(&pcm_frames, (unsigned)frames);
}

static BOOL CALLBACK find_desktop(HWND window, LPARAM result)
{
    wchar_t name[32];
    if (GetClassNameW(window, name, sizeof name / sizeof *name) &&
        wcscmp(name, L"Gen4NativeDesktop") == 0) {
        *(HWND *)result = window;
        return FALSE;
    }
    return TRUE;
}

static void check_desktop(void)
{
    assert(!HG_NetIsStarted());
    assert(HG_NetStart() == 0);
    assert(HG_NetStart() == 0 && HG_NetIsStarted());
    HG_NetStop();
    assert(!HG_NetIsStarted());

    static uint8_t pixels[256 * 384 * 4];
    for (unsigned i = 0; i < sizeof pixels; i += 4) {
        pixels[i + (i < sizeof pixels / 2 ? 0 : 2)] = 255;
        pixels[i + 3] = 255;
    }
    assert(HG_RuntimeInitialize(render));
    assert(HG_RuntimeActive());
    HWND window = NULL;
    EnumThreadWindows(GetCurrentThreadId(), find_desktop, (LPARAM)&window);
    assert(window);
    uint16_t x, y;
    int touch;
    // A tap completed between two DS input polls must still reach the SDK.
    assert(PostMessageW(window, WM_KEYDOWN, 'Z', 0));
    assert(PostMessageW(window, WM_KEYUP, 'Z', 0));
    assert(HG_RuntimePollInput(&x, &y, &touch) == 1);
    assert(HG_RuntimePollInput(&x, &y, &touch) == 0);

    for (unsigned i = 0; i < 6; ++i)
        HG_RuntimePresent(pixels);
    uint64_t start = HG_GetTicks64();
    unsigned first = atomic_load(&pcm_frames);
    while (HG_GetTicks64() - start < 1000)
        HG_RuntimePresent(pixels);
    uint64_t elapsed = HG_GetTicks64() - start;
    uint64_t rate = (atomic_load(&pcm_frames) - first) * 1000ull / elapsed;
    printf("Windows stereo PCM rate: %llu frames/s\n", (unsigned long long)rate);
    assert(rate >= 42000 && rate <= 46200);
    HG_RuntimeShutdown();
    assert(!HG_RuntimeActive());
    puts("Windows desktop presentation, keyboard taps, independent PCM clock and WinSock startup passed");
}

/* The Silicon scanline ABI uses bottom-up layers and top-down composition. */

static uint8_t layers[18][384][256][4];
static uint8_t scene[384][512][4];

static void set_pixel(unsigned layer, unsigned x, unsigned y, uint8_t r, uint8_t g, uint8_t b, uint8_t a)
{
    uint8_t pixel[] = {r, g, b, a};
    memcpy(layers[layer][383 - y][x], pixel, sizeof(pixel));
}

static void expect(const uint8_t *output, size_t width, size_t x, size_t y, uint8_t r, uint8_t g, uint8_t b)
{
    const uint8_t *pixel = output + (y * width + x) * 4;
    if (pixel[0] != r || pixel[1] != g || pixel[2] != b || pixel[3] != 255) {
        fprintf(stderr, "Pixel %zu,%zu: expected %u,%u,%u,255, got %u,%u,%u,%u\n",
                x, y, r, g, b, pixel[0], pixel[1], pixel[2], pixel[3]);
        assert(0);
    }
}

static void check_vulkan_g2(void)
{
    const uint8_t *inputs[18];
    for (unsigned i = 0; i < 18; ++i)
        inputs[i] = &layers[i][0][0][0];
    HGVulkanG2 *gpu = HG_VulkanG2Create(1);
    assert(gpu);
    assert(!HG_VulkanG2End(gpu, NULL, 0));
    HG_G2Scanline *lines = HG_VulkanG2Begin(gpu, inputs);
    assert(lines && !HG_VulkanG2Begin(gpu, inputs));
    for (unsigned y = 0; y < 192; ++y) {
        lines[y] = (HG_G2Scanline){0};
        lines[y].power = y == 1 ? 0 : 1 << 15;
        lines[y].engine[0].display = lines[y].engine[1].display = 1 << 16;
        lines[y].engine[0].backdrop = 31 << 10;
        lines[y].engine[1].backdrop = 31 << 5;
    }
    set_pixel(0, 3, 0, 255, 0, 0, 255);
    set_pixel(1, 3, 0, 0, 0, 255, 255);
    set_pixel(0, 4, 0, 255, 0, 0, 255);
    set_pixel(8, 4, 0, 0, 255, 0, 254);
    lines[0].engine[0].blend = 1 << 8;
    lines[0].engine[0].alpha = 8 | (8 << 8);

    lines[2].engine[0].display |= 1 << 13;
    lines[2].engine[0].win0v = 0x0203;
    lines[2].engine[0].win0h = 0xf020;
    lines[2].engine[0].winin = 1;
    for (unsigned x = 0; x < 256; ++x)
        set_pixel(0, x, 2, 255, 0, 0, 255);

    lines[3].engine[0].display |= 1 << 7;
    lines[3].engine[0].brightness = (2 << 14) | 8;
    const uint8_t *output = HG_VulkanG2End(gpu, NULL, 0);
    assert(output);
    expect(output, 256, 3, 0, 255, 0, 0);
    expect(output, 256, 4, 0, 127, 127, 0);
    expect(output, 256, 3, 1, 0, 255, 0);
    expect(output, 256, 3, 193, 0, 0, 255);
    expect(output, 256, 10, 2, 255, 0, 0);
    expect(output, 256, 50, 2, 0, 0, 255);
    expect(output, 256, 250, 2, 255, 0, 0);
    expect(output, 256, 3, 3, 127, 127, 127);
    HG_VulkanG2Destroy(gpu);

    gpu = HG_VulkanG2Create(2);
    assert(gpu);
    lines = HG_VulkanG2Begin(gpu, inputs);
    assert(lines);
    for (unsigned y = 0; y < 192; ++y) {
        lines[y] = (HG_G2Scanline){0};
        lines[y].power = 1 << 15;
        lines[y].engine[0].display = (1 << 16) | (1 << 8) | 8;
        lines[y].engine[0].backdrop = 31 << 10;
        lines[y].engine[0].scroll = 255;
    }
    scene[0][510][0] = 255;
    scene[0][510][3] = 255;
    scene[0][511][1] = 255;
    scene[0][511][3] = 255;
    output = HG_VulkanG2End(gpu, &scene[0][0][0], 2);
    assert(output);
    expect(output, 512, 0, 0, 255, 0, 0);
    expect(output, 512, 1, 0, 0, 255, 0);
    expect(output, 512, 2, 0, 0, 0, 255);
    HG_VulkanG2Destroy(gpu);
    puts("Vulkan DS composition passed");
}

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    else if (!strcmp(argv[1], "process")) check_process();
    else if (!strcmp(argv[1], "soc_transport")) check_soc_transport();
    else if (!strcmp(argv[1], "backup")) check_backup(argc - 1, argv + 1);
    else if (!strcmp(argv[1], "cartridge")) check_cartridge(argc - 1, argv + 1);
    else if (!strcmp(argv[1], "overlay")) check_overlay(argc - 1, argv + 1);
    else if (!strcmp(argv[1], "desktop")) check_desktop();
    else if (!strcmp(argv[1], "vulkan_g2")) check_vulkan_g2();
    else return 2;
    return 0;
}
