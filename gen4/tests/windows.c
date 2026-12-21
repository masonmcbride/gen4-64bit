/* Run one independent Win32 check per invocation. Never open a player profile. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <assert.h>
#include <errno.h>
#include <process.h>
#include <wchar.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ntr_host.h>
#include "../common/runtime/desktop.h"
#include "native_network.h"
#include "graphics_memory.h"

#ifdef HG_CARTRIDGE_PLATINUM
#define TEST_EXECUTABLE "test_windows_platinum.exe"
#else
#define TEST_EXECUTABLE "test_windows_heartgold.exe"
#endif

/* _wexecv exits the first child. Only its replacement can signal success. */
static int restart_probe(const char *event) {
  const wchar_t *original = _wgetenv(L"GEN4_TEST_COMMAND");
  if (!original) {
    assert(!_wputenv_s(L"GEN4_TEST_COMMAND", GetCommandLineW()));
    HG_RestartProcess();
    return 1;
  }
  assert(!wcscmp(original, GetCommandLineW()));
  HANDLE ready = OpenEventA(EVENT_MODIFY_STATE, FALSE, event);
  assert(ready && SetEvent(ready) && CloseHandle(ready));
  return 0;
}

static void check_restart(void) {
  wchar_t event[64], module[32768];
  assert(swprintf(event, 64, L"Gen4Restart%lu", GetCurrentProcessId()) > 0);
  DWORD count = GetModuleFileNameW(NULL, module, 32768);
  assert(count && count < 32768);
  HANDLE ready = CreateEventW(NULL, FALSE, FALSE, event);
  assert(ready && HG_UnsetEnv("GEN4_TEST_COMMAND") == 0);
  assert(_wspawnl(_P_WAIT, module, L"\"Gen 4\"", L"restart", event,
                  L"\"slot 1\" \"\" \"KELS \U0001f319\"", NULL) == 0);
  assert(WaitForSingleObject(ready, 10000) == WAIT_OBJECT_0);
  assert(CloseHandle(ready));
}

static void check_process(void) {
  check_restart();
  uint32_t size = 0;
  assert(HG_GetExecutablePath(NULL, &size) == -1 && size > 1);
  char *path = malloc(size);
  assert(path);
  uint32_t short_size = 1;
  assert(HG_GetExecutablePath(path, &short_size) == -1 && short_size == size);
  assert(HG_GetExecutablePath(path, &size) == 0 &&
         strstr(path, TEST_EXECUTABLE));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "first", 1) == 0);
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 0) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "first"));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 1) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "second"));
  assert(HG_UnsetEnv("GEN4_PROCESS_TEST") == 0 && !getenv("GEN4_PROCESS_TEST"));
  free(path);

  uint16_t name[8];
  char encoded[8];
  assert(HG_HostUtf8ToNfc("e\xcc\x81\xf0\x9f\x8c\x99", name, 8) == 3);
  assert(name[0] == 0xe9 && name[1] == 0xd83c && name[2] == 0xdf19 && name[3] == 0);
  assert(HG_HostUtf16ToUtf8(name, 3, encoded, 7) == 6);
  assert(!strcmp(encoded, "\xc3\xa9\xf0\x9f\x8c\x99"));
  assert(HG_HostUtf16ToUtf8(name, 3, encoded, 6) == -1);
  assert(HG_HostUtf16ToUtf8(name, 2, encoded, sizeof(encoded)) == -1);
  assert(HG_HostUtf8ToNfc("\xc0\x80", name, 8) == -1);
  assert(HG_HostUtf8ToNfc("a", name, 0) == -1);
  puts("Win32 process path sizing and reset environment protocol: PASS");
}

void check_soc_transport(void);

void check_flash(const char *path);
static void check_backup(int argc, char **argv) {
  assert(argc == 2);
  char path[4096];
  snprintf(path, sizeof path, "%s/backup-%lu.tmp", argv[1],
           GetCurrentProcessId());
  /* CREATE_NEW inside HG_BackupOpen prevents replacing an existing file. */
  assert(GetFileAttributesA(path) == INVALID_FILE_ATTRIBUTES);
  check_flash(path);
  assert(DeleteFileA(path));
  puts("Win32 backup: preservation, exclusive writer, boundaries, "
       "program/erase and persistence PASS");
}

int check_cartridge(const char *dir);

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
    wchar_t title[64], expected[64];
    HINSTANCE instance = GetModuleHandleW(NULL);
    assert(LoadStringW(instance, 1, expected, ARRAYSIZE(expected)));
    assert(GetWindowTextW(window, title, ARRAYSIZE(title)) && !wcscmp(title, expected));
    HICON icon = LoadIconW(instance, MAKEINTRESOURCEW(1));
    assert(icon && (HICON)GetClassLongPtrW(window, GCLP_HICON) == icon);
    // The GPU resolves complete sample blocks into the desktop viewport.
    assert(HG_RuntimeDisplayScale(1) == 1);
    assert(HG_RuntimeDisplayScale(2) == 2);
    RECT client;
    assert(GetClientRect(window, &client));
    if (client.right == 512 && client.bottom == 768)
        assert(HG_RuntimeDisplayScale(16) == 2);
    for (unsigned scale = 1; scale <= 16; ++scale) {
        unsigned display = HG_RuntimeDisplayScale(scale);
        assert(display && display <= scale && scale % display == 0);
    }
    uint16_t x, y;
    int touch;
    // A tap completed between two DS input polls must still reach the SDK.
    const struct { WPARAM key; uint16_t mask; } taps[] = {
        {'Z', 1}, {'X', 2}, {'S', 1024}, {'A', 2048}, {'E', 256}, {'Q', 512},
        {VK_TAB, 4}, {VK_RETURN, 8}, {VK_RIGHT, 16}, {VK_LEFT, 32}, {VK_UP, 64}, {VK_DOWN, 128}
    };
    for (size_t i = 0; i < sizeof(taps) / sizeof(*taps); ++i) {
        assert(PostMessageW(window, WM_KEYDOWN, taps[i].key, 0));
        assert(PostMessageW(window, WM_KEYUP, taps[i].key, 0));
        assert(HG_RuntimePollInput(&x, &y, &touch) == taps[i].mask);
        assert(HG_RuntimePollInput(&x, &y, &touch) == 0);
    }

    // Last physical direction wins across both axes. Repeats and releases
    // of older keys must not steal it, and other buttons stay independent.
    const struct { UINT message; WPARAM key; uint16_t expected; } turns[] = {
        {WM_KEYDOWN, 'X', 2}, {WM_KEYDOWN, VK_LEFT, 34},
        {WM_KEYDOWN, VK_RIGHT, 18}, {WM_KEYDOWN, VK_LEFT, 18},
        {WM_KEYDOWN, VK_UP, 66}, {WM_KEYDOWN, VK_DOWN, 130},
        {WM_KEYUP, VK_RIGHT, 130}, {WM_KEYUP, VK_DOWN, 66},
        {WM_KEYDOWN, VK_LEFT, 66}, {WM_KEYUP, VK_LEFT, 66},
        {WM_KEYDOWN, VK_LEFT, 34}, {WM_KEYUP, VK_LEFT, 66},
        {WM_KEYUP, 'X', 64},
    };
    for (size_t i = 0; i < ARRAYSIZE(turns); ++i) {
        assert(PostMessageW(window, turns[i].message, turns[i].key, 0));
        assert(HG_RuntimePollInput(&x, &y, &touch) == turns[i].expected);
        assert(HG_RuntimePollInput(&x, &y, &touch) == turns[i].expected);
    }
    assert(PostMessageW(window, WM_KEYDOWN, VK_LEFT, 0));
    assert(PostMessageW(window, WM_KEYUP, VK_LEFT, 0));
    assert(HG_RuntimePollInput(&x, &y, &touch) == 32);
    assert(HG_RuntimePollInput(&x, &y, &touch) == 64);
    assert(PostMessageW(window, WM_KEYDOWN, VK_RIGHT, 0));
    assert(PostMessageW(window, WM_KILLFOCUS, 0, 0));
    assert(HG_RuntimePollInput(&x, &y, &touch) == 0);
    assert(PostMessageW(window, WM_KEYDOWN, VK_UP, 1L << 30));
    assert(HG_RuntimePollInput(&x, &y, &touch) == 0);

    for (unsigned i = 0; i < 6; ++i)
        HG_RuntimePresent(pixels);
    // Resizing can request a background erase between frames.
    HDC dc = GetDC(window);
    assert(dc && SendMessageW(window, WM_ERASEBKGND, (WPARAM)dc, 0) == 1);
    assert(ReleaseDC(window, dc));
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
    if (argc >= 3 && !strcmp(argv[1], "restart")) return restart_probe(argv[2]);
    else if (!strcmp(argv[1], "process")) check_process();
    else if (!strcmp(argv[1], "soc_transport")) check_soc_transport();
    else if (!strcmp(argv[1], "backup")) check_backup(argc - 1, argv + 1);
    else if (argc == 3 && !strcmp(argv[1], "cartridge")) return check_cartridge(argv[2]);
    else if (!strcmp(argv[1], "desktop")) check_desktop();
    else if (!strcmp(argv[1], "vulkan_g2")) check_vulkan_g2();
    else return 2;
    return 0;
}
