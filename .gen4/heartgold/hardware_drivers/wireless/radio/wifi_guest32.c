#include "wifi_guest32.h"
#include <stdio.h>

#define MAC_BEGIN UINT32_C(0x04804000)
#define MAC_END   UINT32_C(0x04806000)

#define REG_BEGIN UINT32_C(0x04808000)
#define REG_END   UINT32_C(0x04809000)

static void *wifi_span(
    void *context, uint32_t address, uint32_t width)
{
    HG_WifiMac *mac = context;

    if (address >= MAC_BEGIN &&
        address < MAC_END &&
        (uint64_t)address + width <= MAC_END)
        return mac->ram + (address - MAC_BEGIN);

    return NULL;
}

static int wifi_read(
    void *context,
    uint32_t address,
    uint32_t width,
    uint64_t *result)
{
    HG_WifiMac *mac = context;

    if (address >= REG_BEGIN &&
        address < REG_END) {
        if (width != 2 || (address & 1))
            return 0;

        uint16_t value;
        if (!HG_WifiMacTryRead16(mac, (uint16_t)(address - REG_BEGIN), &value)) {
            fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED read address=0x%08x width=%u\n",
                    address, width);
            return 0;
        }
        *result = value;
        return 1;
    }

    const uint8_t *p = wifi_span(
        context,address,width
    );

    if (!p || !width || width > 8)
        return 0;

    *result = 0;

    for (uint32_t i = 0; i < width; ++i)
        *result |= (uint64_t)p[i] << (8 * i);

    return 1;
}

static int wifi_write(
    void *context,
    uint32_t address,
    uint32_t width,
    uint64_t value)
{
    HG_WifiMac *mac = context;

    if (address >= REG_BEGIN &&
        address < REG_END) {
        if (width != 2 || (address & 1))
            return 0;

        if (!HG_WifiMacWrite16(mac, (uint16_t)(address - REG_BEGIN), (uint16_t)value)) {
            fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED write address=0x%08x width=%u value=0x%04x\n",
                    address, width, (unsigned)(uint16_t)value);
            return 0;
        }
        return 1;
    }

    uint8_t *p = wifi_span(
        context,address,width
    );

    if (!p || !width || width > 8)
        return 0;

    for (uint32_t i = 0; i < width; ++i)
        p[i] = (uint8_t)(value >> (8 * i));

    return 1;
}

G32_Device HG_WifiGuest32Device(HG_WifiMac *mac)
{
    return (G32_Device) {
        .context = mac,
        .begin = MAC_BEGIN,
        .end = REG_END,
        .read = wifi_read,
        .write = wifi_write,
        .span = wifi_span,
    };
}
