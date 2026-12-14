/* SPDX-License-Identifier: MIT */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "host_text.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>

int HG_HostUtf8ToNfc(const char *text, uint16_t *output, size_t capacity)
{
    if (!text || !output || capacity > INT_MAX) return -1;
    int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, NULL, 0);
    if (!units) return -1;
    wchar_t *input = malloc((size_t)units * sizeof(*input));
    if (!input) return -1;
    int converted = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, input, units);
    int written = converted ? NormalizeString(NormalizationC, input, -1, (wchar_t *)output, (int)capacity) : 0;
    free(input);
    return written > 0 ? written - 1 : -1;
}

int HG_HostUtf16ToUtf8(const uint16_t *text, size_t units, char *output, size_t capacity)
{
    if (!text || !output || !capacity || units > INT_MAX || capacity > INT_MAX) return -1;
    if (!units) { output[0] = 0; return 0; }
    int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, (const wchar_t *)text, (int)units,
                                   output, (int)capacity - 1, NULL, NULL);
    if (!count || (size_t)count >= capacity) return -1;
    output[count] = 0;
    return count;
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
