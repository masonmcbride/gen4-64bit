/* The Silicon scanline ABI uses bottom-up layers and top-down composition. */
#include "g2.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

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

int main(void)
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
    return 0;
}
