/* Win32 desktop services for the Silicon runtime's input and PCM contracts.
 * HG_RuntimePresent displays an already-composed frame. DS rendering remains
 * the graphics backend's responsibility. SPDX-License-Identifier: MIT */
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <initguid.h>
#include <windows.h>
#include <windowsx.h>
#include <audioclient.h>
#include <mmdeviceapi.h>
#include <avrt.h>
#include <xinput.h>
#include <ntr_host.h>
#include "desktop.h"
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
static HG_PCMRender render_pcm;
static uint32_t *pixels;
static unsigned bitmap_scale;
static uint16_t buttons, pressed, touch_x, touch_y;
static int touching, active, closed;
static uint64_t next_frame;
static unsigned frame_fraction;
static int trace_timing;
static int presented;
static DWORD trace_press_time;
static unsigned trace_frames, trace_late, trace_paint_ms, trace_copy_ms, trace_work_ms;
static uint64_t trace_start, trace_previous_frame;
static volatile LONG trace_pcm_frames, trace_audio_empty;

static void trace_interval(uint64_t now)
{
    fprintf(stderr, "Win32 timing: frames=%u elapsed_ms=%llu late=%u work_ms=%u copy_ms=%u paint_ms=%u pcm_frames=%ld empty=%ld\n",
            trace_frames, (unsigned long long)(now - trace_start), trace_late,
            trace_work_ms, trace_copy_ms, trace_paint_ms,
            InterlockedExchange(&trace_pcm_frames, 0), InterlockedExchange(&trace_audio_empty, 0));
    trace_frames = trace_late = trace_work_ms = trace_copy_ms = trace_paint_ms = 0;
    trace_start = now;
}

static uint16_t key_button(WPARAM key)
{
    switch (key) {
    case 'Z': return 1;
    case 'X': return 2;
    case VK_TAB: return 4;
    case VK_RETURN: return 8;
    case VK_RIGHT: return 16;
    case VK_LEFT: return 32;
    case VK_UP: return 64;
    case VK_DOWN: return 128;
    case 'E': return 256;
    case 'Q': return 512;
    case 'S': return 1024;
    case 'A': return 2048;
    default: return 0;
    }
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
        if (trace_timing && (key & ~buttons))
            trace_press_time = (DWORD)GetMessageTime();
        pressed |= key & ~buttons;
        buttons |= key;
        return 0;
    }
    case WM_KEYUP:
        buttons &= ~key_button(param);
        return 0;
    case WM_KILLFOCUS:
        buttons = pressed = 0;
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
    case WM_PAINT: {
        PAINTSTRUCT paint;
        HDC dc = BeginPaint(owner, &paint);
        RECT client;
        GetClientRect(owner, &client);
        FillRect(dc, &client, GetStockObject(BLACK_BRUSH));
        RECT rect = screen_rect(owner);
        BITMAPINFO bitmap = {0};
        bitmap.bmiHeader.biSize = sizeof bitmap.bmiHeader;
        bitmap.bmiHeader.biWidth = SCREEN_WIDTH * (int)bitmap_scale;
        bitmap.bmiHeader.biHeight = -STACK_HEIGHT * (int)bitmap_scale;
        bitmap.bmiHeader.biPlanes = 1;
        bitmap.bmiHeader.biBitCount = 32;
        bitmap.bmiHeader.biCompression = BI_RGB;
        SetStretchBltMode(dc, COLORONCOLOR);
        if (pixels)
            StretchDIBits(dc, rect.left, rect.top, rect.right - rect.left,
                          rect.bottom - rect.top, 0, 0, bitmap.bmiHeader.biWidth, -bitmap.bmiHeader.biHeight,
                          pixels, &bitmap, DIB_RGB_COLORS, SRCCOPY);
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
    result = IAudioRenderClient_ReleaseBuffer(output, frames, 0);
    if (trace_timing && SUCCEEDED(result))
        InterlockedExchangeAdd(&trace_pcm_frames, (LONG)frames);
    return result;
}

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

    AUDIO_CHECK(CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_INPROC_SERVER,
                                  &IID_IMMDeviceEnumerator, (void **)&enumerator));
    AUDIO_CHECK(IMMDeviceEnumerator_GetDefaultAudioEndpoint(enumerator, eRender, eConsole, &endpoint));
    AUDIO_CHECK(IMMDevice_Activate(endpoint, &IID_IAudioClient, CLSCTX_INPROC_SERVER, NULL, (void **)&client));
    WAVEFORMATEX format = {.wFormatTag = WAVE_FORMAT_PCM, .nChannels = 2,
                            .nSamplesPerSec = SAMPLE_RATE, .nAvgBytesPerSec = SAMPLE_RATE * 4,
                            .nBlockAlign = 4, .wBitsPerSample = 16};
    AUDIO_CHECK(IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM |
                AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, AUDIO_BUFFER_100NS, 0, &format, NULL));
    AUDIO_CHECK(IAudioClient_SetEventHandle(client, audio_ready));
    AUDIO_CHECK(IAudioClient_GetService(client, &IID_IAudioRenderClient, (void **)&output));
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
    if (active && trace_timing)
        trace_interval(HG_GetTicks64());
    active = 0;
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
    const char *timing = getenv("HEARTGOLD_TIMING_TRACE");
    trace_timing = timing && strcmp(timing, "1") == 0;
    presented = 0;
    trace_frames = trace_late = trace_paint_ms = trace_copy_ms = trace_work_ms = 0;
    trace_pcm_frames = trace_audio_empty = 0;
    closed = touching = 0;
    touch_x = touch_y = buttons = pressed = 0;
    instance = GetModuleHandleW(NULL);
    WNDCLASSW cls = {.lpfnWndProc = window_proc, .hInstance = instance,
                     .hCursor = LoadCursorW(NULL, MAKEINTRESOURCEW(32512)),
                     .lpszClassName = window_class};
    if (!RegisterClassW(&cls))
        goto fail;
    RECT bounds = {0, 0, 2 * SCREEN_WIDTH, 2 * STACK_HEIGHT};
    AdjustWindowRect(&bounds, WS_OVERLAPPEDWINDOW, FALSE);
    window = CreateWindowW(window_class, L"Gen4 Native", WS_OVERLAPPEDWINDOW,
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
    ShowWindow(window, SW_SHOW);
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
    uint16_t result = buttons | pressed;
    if (trace_timing && pressed)
        fprintf(stderr, "Win32 input: buttons=0x%03x delay_ms=%lu\n", (unsigned)pressed,
                (unsigned long)(GetTickCount() - trace_press_time));
    pressed = 0;
    if (GetForegroundWindow() == window) {
        for (DWORD i = 0; i < XUSER_MAX_COUNT; ++i) {
            XINPUT_STATE state;
            if (XInputGetState(i, &state) != ERROR_SUCCESS)
                continue;
            WORD key = state.Gamepad.wButtons;
            if (key & XINPUT_GAMEPAD_A) result |= 1;
            if (key & XINPUT_GAMEPAD_B) result |= 2;
            if (key & XINPUT_GAMEPAD_BACK) result |= 4;
            if (key & XINPUT_GAMEPAD_START) result |= 8;
            if ((key & XINPUT_GAMEPAD_DPAD_RIGHT) || state.Gamepad.sThumbLX > 11468) result |= 16;
            if ((key & XINPUT_GAMEPAD_DPAD_LEFT) || state.Gamepad.sThumbLX < -11468) result |= 32;
            if ((key & XINPUT_GAMEPAD_DPAD_UP) || state.Gamepad.sThumbLY > 11468) result |= 64;
            if ((key & XINPUT_GAMEPAD_DPAD_DOWN) || state.Gamepad.sThumbLY < -11468) result |= 128;
            if (key & XINPUT_GAMEPAD_RIGHT_SHOULDER) result |= 256;
            if (key & XINPUT_GAMEPAD_LEFT_SHOULDER) result |= 512;
            if (key & XINPUT_GAMEPAD_Y) result |= 1024;
            if (key & XINPUT_GAMEPAD_X) result |= 2048;
            break;
        }
    }
    return result;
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
    InvalidateRect(window, NULL, FALSE);
    UpdateWindow(window);
    if (!presented) {
        HG_StartupMark("first_present");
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
        MsgWaitForMultipleObjects(0, NULL, FALSE, (DWORD)(next_frame - now), QS_ALLINPUT);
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
