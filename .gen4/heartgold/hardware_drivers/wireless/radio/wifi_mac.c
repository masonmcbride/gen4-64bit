#include "wifi_mac.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

#define REG_IF       0x010
#define REG_IE       0x012
#define REG_RXCNT    0x030
#define REG_RXBEGIN  0x050
#define REG_RXEND    0x052
#define REG_RXWRITE  0x054
#define REG_RXLATCH  0x056
#define REG_RXREAD   0x05A
#define REG_RX_MAC0  0x24C
#define REG_RX_MAC1  0x24E
#define REG_RX_MAC2  0x250

#define REG_RXSTAT_FIRST 0x1B0
#define REG_RXSTAT_LAST  0x1BE
#define REG_TX_ERR_COUNT 0x1C0
#define REG_RX_COUNT     0x1C4
#define REG_CMDSTAT_FIRST 0x1D0
#define REG_CMDSTAT_LAST  0x1DE

#define R(offset) mac->regs[(offset) / 2]

/* Increment one independent 8-bit hardware counter. */
static void increment_counter(
    HG_WifiMac *mac, uint16_t offset, unsigned shift)
{
    uint16_t old = R(offset);
    uint16_t mask = (uint16_t)(0xffu << shift);
    unsigned next = ((old >> shift) + 1u) & 0xffu;

    R(offset) = (uint16_t)(
        (old & ~mask) | (next << shift));
}

void HG_WifiMacReset(HG_WifiMac *mac)
{
    memset(mac, 0, sizeof(*mac));
}

bool HG_WifiMacTryRead16(
    HG_WifiMac *mac, uint16_t offset, uint16_t *value)
{
    if (!value || (offset & 1))
        return false;

    /* Statistics are hardware-owned, read-to-clear counters. */
    if ((offset >= REG_RXSTAT_FIRST &&
         offset <= REG_RXSTAT_LAST) ||
        (offset >= REG_CMDSTAT_FIRST &&
         offset <= REG_CMDSTAT_LAST) ||
        offset == REG_RX_COUNT ||
        offset == REG_TX_ERR_COUNT) {
        *value = R(offset);
        R(offset) = 0;
        return true;
    }

    if (offset >= 0x0F8 && offset <= 0x0FE) {
        *value = (uint16_t)(mac->timestamp_us >> ((offset - 0x0F8) * 8));
        return true;
    }

    switch (offset) {
    case REG_IF:
    case REG_IE:
    case REG_RXCNT:
    case REG_RXBEGIN:
    case REG_RXEND:
    case REG_RXWRITE:
    case REG_RX_MAC0:
    case REG_RX_MAC1:
    case REG_RX_MAC2:
    case REG_RXLATCH:
    case REG_RXREAD:
        *value = R(offset);
        return true;
    default:
        return false;
    }
}

uint16_t HG_WifiMacRead16(HG_WifiMac *mac, uint16_t offset)
{
    uint16_t value;
    if (!HG_WifiMacTryRead16(mac, offset, &value)) {
        fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED read address=0x%08x width=2\n",
                0x04808000u + offset);
        abort();
    }
    return value;
}

bool HG_WifiMacWrite16(
    HG_WifiMac *mac,
    uint16_t offset,
    uint16_t value)
{
    switch (offset) {
    /* Hardware-owned received-address diagnostic registers. */
    case REG_RX_MAC0:
    case REG_RX_MAC1:
    case REG_RX_MAC2:
        return true;

    case REG_IF:
        R(REG_IF) &= (uint16_t)~value;
        return true;

    case REG_IE:
    case REG_RXBEGIN:
    case REG_RXEND:
    case REG_RXLATCH:
    case REG_RXREAD:
        R(offset) = value;
        return true;

    case REG_RXCNT:
        R(offset) = value;

        if (value & 1)
            R(REG_RXWRITE) = R(REG_RXLATCH);

        return true;

    default:
        return false;
    }
}

bool HG_WifiMacIRQPending(const HG_WifiMac *mac)
{
    return (R(REG_IF) & R(REG_IE)) != 0;
}

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static size_t advance(
    size_t position, size_t amount,
    size_t begin, size_t end)
{
    return begin +
        (position - begin + amount) % (end - begin);
}

bool HG_WifiMacReceive(
    HG_WifiMac *mac,
    const HG_RadioFrame *frame)
{
    if (!(R(REG_RXCNT) & 0x8000))
        return false;

    if (frame->length < 36 ||
        frame->length > 0x92C)
        return false;

    /* Beacon-only support for the initial implementation. */
    if (frame->data[0] != 0x80 ||
        frame->data[1] != 0)
        return false;

    size_t begin = R(REG_RXBEGIN);
    size_t end = R(REG_RXEND);

    if (begin < 0x4000 || end > 0x6000 ||
        begin >= end || ((begin | end) & 3))
        return false;

    begin -= 0x4000;
    end -= 0x4000;

    size_t write = R(REG_RXWRITE) * 2u;
    size_t read = R(REG_RXREAD) * 2u;

    if (write < begin || write >= end ||
        read < begin || read >= end)
        return false;

    size_t record_size =
        (12u + frame->length + 3u) & ~3u;

    size_t capacity = end - begin;

    size_t used =
        (write + capacity - read) % capacity;

    if (record_size >= capacity - used) {
        mac->dropped++;

        /* RX buffer full: W_RXSTAT byte 0x1B4. */
        increment_counter(mac, 0x1B4, 0);
        increment_counter(mac, REG_RX_COUNT, 0);

        return false;
    }

    uint8_t record[12 + HG_RADIO_FRAME_MAX + 4];

    memset(record, 0, record_size);

    /* Initial beacon RX metadata.
     * Refine against original driver and hardware traces.
     */
    /* Beacon RX type and hardware BSSID comparison.
     * Address 3 is the BSSID in an 802.11 beacon. */
    bool bssid_match = true;

    for (unsigned i = 0; i < 3; ++i) {
        uint16_t incoming =
            (uint16_t)frame->data[16 + i * 2] |
            ((uint16_t)frame->data[17 + i * 2] << 8);

        if (incoming != R(0x020 + i * 2))
            bssid_match = false;
    }

    uint16_t rx_status = 0x0001;

    if (bssid_match)
        rx_status |= 0x8000;

    put16(record + 0, rx_status);
    put16(record + 2, 0);
    put16(record + 4, 0);
    put16(record + 6, 20);
    put16(record + 8, frame->length);

    /* Provisional hardware RSSI encoding. */
    record[10] = 0x80;
    record[11] = 0x80;

    memcpy(record + 12, frame->data, frame->length);

    for (size_t i = 0; i < record_size; ++i) {
        mac->ram[write] = record[i];
        write = advance(write, 1, begin, end);
    }

    /* Received transmitter address from the 802.11 header. */
    for (unsigned i = 0; i < 3; ++i) {
        R(REG_RX_MAC0 + i * 2) =
            (uint16_t)frame->data[10 + i * 2] |
            ((uint16_t)frame->data[11 + i * 2] << 8);
    }

    mac->timestamp_us = frame->timestamp_us;
    R(REG_RXWRITE) = (uint16_t)(write / 2);

    R(REG_IF) |= HG_WIFI_IRQ_RX_END;
    mac->accepted++;

    /* Successful reception: W_RXSTAT byte 0x1B7. */
    increment_counter(mac, 0x1B6, 8);
    increment_counter(mac, REG_RX_COUNT, 0);

    return true;
}
