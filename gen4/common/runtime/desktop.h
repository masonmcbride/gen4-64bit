/* Desktop process and presentation services. SPDX-License-Identifier: MIT */
#pragma once
#include <stdint.h>
#include <stddef.h>

/* In SDK bit order: A, B, Select, Start, right, left, up, down, R, L, X, Y. */
enum { HG_BUTTON_COUNT = 12 };

static inline uint16_t HG_KeyMask(uintptr_t key, const uint16_t keys[HG_BUTTON_COUNT])
{
    for (unsigned i = 0; i < HG_BUTTON_COUNT; ++i)
        if (keys[i] == key) return (uint16_t)(1u << i);
    return 0;
}

static inline uint16_t HG_StickMask(float x, float y)
{
    return (x > 0.35f ? 16 : x < -0.35f ? 32 : 0) |
           (y > 0.35f ? 64 : y < -0.35f ? 128 : 0);
}

#ifdef __OBJC__
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
id<CAMetalDrawable> HG_RuntimeNextMetalDrawable(id<MTLDevice> device);
#ifdef __cplusplus
struct HG_DesktopInput {
    bool (*command)(uint16_t key);
    uint16_t (*filter)(uint16_t buttons, bool touch);
};
#ifdef GEN4_INPUT_HOOKS
extern const HG_DesktopInput gameInput;
#else
static constexpr HG_DesktopInput gameInput{};
#endif
#endif
#endif

#ifdef __cplusplus
extern "C" {
#endif
int HG_StartupTracing(void);
void HG_StartupMark(const char *stage);
void HG_StartupPresented(double host_seconds);
#ifdef _WIN32
int HG_HostUtf8ToNfc(const char *text, uint16_t *output, size_t capacity);
int HG_HostUtf16ToUtf8(const uint16_t *text, size_t units, char *output, size_t capacity);
int HG_HostRasterGlyph(uint32_t scalar, unsigned height, unsigned width, uint8_t pixels[256]);
int HG_RuntimePresentScaled(const uint8_t *rgba, unsigned scale);
unsigned HG_RuntimeDisplayScale(unsigned renderScale);
int HG_GetExecutablePath(char *buffer, uint32_t *size);
void HG_RestartProcess(void);
int HG_SetEnv(const char *name, const char *value, int overwrite);
int HG_UnsetEnv(const char *name);
#else
void HG_RuntimeFinishMetalFrame(const uint8_t *capture_pixels);
#endif
#ifdef __cplusplus
}
#endif
