/* Win32 presentation, text, input and audio services.
 * HG_RuntimePresent displays an already-composed frame. DS rendering remains
 * the graphics backend's responsibility. SPDX-License-Identifier: MIT */
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#if __has_include(<gen4_wasapi.h>)
#include <gen4_wasapi.h>
#include <display.h>
#else
#include <windows.h>
#include <windowsx.h>
#include <audioclient.h>
#include <mmdeviceapi.h>
#include <avrt.h>
#include <xinput.h>
#endif
#include <ntr_host.h>
#include "../desktop.h"
#include "../image_file.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { SCREEN_WIDTH = 256, SCREEN_HEIGHT = 192, STACK_HEIGHT = 384 };
enum { SAMPLE_RATE = 44100, AUDIO_BUFFER_100NS = 350000 };
static const wchar_t window_class[] = L"Gen4NativeDesktop";
static HWND window;
static HINSTANCE instance;
static HANDLE audio_ready, audio_stop, audio_initialized;
static int audio_started;
static HG_Thread *audio_worker;
static HG_Thread *display_worker;
static HANDLE display_slot, display_stop;
static HMODULE compositor;
static HRESULT (WINAPI *flush_desktop)(void);
static HG_PCMRender render_pcm;
static uint32_t *pixels;
static unsigned bitmap_scale;
static uint16_t buttons, pressed, touch_x, touch_y;
// Keep physical key order so releasing a turn resumes the previous direction.
enum { DIRECTION_MASK = 0xF0 };
static uint16_t directions[4];
static int touching, active, closed;
static uint64_t next_frame;
static unsigned frame_fraction;
static int trace_timing;
static int muted;
static int presented, painted;
static DWORD trace_press_time;
static unsigned trace_frames, trace_late, trace_paint_ms, trace_copy_ms, trace_work_ms;
static uint64_t trace_start, trace_previous_frame;
static volatile LONG trace_pcm_frames, trace_audio_empty, trace_refreshes;
static unsigned trace_presents;

static void trace_interval(uint64_t now)
{
    fprintf(stderr, "Win32 timing: frames=%u elapsed_ms=%llu late=%u work_ms=%u copy_ms=%u paint_ms=%u pcm_frames=%ld empty=%ld refreshes=%ld presents=%u\n",
            trace_frames, (unsigned long long)(now - trace_start), trace_late,
            trace_work_ms, trace_copy_ms, trace_paint_ms,
            InterlockedExchange(&trace_pcm_frames, 0), InterlockedExchange(&trace_audio_empty, 0),
            InterlockedExchange(&trace_refreshes, 0), trace_presents);
    trace_presents = 0;
    trace_frames = trace_late = trace_work_ms = trace_copy_ms = trace_paint_ms = 0;
    trace_start = now;
}

// DWM provides the actual display cadence, including refresh-rate changes.
// Never block the game thread on a compositor flush. An auto-reset event
// retains at most one opportunity to submit the latest completed frame.
static int display_clock(void *unused)
{
    (void)unused;
    uint64_t start = HG_GetTicks64();
    unsigned ticks = 0;
    while (WaitForSingleObject(display_stop, 0) == WAIT_TIMEOUT) {
        if (FAILED(flush_desktop())) break;
        if (trace_timing) InterlockedIncrement(&trace_refreshes);
        SetEvent(display_slot);
        // A disabled compositor can return immediately. Avoid a busy loop.
        if (++ticks == 16) {
            uint64_t now = HG_GetTicks64();
            if (now - start < 8) break;
            start = now;
            ticks = 0;
        }
    }
    SetEvent(display_stop);
    SetEvent(display_slot);
    return 0;
}

static void start_display_clock(void)
{
    compositor = LoadLibraryExW(L"dwmapi.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!compositor) return;
    flush_desktop = (HRESULT (WINAPI *)(void))GetProcAddress(compositor, "DwmFlush");
    if (!flush_desktop) return;
    display_slot = CreateEventW(NULL, FALSE, TRUE, NULL);
    display_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (display_slot && display_stop)
        display_worker = HG_CreateThread(display_clock, "Display refresh", NULL);
}

static HMODULE xinput;
static DWORD (WINAPI *controller_state)(DWORD, XINPUT_STATE *);

static void load_controller(void)
{
    const wchar_t *libraries[] = { L"xinput1_4.dll", L"xinput1_3.dll", L"xinput9_1_0.dll" };
    for (size_t i = 0; i < sizeof(libraries) / sizeof(*libraries); ++i) {
        HMODULE module = LoadLibraryExW(libraries[i], NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (!module) continue;
        controller_state = (DWORD (WINAPI *)(DWORD, XINPUT_STATE *))GetProcAddress(module, "XInputGetState");
        if (controller_state) {
            xinput = module;
            return;
        }
        FreeLibrary(module);
    }
}

static uint16_t key_button(WPARAM key)
{
    static const uint16_t keys[HG_BUTTON_COUNT] = {
        'Z', 'X', VK_TAB, VK_RETURN, VK_RIGHT, VK_LEFT, VK_UP, VK_DOWN, 'E', 'Q', 'S', 'A'
    };
    return HG_KeyMask(key, keys);
}

static uint16_t controller_buttons(void)
{
    static const WORD keys[HG_BUTTON_COUNT] = {
        XINPUT_GAMEPAD_A, XINPUT_GAMEPAD_B, XINPUT_GAMEPAD_BACK, XINPUT_GAMEPAD_START,
        XINPUT_GAMEPAD_DPAD_RIGHT, XINPUT_GAMEPAD_DPAD_LEFT, XINPUT_GAMEPAD_DPAD_UP, XINPUT_GAMEPAD_DPAD_DOWN,
        XINPUT_GAMEPAD_RIGHT_SHOULDER, XINPUT_GAMEPAD_LEFT_SHOULDER, XINPUT_GAMEPAD_Y, XINPUT_GAMEPAD_X
    };
    if (!controller_state || GetForegroundWindow() != window) return 0;
    for (DWORD i = 0; i < XUSER_MAX_COUNT; ++i) {
        XINPUT_STATE state;
        if (controller_state(i, &state) != ERROR_SUCCESS) continue;
        uint16_t bits = HG_StickMask(state.Gamepad.sThumbLX / 32768.f, state.Gamepad.sThumbLY / 32768.f);
        for (unsigned j = 0; j < HG_BUTTON_COUNT; ++j)
            if (state.Gamepad.wButtons & keys[j]) bits |= 1u << j;
        return bits;
    }
    return 0;
}

static RECT screen_rect(HWND owner)
{
    RECT client;
    GetClientRect(owner, &client);
    LONG width = client.right, height = client.bottom;
    if ((int64_t)width * STACK_HEIGHT > (int64_t)height * SCREEN_WIDTH)
        width = height * SCREEN_WIDTH / STACK_HEIGHT;
    else
        height = width * STACK_HEIGHT / SCREEN_WIDTH;
    LONG left = (client.right - width) / 2, top = (client.bottom - height) / 2;
    return (RECT){left, top, left + width, top + height};
}

unsigned HG_RuntimeDisplayScale(unsigned renderScale)
{
    if (!active || renderScale <= 2) return renderScale;
    RECT rect = screen_rect(window);
    unsigned width = (unsigned)(rect.right - rect.left);
    // Use complete sample blocks. Keep at least two samples per DS pixel
    // for the display, even when the window is temporarily minimized.
    for (unsigned scale = 2; scale < renderScale; ++scale)
        if (scale * SCREEN_WIDTH >= width && renderScale % scale == 0)
            return scale;
    return renderScale;
}

static void update_touch(HWND owner, LPARAM point)
{
    RECT rect = screen_rect(owner);
    LONG x = GET_X_LPARAM(point), y = GET_Y_LPARAM(point);
    touching = 0;
    if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom)
        return;
    LONG screen_y = (y - rect.top) * STACK_HEIGHT / (rect.bottom - rect.top);
    if (screen_y < SCREEN_HEIGHT)
        return;
    touch_x = (uint16_t)((x - rect.left) * SCREEN_WIDTH / (rect.right - rect.left));
    touch_y = (uint16_t)(screen_y - SCREEN_HEIGHT);
    touching = 1;
}

static LRESULT CALLBACK window_proc(HWND owner, UINT message, WPARAM param, LPARAM data)
{
    switch (message) {
    case WM_KEYDOWN: {
        uint16_t key = key_button(param);
        if (!key || (buttons & key) || (data & (1L << 30)))
            return 0;
        if (trace_timing)
            trace_press_time = (DWORD)GetMessageTime();
        if (key & DIRECTION_MASK) {
            memmove(directions + 1, directions, 3 * sizeof(*directions));
            directions[0] = key;
            pressed &= ~DIRECTION_MASK;
        }
        pressed |= key;
        buttons |= key;
        return 0;
    }
    case WM_KEYUP: {
        uint16_t key = key_button(param);
        buttons &= ~key;
        if (key & DIRECTION_MASK) {
            for (size_t i = 0; i < ARRAYSIZE(directions); ++i) {
                if (directions[i] != key) continue;
                memmove(directions + i, directions + i + 1, (ARRAYSIZE(directions) - i - 1) * sizeof(*directions));
                directions[ARRAYSIZE(directions) - 1] = 0;
                break;
            }
        }
        return 0;
    }
    case WM_KILLFOCUS:
        buttons = pressed = 0;
        memset(directions, 0, sizeof directions);
        touching = 0;
        return 0;
    case WM_LBUTTONDOWN:
        SetCapture(owner);
        update_touch(owner, data);
        return 0;
    case WM_MOUSEMOVE:
        if (param & MK_LBUTTON)
            update_touch(owner, data);
        return 0;
    case WM_LBUTTONUP:
        ReleaseCapture();
        touching = 0;
        return 0;
    case WM_CAPTURECHANGED:
        touching = 0;
        return 0;
    case WM_CLOSE:
        closed = 1;
        ShowWindow(owner, SW_HIDE);
        return 0;
    case WM_ERASEBKGND:
        // WM_PAINT covers the whole client, including the letterbox bars.
        return 1;
    case WM_PAINT: {
        PAINTSTRUCT paint;
        HDC dc = BeginPaint(owner, &paint);
        RECT client;
        GetClientRect(owner, &client);
        // Keep the previous frame visible until StretchDIBits replaces it.
        // Clearing the viewport first can expose a black frame between calls.
        RECT rect = pixels ? screen_rect(owner) : (RECT){0};
        const RECT bars[] = {
            {0, 0, client.right, rect.top},
            {0, rect.bottom, client.right, client.bottom},
            {0, rect.top, rect.left, rect.bottom},
            {rect.right, rect.top, client.right, rect.bottom},
        };
        for (size_t i = 0; i < sizeof bars / sizeof *bars; ++i) {
            if (bars[i].left < bars[i].right && bars[i].top < bars[i].bottom)
                FillRect(dc, &bars[i], GetStockObject(BLACK_BRUSH));
        }
        BITMAPINFO bitmap = {0};
        bitmap.bmiHeader.biSize = sizeof bitmap.bmiHeader;
        bitmap.bmiHeader.biWidth = SCREEN_WIDTH * (int)bitmap_scale;
        bitmap.bmiHeader.biHeight = -STACK_HEIGHT * (int)bitmap_scale;
        bitmap.bmiHeader.biPlanes = 1;
        bitmap.bmiHeader.biBitCount = 32;
        bitmap.bmiHeader.biCompression = BI_RGB;
        SetStretchBltMode(dc, COLORONCOLOR);
        if (pixels) {
            int rows = StretchDIBits(dc, rect.left, rect.top, rect.right - rect.left,
                          rect.bottom - rect.top, 0, 0, bitmap.bmiHeader.biWidth, -bitmap.bmiHeader.biHeight,
                          pixels, &bitmap, DIB_RGB_COLORS, SRCCOPY);
            painted = rows != 0 && rows != (int)GDI_ERROR;
        }
        EndPaint(owner, &paint);
        return 0;
    }
    default:
        return DefWindowProcW(owner, message, param, data);
    }
}

static void process_messages(void)
{
    MSG event;
    while (PeekMessageW(&event, NULL, 0, 0, PM_REMOVE)) {
        TranslateMessage(&event);
        DispatchMessageW(&event);
    }
    if (closed)
        exit(0);
}

static HRESULT queue_audio(IAudioRenderClient *output, UINT32 frames)
{
    BYTE *data;
    HRESULT result = IAudioRenderClient_GetBuffer(output, frames, &data);
    if (FAILED(result))
        return result;
    int16_t *samples = (int16_t *)data;
    render_pcm(samples, frames);
    for (size_t i = 0; i < (size_t)frames * 2; ++i)
        samples[i] /= 4;
    result = IAudioRenderClient_ReleaseBuffer(output, frames, muted ? AUDCLNT_BUFFERFLAGS_SILENT : 0);
    if (trace_timing && SUCCEEDED(result))
        InterlockedExchangeAdd(&trace_pcm_frames, (LONG)frames);
    return result;
}

/* WASAPI uses the same interface IDs with or without SDK import libraries. */
static const GUID gen4_CLSID_MMDeviceEnumerator = {0xbcde0395,0xe52f,0x467c,{0x8e,0x3d,0xc4,0x57,0x92,0x91,0x69,0x2e}};
static const GUID gen4_IID_IMMDeviceEnumerator = {0xa95664d2,0x9614,0x4f35,{0xa7,0x46,0xde,0x8d,0xb6,0x36,0x17,0xe6}};
static const GUID gen4_IID_IAudioClient = {0x1cb9ad4c,0xdbfa,0x4c32,{0xb1,0x78,0xc2,0xf5,0x68,0xa7,0x03,0xb2}};
static const GUID gen4_IID_IAudioRenderClient = {0xf294acfc,0x3146,0x4483,{0xa7,0xbf,0xad,0xdc,0xa7,0xc2,0x60,0xe2}};

#define AUDIO_CHECK(call) do { result = (call); if (FAILED(result)) goto done; } while (0)

static int refill_audio(void *unused)
{
    (void)unused;
    IMMDeviceEnumerator *enumerator = NULL;
    IMMDevice *endpoint = NULL;
    IAudioClient *client = NULL;
    IAudioRenderClient *output = NULL;
    HANDLE priority = NULL;
    HRESULT result = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    BOOL com_initialized = SUCCEEDED(result);
    if (!com_initialized)
        goto done;

    AUDIO_CHECK(CoCreateInstance(&gen4_CLSID_MMDeviceEnumerator, NULL, CLSCTX_INPROC_SERVER,
                                  &gen4_IID_IMMDeviceEnumerator, (void **)&enumerator));
    AUDIO_CHECK(IMMDeviceEnumerator_GetDefaultAudioEndpoint(enumerator, eRender, eConsole, &endpoint));
    AUDIO_CHECK(IMMDevice_Activate(endpoint, &gen4_IID_IAudioClient, CLSCTX_INPROC_SERVER, NULL, (void **)&client));
    WAVEFORMATEX format = {.wFormatTag = WAVE_FORMAT_PCM, .nChannels = 2,
                            .nSamplesPerSec = SAMPLE_RATE, .nAvgBytesPerSec = SAMPLE_RATE * 4,
                            .nBlockAlign = 4, .wBitsPerSample = 16};
    AUDIO_CHECK(IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM |
                AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, AUDIO_BUFFER_100NS, 0, &format, NULL));
    AUDIO_CHECK(IAudioClient_SetEventHandle(client, audio_ready));
    AUDIO_CHECK(IAudioClient_GetService(client, &gen4_IID_IAudioRenderClient, (void **)&output));
    UINT32 capacity;
    AUDIO_CHECK(IAudioClient_GetBufferSize(client, &capacity));
    DWORD task = 0;
    priority = AvSetMmThreadCharacteristicsW(L"Audio", &task);
    AUDIO_CHECK(queue_audio(output, capacity));
    AUDIO_CHECK(IAudioClient_Start(client));
    audio_started = 1;
    SetEvent(audio_initialized);

    HANDLE events[] = {audio_stop, audio_ready};
    DWORD ready;
    for (;;) {
        AUDIO_CHECK(CoWaitForMultipleHandles(COWAIT_DISPATCH_CALLS | COWAIT_DISPATCH_WINDOW_MESSAGES,
                                             INFINITE, 2, events, &ready));
        if (ready == 0)
            break;
        UINT32 queued;
        AUDIO_CHECK(IAudioClient_GetCurrentPadding(client, &queued));
        if (trace_timing && !queued)
            InterlockedIncrement(&trace_audio_empty);
        if (queued < capacity)
            AUDIO_CHECK(queue_audio(output, capacity - queued));
    }

done:
    if (FAILED(result))
        fprintf(stderr, "WASAPI audio failed (0x%08lx)\n", (unsigned long)result);
    if (audio_started)
        IAudioClient_Stop(client);
    else
        SetEvent(audio_initialized);
    if (priority) AvRevertMmThreadCharacteristics(priority);
    if (output) IAudioRenderClient_Release(output);
    if (client) IAudioClient_Release(client);
    if (endpoint) IMMDevice_Release(endpoint);
    if (enumerator) IMMDeviceEnumerator_Release(enumerator);
    if (com_initialized) CoUninitialize();
    return SUCCEEDED(result);
}

#undef AUDIO_CHECK

void HG_RuntimeShutdown(void)
{
    if (display_worker) {
        SetEvent(display_stop);
        HG_WaitThread(display_worker, NULL);
        display_worker = NULL;
    }
    if (display_slot) CloseHandle(display_slot);
    if (display_stop) CloseHandle(display_stop);
    display_slot = display_stop = NULL;
    if (compositor) FreeLibrary(compositor);
    compositor = NULL;
    if (active && trace_timing)
        trace_interval(HG_GetTicks64());
    active = 0;
    controller_state = NULL;
    if (xinput) FreeLibrary(xinput);
    xinput = NULL;
    if (audio_worker) {
        SetEvent(audio_stop);
        HG_WaitThread(audio_worker, NULL);
        audio_worker = NULL;
    }
    if (audio_ready) CloseHandle(audio_ready);
    if (audio_stop) CloseHandle(audio_stop);
    if (audio_initialized) CloseHandle(audio_initialized);
    audio_ready = audio_stop = audio_initialized = NULL;
    audio_started = 0;
    if (window) DestroyWindow(window);
    window = NULL;
    if (instance) UnregisterClassW(window_class, instance);
    instance = NULL;
    free(pixels);
    pixels = NULL;
    bitmap_scale = 0;
}

int HG_RuntimeInitialize(HG_PCMRender render)
{
    if (active)
        return 1;
    if (!render)
        return 0;
    render_pcm = render;
    const char *mute = getenv("GEN4_MUTE");
    muted = mute && strcmp(mute, "1") == 0;
    const char *timing = getenv("HEARTGOLD_TIMING_TRACE");
    trace_timing = timing && strcmp(timing, "1") == 0;
    presented = painted = 0;
    trace_frames = trace_late = trace_paint_ms = trace_copy_ms = trace_work_ms = 0;
    trace_pcm_frames = trace_audio_empty = 0;
    trace_presents = trace_refreshes = 0;
    closed = touching = 0;
    touch_x = touch_y = buttons = pressed = 0;
    memset(directions, 0, sizeof directions);
    instance = GetModuleHandleW(NULL);
    wchar_t title[64];
    if (!LoadStringW(instance, 1, title, ARRAYSIZE(title)))
        goto fail;
    WNDCLASSW cls = {.lpfnWndProc = window_proc, .hInstance = instance,
                     .hIcon = LoadIconW(instance, MAKEINTRESOURCEW(1)),
                     .hCursor = LoadCursorW(NULL, MAKEINTRESOURCEW(32512)),
                     .lpszClassName = window_class};
    if (!cls.hIcon || !RegisterClassW(&cls))
        goto fail;
    RECT bounds = {0, 0, 2 * SCREEN_WIDTH, 2 * STACK_HEIGHT};
    AdjustWindowRect(&bounds, WS_OVERLAPPEDWINDOW, FALSE);
    window = CreateWindowW(window_class, title, WS_OVERLAPPEDWINDOW,
                            CW_USEDEFAULT, CW_USEDEFAULT, bounds.right - bounds.left,
                            bounds.bottom - bounds.top, NULL, NULL, instance, NULL);
    if (!window)
        goto fail;
    audio_ready = CreateEventW(NULL, FALSE, FALSE, NULL);
    audio_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    audio_initialized = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!audio_ready || !audio_stop || !audio_initialized)
        goto fail;
    audio_worker = HG_CreateThread(refill_audio, "PCM output", NULL);
    if (!audio_worker || WaitForSingleObject(audio_initialized, INFINITE) != WAIT_OBJECT_0 || !audio_started)
        goto fail;
    load_controller();
    ShowWindow(window, SW_SHOW);
    start_display_clock();
    next_frame = HG_GetTicks64();
    trace_start = trace_previous_frame = next_frame;
    frame_fraction = 0;
    active = 1;
    static int cleanup_registered;
    if (!cleanup_registered) {
        atexit(HG_RuntimeShutdown);
        cleanup_registered = 1;
    }
    return 1;
fail:
    fputs("Win32 desktop or audio initialization failed\n", stderr);
    HG_RuntimeShutdown();
    return 0;
}

int HG_RuntimeActive(void)
{
    return active;
}

uint16_t HG_RuntimePollInput(uint16_t *x, uint16_t *y, int *touch)
{
    if (!active)
        return 0;
    process_messages();
    *x = touch_x;
    *y = touch_y;
    *touch = touching;
    uint16_t result = buttons | pressed | controller_buttons();
    // Even a complete tap between polls takes precedence for one frame.
    uint16_t direction = pressed & DIRECTION_MASK;
    if (!direction) direction = directions[0];
    if (direction) result = (result & ~DIRECTION_MASK) | direction;
    if (trace_timing && pressed)
        fprintf(stderr, "Win32 input: buttons=0x%03x delay_ms=%lu\n", (unsigned)result,
                (unsigned long)(GetTickCount() - trace_press_time));
    pressed = 0;
    return result;
}

static void present_latest(void)
{
    InvalidateRect(window, NULL, FALSE);
    UpdateWindow(window);
    if (trace_timing && painted) ++trace_presents;
}

int HG_RuntimePresentScaled(const uint8_t *rgba, unsigned scale)
{
    if (!rgba || scale < 1 || scale > 16)
        return 0;
    if (!active)
        return 1;
    uint64_t trace_before_copy = trace_timing ? HG_GetTicks64() : 0;
    size_t count = (size_t)SCREEN_WIDTH * STACK_HEIGHT * scale * scale;
    if (bitmap_scale != scale) {
        uint32_t *replacement = realloc(pixels, count * sizeof(*pixels));
        if (!replacement)
            return 0;
        pixels = replacement;
        bitmap_scale = scale;
    }
    // Bulk-read mapped GPU output before converting RGBA to GDI's BGRX.
    memcpy(pixels, rgba, count * sizeof(*pixels));
    for (size_t i = 0; i < count; ++i) {
        uint32_t color = pixels[i];
        pixels[i] = ((color & 0xff) << 16) | (color & 0xff00) | ((color >> 16) & 0xff);
    }
    uint64_t trace_before_paint = trace_timing ? HG_GetTicks64() : 0;
    int pending = display_worker && WaitForSingleObject(display_stop, 0) == WAIT_TIMEOUT &&
                  WaitForSingleObject(display_slot, 0) == WAIT_TIMEOUT;
    if (!pending) present_latest();
    if (!presented && painted) {
        HG_StartupMark("first_present");
        const wchar_t *name = _wgetenv(L"GEN4_FIRST_FRAME_EVENT");
        if (name && !wcsncmp(name, L"Local\\Gen4Frame-", 16)) {
            HANDLE ready = OpenEventW(EVENT_MODIFY_STATE, FALSE, name);
            if (ready) {
                SetEvent(ready);
                CloseHandle(ready);
            }
        }
        presented = 1;
    }
    // Keep the reference's exact DS period, with fractional milliseconds carried forward.
    frame_fraction += 560190000;
    next_frame += frame_fraction / 33513982;
    frame_fraction %= 33513982;
    uint64_t now = HG_GetTicks64();
    if (trace_timing) {
        trace_late += now > next_frame;
        trace_work_ms += (unsigned)(trace_before_copy - trace_previous_frame);
        trace_copy_ms += (unsigned)(trace_before_paint - trace_before_copy);
        trace_paint_ms += (unsigned)(now - trace_before_paint);
    }
    while (now < next_frame) {
        DWORD event = MsgWaitForMultipleObjects(pending, pending ? &display_slot : NULL, FALSE,
                                               (DWORD)(next_frame - now), QS_ALLINPUT);
        if (pending && event == WAIT_OBJECT_0) {
            present_latest();
            pending = 0;
        }
        process_messages();
        now = HG_GetTicks64();
    }
    if (now - next_frame > 100)
        next_frame = now;
    if (trace_timing) {
        trace_previous_frame = now;
        ++trace_frames;
        if (now - trace_start >= 1000)
            trace_interval(now);
    }
    return 1;
}

void HG_RuntimePresent(const uint8_t *rgba)
{
    (void)HG_RuntimePresentScaled(rgba, 1);
}

int HG_HostUtf8ToNfc(const char *text, uint16_t *output, size_t capacity)
{
    if (!text || !output || !capacity || capacity > INT_MAX) return -1;
    wchar_t *input = HG_WindowsPath(text);
    if (!input) return -1;
    int written = NormalizeString(NormalizationC, input, -1, (wchar_t *)output, (int)capacity);
    free(input);
    return written > 0 ? written - 1 : -1;
}

int HG_HostRasterGlyph(uint32_t scalar, unsigned height, unsigned width, uint8_t pixels[256])
{
    if (!pixels || height < 2 || width < 2 || height > 16 || width > 16 || scalar > 0x10ffff)
        return 0;
    wchar_t characters[2];
    int units = 1;
    if (scalar <= 0xffff) characters[0] = (wchar_t)scalar;
    else {
        scalar -= 0x10000;
        characters[0] = (wchar_t)(0xd800 + (scalar >> 10));
        characters[1] = (wchar_t)(0xdc00 + (scalar & 1023));
        units = 2;
    }
    enum { canvas = 32 };
    BITMAPINFO bitmap_info = {0};
    bitmap_info.bmiHeader.biSize = sizeof(bitmap_info.bmiHeader);
    bitmap_info.bmiHeader.biWidth = canvas;
    bitmap_info.bmiHeader.biHeight = -canvas;
    bitmap_info.bmiHeader.biPlanes = 1;
    bitmap_info.bmiHeader.biBitCount = 32;
    HDC dc = CreateCompatibleDC(NULL);
    if (!dc) return 0;
    void *bits = NULL;
    HBITMAP bitmap = CreateDIBSection(dc, &bitmap_info, DIB_RGB_COLORS, &bits, NULL, 0);
    HFONT font = CreateFontW(-16, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                            OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY,
                            DEFAULT_PITCH, L"Segoe UI");
    int drawn = 0;
    if (bitmap && font) {
        HGDIOBJ old_bitmap = SelectObject(dc, bitmap);
        HGDIOBJ old_font = SelectObject(dc, font);
        SetTextColor(dc, RGB(255, 255, 255));
        SetBkMode(dc, TRANSPARENT);
        memset(bits, 0, canvas * canvas * 4);
        if (TextOutW(dc, 2, 2, characters, units) && GdiFlush()) {
            const uint32_t *rows = bits;
            unsigned left = canvas, top = canvas, right = 0, bottom = 0;
            for (unsigned y = 0; y < canvas; ++y) {
                for (unsigned x = 0; x < canvas; ++x) {
                    if (!(rows[y * canvas + x] & 255)) continue;
                    if (x < left) left = x;
                    if (x > right) right = x;
                    if (y < top) top = y;
                    if (y > bottom) bottom = y;
                }
            }
            if (left != canvas) {
                unsigned columns = right - left + 1, lines = bottom - top + 1;
                unsigned w = columns < width - 1 ? columns : width - 1;
                unsigned h = lines < height - 1 ? lines : height - 1;
                memset(pixels, 0, 256);
                for (unsigned y = 0; y < h; ++y)
                    for (unsigned x = 0; x < w; ++x)
                        pixels[y * 16 + x] = (uint8_t)rows[(top + y * lines / h) * canvas
                                                          + left + x * columns / w];
                drawn = 1;
            }
        }
        SelectObject(dc, old_font);
        SelectObject(dc, old_bitmap);
    }
    if (font) DeleteObject(font);
    if (bitmap) DeleteObject(bitmap);
    DeleteDC(dc);
    return drawn;
}
