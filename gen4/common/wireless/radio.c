#include "radio.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

bool HG_RadioInit(HG_VirtualRadio *radio)
{
    if (!radio)
        return false;

    memset(radio, 0, sizeof(*radio));
    radio->channel = 1;

    return pthread_mutex_init(&radio->mutex, NULL) == 0;
}

void HG_RadioDestroy(HG_VirtualRadio *radio)
{
    pthread_mutex_destroy(&radio->mutex);
}

bool HG_RadioSetChannel(HG_VirtualRadio *radio, uint8_t channel)
{
    if (channel < 1 || channel > 14)
        return false;

    pthread_mutex_lock(&radio->mutex);
    if (radio->channel != channel) {
        /* Reception queues belong to the channel on which frames arrived.
         * Retuning invalidates pending frames before another channel scan. */
        radio->dropped += radio->count;
        radio->head = 0;
        radio->count = 0;
        radio->channel = channel;
    }
    pthread_mutex_unlock(&radio->mutex);

    return true;
}

bool HG_RadioInject(HG_VirtualRadio *radio, uint8_t channel, int8_t rssi_dbm,
                    const void *data, size_t length, uint64_t timestamp_us)
{
    if (!data || !length || length > HG_RADIO_FRAME_MAX)
        return false;

    pthread_mutex_lock(&radio->mutex);

    bool accepted = channel == radio->channel && radio->count < HG_RADIO_QUEUE_SIZE;
    if (accepted) {
        size_t index = (radio->head + radio->count) % HG_RADIO_QUEUE_SIZE;
        HG_RadioFrame *frame = &radio->frames[index];
        frame->timestamp_us = timestamp_us;
        frame->channel = channel;
        frame->rssi_dbm = rssi_dbm;
        frame->length = (uint16_t)length;
        memcpy(frame->data, data, length);
        radio->count++;
    } else if (channel == radio->channel) {
        radio->dropped++;
    }
    pthread_mutex_unlock(&radio->mutex);
    return accepted;
}

bool HG_RadioReceive(HG_VirtualRadio *radio, HG_RadioFrame *frame)
{
    if (!frame)
        return false;
    pthread_mutex_lock(&radio->mutex);
    bool available = radio->count != 0;
    if (available) {
        *frame = radio->frames[radio->head];
        radio->head = (radio->head + 1) % HG_RADIO_QUEUE_SIZE;
        radio->count--;
    }
    pthread_mutex_unlock(&radio->mutex);
    return available;
}

/* The DS Parameter Set must name a single valid channel throughout the beacon. */
static uint8_t beacon_channel(const uint8_t *data, size_t size)
{
    if (size < 36 || data[0] != 0x80)
        return 0;

    uint8_t channel = 0;
    for (size_t pos = 36; pos < size;) {
        if (size - pos < 2)
            return 0;
        uint8_t tag = data[pos++];
        uint8_t length = data[pos++];
        if (length > size - pos)
            return 0;
        if (tag == 3) {
            if (length != 1 || data[pos] < 1 || data[pos] > 14)
                return 0;
            if (channel && data[pos] != channel)
                return 0;
            channel = data[pos];
        }
        pos += length;
    }
    return channel;
}

bool HG_StationLoad(HG_DistributionStation *station, const char *directory, uint64_t start_us)
{
    memset(station, 0, sizeof(*station));
    station->start_us = start_us;
    for (unsigned i = 0; i < HG_STATION_FRAME_COUNT; ++i) {
        char path[4096];
        int n = snprintf(path, sizeof(path), "%s/%02u%s.bin", directory, i,
                         i == HG_STATION_FRAME_COUNT - 1 ? "-title" : "");
        if (n < 0 || (size_t)n >= sizeof(path))
            return false;

        FILE *file = fopen(path, "rb");
        if (!file)
            return false;
        HG_RadioFrame *frame = &station->frames[i];
        size_t size = fread(frame->data, 1, sizeof(frame->data), file);
        bool valid = !ferror(file) && feof(file) && size < sizeof(frame->data);
        fclose(file);
        if (!valid)
            return false;

        frame->channel = beacon_channel(frame->data, size);
        if (!frame->channel || (i && frame->channel != station->frames[0].channel))
            return false;
        frame->length = (uint16_t)size;
        frame->rssi_dbm = -40;
    }
    return true;
}

bool HG_StationTick(HG_DistributionStation *station, HG_VirtualRadio *radio, uint64_t now_us)
{
    if (now_us < station->start_us)
        return false;

    uint64_t slot = (now_us - station->start_us) / HG_STATION_INTERVAL_US;
    if (slot < station->next_slot)
        return false;
    station->next_slot = slot + 1;

    HG_RadioFrame frame = station->frames[slot % HG_STATION_FRAME_COUNT];
    uint64_t timestamp = slot * HG_STATION_INTERVAL_US;
    put16(frame.data + 22, (uint16_t)((slot & 0xfff) << 4));
    for (unsigned i = 0; i < 8; ++i)
        frame.data[24 + i] = (uint8_t)(timestamp >> (i * 8));

    station->transmitted++;
    bool delivered = HG_RadioInject(radio, frame.channel, frame.rssi_dbm, frame.data,
                                    frame.length, station->start_us + timestamp);
    if (delivered)
        station->received++;
    return delivered;
}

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
static void increment_counter(HG_WifiMac *mac, uint16_t offset, unsigned shift)
{
    uint16_t word = R(offset);
    uint8_t next = (uint8_t)((word >> shift) + 1);
    R(offset) = (word & ~(0xffu << shift)) | (next << shift);
}

void HG_WifiMacReset(HG_WifiMac *mac)
{
    memset(mac, 0, sizeof(*mac));
}

/* Plain control registers have no read or write side effects. The ARM7
 * driver also has model-specific registers described by its original tables. */
static uint16_t control_mask(const HG_WifiMac *mac, uint16_t offset)
{
    switch (offset) {
    case REG_IE: case REG_RXBEGIN: case REG_RXEND: case REG_RXLATCH: case REG_RXREAD:
        return UINT16_MAX;
    case 0x02c: case 0x032: case 0x036: case 0x048: case 0x08c: case 0x0d0:
    case 0x0e0: case 0x134: case 0x168: case 0x1aa: case 0x1ae:
        return mac->radio ? UINT16_MAX : 0;
    default:
        return mac->masks ? mac->masks[offset / 2] : 0;
    }
}

bool HG_WifiMacTryRead16(HG_WifiMac *mac, uint16_t offset, uint16_t *value)
{
    if (!value || (offset & 1) || offset >= sizeof(mac->regs))
        return false;
    if (offset >= 0x0f8 && offset <= 0x0fe) {
        *value = (uint16_t)(mac->timestamp_us >> ((offset - 0x0f8) * 8));
        return true;
    }
    if ((offset >= REG_RXSTAT_FIRST && offset <= REG_RXSTAT_LAST) ||
        (offset >= REG_CMDSTAT_FIRST && offset <= REG_CMDSTAT_LAST) ||
        offset == REG_RX_COUNT || offset == REG_TX_ERR_COUNT) {
        *value = R(offset);
        R(offset) = 0;  /* Read-to-clear statistics. */
        return true;
    }

    if (mac->radio) {
        switch (offset) {
        case 0: *value = 0x1440; return true;  /* MAC revision */
        case 0x15e: case 0x180: *value = 0; return true;  /* BB/RF ready */
        case 0x19c: case 0x214: {
            bool listening = !(R(0x03c) & 0x0300) && (R(REG_RXCNT) & 0x8000);
            *value = offset == 0x19c ? (listening ? 0x84 : 0x46) : (listening ? 1 : 9);
            return true;
        }
        case 0x03c: case 0x040: case 0x15c: case 0x290:
            *value = R(offset);
            return true;
        }
    }
    switch (offset) {
    case REG_IF: case REG_RXCNT: case REG_RXWRITE:
    case REG_RX_MAC0: case REG_RX_MAC1: case REG_RX_MAC2:
        break;
    default:
        if (!control_mask(mac, offset)) return false;
    }
    *value = R(offset);
    return true;
}

uint16_t HG_WifiMacRead16(HG_WifiMac *mac, uint16_t offset)
{
    uint16_t value;
    if (!HG_WifiMacTryRead16(mac, offset, &value)) {
        fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED read address=0x%08x width=2\n",
                HG_WIFI_REG_BASE + offset);
        abort();
    }
    return value;
}

bool HG_WifiMacWrite16(HG_WifiMac *mac, uint16_t offset, uint16_t value)
{
    if ((offset & 1) || offset >= sizeof(mac->regs))
        return false;
    switch (offset) {
    case REG_RX_MAC0: case REG_RX_MAC1: case REG_RX_MAC2:
        return true;  /* Hardware-owned address diagnostics. */
    case REG_IF:
        R(REG_IF) &= ~value;
        return true;
    case REG_RXCNT:
        R(offset) = value;
        if (value & 1) R(REG_RXWRITE) = R(REG_RXLATCH);
        return true;
    }
    if (mac->radio) {
        switch (offset) {
        case 0x03c:  /* Wake completion raises IRQ11 only on a transition. */
            if (value & 2) {
                if (R(offset) & 0x200) R(REG_IF) |= 1u << 11;
                R(offset) &= ~0x0302;
            }
            return true;
        case 0x040:
            R(offset) = value;
            R(0x03c) = (value & 1) ? 0x200 : 0;
            return true;
        /* Request-enable changes alone never start a TX descriptor. */
        case 0x0ac: R(0x0b0) &= ~value; return true;
        case 0x0ae: R(0x0b0) |= value; return true;
        case 0x0b4: R(0x0b6) &= ~value; return true;
        case 0x290: R(offset) = value & 1; return true;
        case 0x158:
            R(offset) = value;
            switch (value & 0xf000) {
            case 0x5000: mac->bbp[value & 255] = (uint8_t)R(0x15a); return true;
            case 0x6000: R(0x15c) = mac->bbp[value & 255]; return true;
            default: return false;
            }
        case 0x17c:
            if ((value & 15) == 5 && !(R(0x17e) & 0xff00))
                HG_RadioSetChannel(mac->radio, (uint8_t)R(0x17e));
            /* fall through */
        case 0x15a: case 0x17e: case 0x184: case 0x160:
            R(offset) = value;
            return true;
        }
    }
    uint16_t mask = control_mask(mac, offset);
    if (!mask) return false;
    R(offset) = value & mask;
    return true;
}

bool HG_WifiMacIRQPending(const HG_WifiMac *mac)
{
    return (R(REG_IF) & R(REG_IE)) != 0;
}

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)(p[0] | (p[1] << 8));
}

bool HG_WifiMacReceive(HG_WifiMac *mac, const HG_RadioFrame *frame)
{
    /* The station delivers 802.11 beacons. Ring endpoints are byte addresses,
     * but the read and write cursors are word offsets within MAC RAM. */
    enum { HEADER = 12, BEACON_MAX = 0x92c };
    if (!(R(REG_RXCNT) & 0x8000) || frame->length < 36 ||
        frame->length > BEACON_MAX || get16(frame->data) != 0x80)
        return false;

    size_t begin = R(REG_RXBEGIN), end = R(REG_RXEND);
    if (begin < 0x4000 || end > 0x6000 || begin >= end || ((begin | end) & 3))
        return false;
    begin -= 0x4000;
    end -= 0x4000;
    size_t write = R(REG_RXWRITE) * 2u, read = R(REG_RXREAD) * 2u;
    if (write < begin || write >= end || read < begin || read >= end)
        return false;

    size_t size = (HEADER + frame->length + 3u) & ~3u;
    size_t capacity = end - begin;
    size_t used = (write + capacity - read) % capacity;
    if (size >= capacity - used) {
        mac->dropped++;
        increment_counter(mac, 0x1B4, 0);  /* RX buffer full */
        increment_counter(mac, REG_RX_COUNT, 0);
        return false;
    }

    bool bssid_match = true;
    for (unsigned i = 0; i < 6; i += 2) {
        if (get16(frame->data + 16 + i) != R(0x020 + i))
            bssid_match = false;
        R(REG_RX_MAC0 + i) = get16(frame->data + 10 + i);
    }
    uint8_t record[HEADER + BEACON_MAX];
    memset(record, 0, HEADER);
    put16(record, bssid_match ? 0x8001 : 1);
    put16(record + 6, 20);
    put16(record + 8, frame->length);
    put16(record + 10, 0x8080);  /* Provisional RSSI encoding */
    memcpy(record + HEADER, frame->data, frame->length);
    memset(record + HEADER + frame->length, 0, size - HEADER - frame->length);

    /* A record fits strictly inside the ring and can wrap at most once. */
    size_t first = size < end - write ? size : end - write;
    memcpy(mac->ram + write, record, first);
    memcpy(mac->ram + begin, record + first, size - first);
    R(REG_RXWRITE) = (uint16_t)((begin + (write - begin + size) % capacity) / 2);
    mac->timestamp_us = frame->timestamp_us;
    R(REG_IF) |= HG_WIFI_IRQ_RX_END;
    mac->accepted++;
    increment_counter(mac, 0x1B6, 8);
    increment_counter(mac, REG_RX_COUNT, 0);
    return true;
}

#define MAC_BEGIN UINT32_C(0x04804000)
#define REG_END   (HG_WIFI_REG_BASE + 2 * HG_WIFI_REG_COUNT)

static void *wifi_span(void *context, uint32_t address, uint32_t width)
{
    HG_WifiMac *mac = context;
    uint32_t offset = address - MAC_BEGIN;
    if (offset >= sizeof(mac->ram) || width > sizeof(mac->ram) - offset)
        return NULL;
    return mac->ram + offset;
}

static int wifi_transfer(HG_WifiMac *mac, uint32_t address, uint32_t width,
                         uint64_t *value, bool write)
{
    if (address >= HG_WIFI_REG_BASE && address < REG_END) {
        if (width != 2 || (address & 1))
            return 0;
        uint16_t offset = (uint16_t)(address - HG_WIFI_REG_BASE);
        if (write) {
            if (HG_WifiMacWrite16(mac, offset, (uint16_t)*value))
                return 1;
            fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED write address=0x%08x width=%u value=0x%04x\n",
                    address, width, (unsigned)(uint16_t)*value);
        } else {
            uint16_t word;
            if (HG_WifiMacTryRead16(mac, offset, &word)) {
                *value = word;
                return 1;
            }
            fprintf(stderr, "HG_WIFI_MMIO_UNSUPPORTED read address=0x%08x width=%u\n",
                    address, width);
        }
        return 0;
    }

    uint8_t *data = wifi_span(mac, address, width);
    if (!data || !width || width > sizeof(*value))
        return 0;
    if (!write)
        *value = 0;
    for (uint32_t i = 0; i < width; ++i) {
        if (write)
            data[i] = (uint8_t)(*value >> (8 * i));
        else
            *value |= (uint64_t)data[i] << (8 * i);
    }
    return 1;
}

static int wifi_read(void *context, uint32_t address, uint32_t width, uint64_t *result)
{
    return wifi_transfer(context, address, width, result, false);
}

static int wifi_write(void *context, uint32_t address, uint32_t width, uint64_t value)
{
    return wifi_transfer(context, address, width, &value, true);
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
