/* Offscreen Metal and Vulkan raster tests. */
#include "graphics_memory.h"

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const uint8_t *pixel(const uint8_t *rgba, size_t width, size_t x, size_t y)
{
    return rgba + (y * width + x) * 4;
}

int main(void)
{
    enum { WIDTH = 64, HEIGHT = 64 };
    assert(!HG_RasterCreate(0, HEIGHT));
    assert(!HG_RasterCreate(WIDTH, 0));
    assert(!HG_RasterCreate(UINT32_MAX, UINT32_MAX));
    HG_Raster *renderer = HG_RasterCreate(WIDTH, HEIGHT);
    if (!renderer) {
        fputs("GPU unavailable: real native graphics test failed\n", stderr);
        return 1; // Do not silently skip an untested renderer.
    }
    uint8_t *rgba = malloc(WIDTH * HEIGHT * 4);
    assert(rgba);
    memset(rgba, 0xCA, WIDTH * HEIGHT * 4);
    assert(HG_RasterDrawClipTriangles(renderer, NULL, 0, rgba, WIDTH * 4));
    const uint8_t *center = pixel(rgba, WIDTH, WIDTH / 2, HEIGHT / 2);
    assert(center[0] == 0 && center[1] == 0 && center[2] == 0 && center[3] == 255);
    const HG_ClipVertex triangle[] = {
        {{-0.8f, -0.8f, 0.0f, 1.0f}, {1, 0, 0, 1}},
        {{ 0.8f, -0.8f, 0.0f, 1.0f}, {1, 0, 0, 1}},
        {{ 0.0f,  0.8f, 0.0f, 1.0f}, {1, 0, 0, 1}},
    };
    assert(!HG_RasterDrawClipTriangles(NULL, triangle, 3, rgba, WIDTH * 4));
    assert(!HG_RasterDrawClipTriangles(renderer, triangle, 3, NULL, WIDTH * 4));
    assert(!HG_RasterDrawClipTriangles(renderer, triangle, 3, rgba, SIZE_MAX));
    assert(!HG_RasterDrawClipTriangles(renderer, triangle, (size_t)UINT32_MAX + 3, rgba, WIDTH * 4));
    assert(!HG_RasterDrawClipTriangles(renderer, triangle, 1, rgba, WIDTH * 4));
    assert(!HG_RasterDrawClipTriangles(renderer, NULL, 3, rgba, WIDTH * 4));
    assert(!HG_RasterDrawClipTriangles(renderer, triangle, 3, rgba, 4));
    assert(HG_RasterDrawClipTriangles(renderer, triangle, 3, rgba, WIDTH * 4));
    center = pixel(rgba, WIDTH, WIDTH / 2, HEIGHT / 2);
    assert(center[0] >= 240 && center[1] <= 15 && center[2] <= 15 && center[3] >= 240);
    const uint8_t *outside = pixel(rgba, WIDTH, 0, 0);
    assert(outside[0] == 0 && outside[1] == 0 && outside[2] == 0 && outside[3] == 255);
    uint8_t padded[HEIGHT][WIDTH * 4 + 16];
    memset(padded, 0xCA, sizeof(padded));
    assert(HG_RasterDrawClipTriangles(renderer, triangle, 3, padded[0], sizeof(padded[0])));
    for (size_t y = 0; y < HEIGHT; ++y) {
        assert(!memcmp(padded[y], pixel(rgba, WIDTH, 0, y), WIDTH * 4));
        for (size_t i = WIDTH * 4; i < sizeof(padded[y]); ++i)
            assert(padded[y][i] == 0xCA);
    }
    HG_RasterDestroy(renderer);
    free(rgba);
    puts("Native GPU clear, triangle and readback passed");
    return 0;
}
