#include "virtual_radio.h"
#include <string.h>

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

bool HG_RadioSetChannel(
    HG_VirtualRadio *radio,
    uint8_t channel)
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

bool HG_RadioInject(
    HG_VirtualRadio *radio,
    uint8_t channel,
    int8_t rssi_dbm,
    const void *data,
    size_t length,
    uint64_t timestamp_us)
{
    if (!data || !length || length > HG_RADIO_FRAME_MAX)
        return false;

    pthread_mutex_lock(&radio->mutex);

    if (channel != radio->channel) {
        pthread_mutex_unlock(&radio->mutex);
        return false;
    }

    if (radio->count == HG_RADIO_QUEUE_SIZE) {
        radio->dropped++;
        pthread_mutex_unlock(&radio->mutex);
        return false;
    }

    size_t index =
        (radio->head + radio->count) % HG_RADIO_QUEUE_SIZE;

    HG_RadioFrame *frame = &radio->frames[index];

    frame->timestamp_us = timestamp_us;
    frame->channel = channel;
    frame->rssi_dbm = rssi_dbm;
    frame->length = (uint16_t)length;

    memcpy(frame->data, data, length);

    radio->count++;

    pthread_mutex_unlock(&radio->mutex);

    return true;
}

bool HG_RadioReceive(
    HG_VirtualRadio *radio,
    HG_RadioFrame *frame)
{
    if (!frame)
        return false;

    pthread_mutex_lock(&radio->mutex);

    if (!radio->count) {
        pthread_mutex_unlock(&radio->mutex);
        return false;
    }

    *frame = radio->frames[radio->head];

    radio->head =
        (radio->head + 1) % HG_RADIO_QUEUE_SIZE;

    radio->count--;

    pthread_mutex_unlock(&radio->mutex);

    return true;
}
