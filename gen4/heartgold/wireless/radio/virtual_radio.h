#ifndef HG_VIRTUAL_RADIO_H
#define HG_VIRTUAL_RADIO_H

#include <stdint.h>
#include <stddef.h>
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

bool HG_RadioInit(HG_VirtualRadio *radio);
void HG_RadioDestroy(HG_VirtualRadio *radio);

bool HG_RadioSetChannel(
    HG_VirtualRadio *radio,
    uint8_t channel
);

bool HG_RadioInject(
    HG_VirtualRadio *radio,
    uint8_t channel,
    int8_t rssi_dbm,
    const void *data,
    size_t length,
    uint64_t timestamp_us
);

bool HG_RadioReceive(
    HG_VirtualRadio *radio,
    HG_RadioFrame *frame
);

#endif
