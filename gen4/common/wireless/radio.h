#ifndef HG_RADIO_H
#define HG_RADIO_H

#include "../guest32/guest32.h"
#include <stdbool.h>
#include <pthread.h>

#define HG_RADIO_FRAME_MAX 4096
#define HG_RADIO_QUEUE_SIZE 64

typedef struct {
    uint64_t timestamp_us;
    uint16_t length;
    uint8_t channel;
    int8_t rssi_dbm;
    uint8_t data[HG_RADIO_FRAME_MAX];
} HG_RadioFrame;

typedef struct {
    pthread_mutex_t mutex;
    HG_RadioFrame frames[HG_RADIO_QUEUE_SIZE];
    size_t head;
    size_t count;
    uint64_t dropped;
    uint8_t channel;
} HG_VirtualRadio;

#define HG_STATION_FRAME_COUNT 10
#define HG_STATION_INTERVAL_US 10240

typedef struct {
    HG_RadioFrame frames[HG_STATION_FRAME_COUNT];
    uint64_t start_us;
    uint64_t next_slot;
    uint64_t transmitted;
    uint64_t received;
} HG_DistributionStation;

#define HG_WIFI_RAM_SIZE 0x2000
#define HG_WIFI_REG_BASE UINT32_C(0x04808000)
#define HG_WIFI_REG_COUNT 0x800
#define HG_WIFI_IRQ_RX_END 0x0001

typedef struct {
    uint8_t ram[HG_WIFI_RAM_SIZE];
    uint16_t regs[HG_WIFI_REG_COUNT];
    uint64_t timestamp_us;
    uint64_t accepted;
    uint64_t dropped;
    /* The ARM7 driver attaches the RF device and its writable register masks. */
    HG_VirtualRadio *radio;
    const uint16_t *masks;
    uint8_t bbp[256];
} HG_WifiMac;

bool HG_RadioInit(HG_VirtualRadio *radio);
void HG_RadioDestroy(HG_VirtualRadio *radio);
bool HG_RadioSetChannel(HG_VirtualRadio *radio, uint8_t channel);
bool HG_RadioInject(HG_VirtualRadio *radio, uint8_t channel, int8_t rssi_dbm,
                    const void *data, size_t length, uint64_t timestamp_us);
bool HG_RadioReceive(HG_VirtualRadio *radio, HG_RadioFrame *frame);

bool HG_StationLoad(HG_DistributionStation *station, const char *directory, uint64_t start_us);
bool HG_StationTick(HG_DistributionStation *station, HG_VirtualRadio *radio, uint64_t now_us);

void HG_WifiMacReset(HG_WifiMac *mac);
bool HG_WifiMacReceive(HG_WifiMac *mac, const HG_RadioFrame *frame);
bool HG_WifiMacIRQPending(const HG_WifiMac *mac);
G32_Device HG_WifiGuest32Device(HG_WifiMac *mac);

/* Unsupported registers must not look like zero-valued hardware.
 * The convenience reader terminates with the rejected offset. */
bool HG_WifiMacTryRead16(HG_WifiMac *mac, uint16_t offset, uint16_t *value);
uint16_t HG_WifiMacRead16(HG_WifiMac *mac, uint16_t offset);
bool HG_WifiMacWrite16(HG_WifiMac *mac, uint16_t offset, uint16_t value);

#endif
