#ifndef HG_WIFI_MAC_H
#define HG_WIFI_MAC_H

#include "virtual_radio.h"

#define HG_WIFI_RAM_SIZE 0x2000
#define HG_WIFI_REG_COUNT 0x800
#define HG_WIFI_IRQ_RX_END 0x0001

typedef struct {
    uint8_t ram[HG_WIFI_RAM_SIZE];
    uint16_t regs[HG_WIFI_REG_COUNT];
    uint64_t timestamp_us;
    uint64_t accepted;
    uint64_t dropped;
} HG_WifiMac;

void HG_WifiMacReset(HG_WifiMac *mac);

/* Checked MMIO boundary. Unsupported registers must not look like zero-valued
 * hardware. The convenience reader terminates with the rejected offset. */
bool HG_WifiMacTryRead16(HG_WifiMac *mac, uint16_t offset, uint16_t *value);

uint16_t HG_WifiMacRead16(
    HG_WifiMac *mac, uint16_t offset
);

bool HG_WifiMacWrite16(
    HG_WifiMac *mac,
    uint16_t offset,
    uint16_t value
);

bool HG_WifiMacReceive(
    HG_WifiMac *mac,
    const HG_RadioFrame *frame
);

bool HG_WifiMacIRQPending(
    const HG_WifiMac *mac
);

#endif
