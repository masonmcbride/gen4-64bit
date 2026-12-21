/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>
#include <intrin.h>
#define InterlockedExchange _InterlockedExchange
#define InterlockedExchangeAdd _InterlockedExchangeAdd
#define InterlockedIncrement _InterlockedIncrement

typedef struct { LONG x, y; } POINT;
typedef struct { LONG left, top, right, bottom; } RECT;
typedef struct { HWND hwnd; UINT message; WPARAM wParam; LPARAM lParam; DWORD time; POINT pt; } MSG;
typedef struct { HDC dc; BOOL erase; RECT area; BOOL restore, update; BYTE reserved[32]; } PAINTSTRUCT;
typedef LRESULT (CALLBACK *WNDPROC)(HWND, UINT, WPARAM, LPARAM);
typedef struct {
    UINT style;
    WNDPROC lpfnWndProc;
    int classBytes, windowBytes;
    HINSTANCE hInstance;
    HANDLE hIcon, hCursor, background;
    LPCWSTR menu, lpszClassName;
} WNDCLASSW;
typedef struct {
    DWORD biSize;
    LONG biWidth, biHeight;
    WORD biPlanes, biBitCount;
    DWORD biCompression, biSizeImage;
    LONG xResolution, yResolution;
    DWORD colors, important;
} BITMAPINFOHEADER;
typedef struct { BITMAPINFOHEADER bmiHeader; DWORD palette[1]; } BITMAPINFO;
typedef struct {
    DWORD packet;
    struct { WORD wButtons; BYTE left, right; int16_t sThumbLX, sThumbLY, rx, ry; } Gamepad;
} XINPUT_STATE;

enum {
    WM_KILLFOCUS = 8, WM_PAINT = 15, WM_CLOSE = 16, WM_ERASEBKGND = 20,
    WM_MOUSEMOVE = 512, WM_LBUTTONDOWN = 513, WM_LBUTTONUP = 514, WM_CAPTURECHANGED = 533,
    XUSER_MAX_COUNT = 4, XINPUT_GAMEPAD_DPAD_UP = 1, XINPUT_GAMEPAD_DPAD_DOWN = 2,
    XINPUT_GAMEPAD_DPAD_LEFT = 4, XINPUT_GAMEPAD_DPAD_RIGHT = 8, XINPUT_GAMEPAD_START = 16,
    XINPUT_GAMEPAD_BACK = 32, XINPUT_GAMEPAD_LEFT_SHOULDER = 256, XINPUT_GAMEPAD_RIGHT_SHOULDER = 512,
    XINPUT_GAMEPAD_A = 4096, XINPUT_GAMEPAD_B = 8192, XINPUT_GAMEPAD_X = 16384, XINPUT_GAMEPAD_Y = 32768,
    WS_OVERLAPPEDWINDOW = 0xcf0000, MK_LBUTTON = 1, PM_REMOVE = 1, SW_HIDE = 0, SW_SHOW = 5,
    QS_ALLINPUT = 0x1cff, BLACK_BRUSH = 4, COLORONCOLOR = 3, DIB_RGB_COLORS = 0, BI_RGB = 0,
    SRCCOPY = 0xcc0020, FW_NORMAL = 400, DEFAULT_CHARSET = 1, OUT_DEFAULT_PRECIS = 0,
    CLIP_DEFAULT_PRECIS = 0, ANTIALIASED_QUALITY = 4, DEFAULT_PITCH = 0, TRANSPARENT = 1
};
#define CW_USEDEFAULT ((int)0x80000000u)
#define GDI_ERROR 0xffffffffu
#define MAKEINTRESOURCEW(id) ((LPCWSTR)(uintptr_t)(WORD)(id))
#define GET_X_LPARAM(value) ((int16_t)(value))
#define GET_Y_LPARAM(value) ((int16_t)((uintptr_t)(value) >> 16))
#define RGB(r,g,b) ((DWORD)(r) | ((DWORD)(g)<<8) | ((DWORD)(b)<<16))
#define CreateWindowW(...) CreateWindowExW(0, __VA_ARGS__)

GEN4_IMPORT(user32, WORD, RegisterClassW, const WNDCLASSW *);
GEN4_IMPORT(user32, BOOL, UnregisterClassW, LPCWSTR, HINSTANCE);
GEN4_IMPORT(user32, HWND, CreateWindowExW, DWORD, LPCWSTR, LPCWSTR, DWORD, int, int, int, int, HWND, HANDLE, HINSTANCE, void *);
GEN4_IMPORT(user32, BOOL, DestroyWindow, HWND);
GEN4_IMPORT(user32, BOOL, ShowWindow, HWND, int);
GEN4_IMPORT(user32, BOOL, UpdateWindow, HWND);
GEN4_IMPORT(user32, BOOL, GetClientRect, HWND, RECT *);
GEN4_IMPORT(user32, BOOL, AdjustWindowRect, RECT *, DWORD, BOOL);
GEN4_IMPORT(user32, HWND, GetForegroundWindow, void);
GEN4_IMPORT(user32, HWND, SetCapture, HWND);
GEN4_IMPORT(user32, BOOL, ReleaseCapture, void);
GEN4_IMPORT(user32, HANDLE, LoadCursorW, HINSTANCE, LPCWSTR);
GEN4_IMPORT(user32, HANDLE, LoadIconW, HINSTANCE, LPCWSTR);
GEN4_IMPORT(user32, int, LoadStringW, HINSTANCE, UINT, PWSTR, int);
GEN4_IMPORT(user32, BOOL, InvalidateRect, HWND, const RECT *, BOOL);
GEN4_IMPORT(user32, HDC, BeginPaint, HWND, PAINTSTRUCT *);
GEN4_IMPORT(user32, BOOL, EndPaint, HWND, const PAINTSTRUCT *);
GEN4_IMPORT(user32, int, FillRect, HDC, const RECT *, HANDLE);
GEN4_IMPORT(user32, LRESULT, DefWindowProcW, HWND, UINT, WPARAM, LPARAM);
GEN4_IMPORT(user32, LONG, GetMessageTime, void);
GEN4_IMPORT(user32, BOOL, PeekMessageW, MSG *, HWND, UINT, UINT, UINT);
GEN4_IMPORT(user32, BOOL, TranslateMessage, const MSG *);
GEN4_IMPORT(user32, LRESULT, DispatchMessageW, const MSG *);
GEN4_IMPORT(user32, DWORD, MsgWaitForMultipleObjects, DWORD, const HANDLE *, BOOL, DWORD, DWORD);
GEN4_IMPORT(gdi32, HDC, CreateCompatibleDC, HDC);
GEN4_IMPORT(gdi32, BOOL, DeleteDC, HDC);
GEN4_IMPORT(gdi32, BOOL, DeleteObject, HGDIOBJ);
GEN4_IMPORT(gdi32, HGDIOBJ, SelectObject, HDC, HGDIOBJ);
GEN4_IMPORT(gdi32, HGDIOBJ, GetStockObject, int);
GEN4_IMPORT(gdi32, int, SetStretchBltMode, HDC, int);
GEN4_IMPORT(gdi32, int, StretchDIBits, HDC, int, int, int, int, int, int, int, int, const void *, const BITMAPINFO *, UINT, DWORD);
GEN4_IMPORT(gdi32, HBITMAP, CreateDIBSection, HDC, const BITMAPINFO *, UINT, void **, HANDLE, DWORD);
GEN4_IMPORT(gdi32, HFONT, CreateFontW, int, int, int, int, int, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, LPCWSTR);
GEN4_IMPORT(gdi32, DWORD, SetTextColor, HDC, DWORD);
GEN4_IMPORT(gdi32, int, SetBkMode, HDC, int);
GEN4_IMPORT(gdi32, BOOL, TextOutW, HDC, int, int, LPCWSTR, int);
GEN4_IMPORT(gdi32, BOOL, GdiFlush, void);
