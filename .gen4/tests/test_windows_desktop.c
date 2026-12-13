#include <assert.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <ntr_host.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static atomic_uint pcm_frames;
int HG_NetStart(void);
void HG_NetStop(void);
int HG_NetIsStarted(void);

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

int main(void)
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
