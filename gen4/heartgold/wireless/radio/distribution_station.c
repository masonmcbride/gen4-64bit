#include "distribution_station.h"
#include <stdio.h>
#include <string.h>

bool HG_StationLoad(
    HG_DistributionStation *station,
    const char *directory,
    uint64_t start_us)
{
    memset(station, 0, sizeof(*station));

    station->start_us = start_us;

    for (unsigned i = 0; i < HG_STATION_FRAME_COUNT; ++i) {
        char path[4096];

        int n = snprintf(
            path, sizeof(path),
            "%s/%02u%s.bin",
            directory, i, i == 9 ? "-title" : ""
        );

        if (n < 0 || (size_t)n >= sizeof(path))
            return false;

        FILE *file = fopen(path, "rb");

        if (!file)
            return false;

        HG_RadioFrame *frame = &station->frames[i];

        size_t size = fread(
            frame->data, 1,
            sizeof(frame->data), file
        );

        bool valid =
            !ferror(file) &&
            feof(file) &&
            size >= 36 &&
            size < sizeof(frame->data);

        fclose(file);

        if (!valid)
            return false;

        if (frame->data[0] != 0x80)
            return false;

        frame->length = (uint16_t)size;
        /* Derive the RF channel from the beacon's DS Parameter Set.
         * Reject malformed or contradictory channel declarations. */
        unsigned channel = 0;
        size_t pos = 36;

        while (pos + 2 <= size) {
            unsigned tag = frame->data[pos++];
            unsigned len = frame->data[pos++];

            if (pos + len > size)
                return false;

            if (tag == 3) {
                if (len != 1)
                    return false;

                unsigned ch = frame->data[pos];

                if (ch < 1 || ch > 14)
                    return false;

                if (channel && channel != ch)
                    return false;

                channel = ch;
            }

            pos += len;
        }

        if (pos != size || !channel)
            return false;

        if (i && channel != station->frames[0].channel)
            return false;

        frame->channel = (uint8_t)channel;
        frame->rssi_dbm = -40;
    }

    return true;
}

bool HG_StationTick(
    HG_DistributionStation *station,
    HG_VirtualRadio *radio,
    uint64_t now_us)
{
    if (now_us < station->start_us)
        return false;

    uint64_t slot =
        (now_us - station->start_us)
        / HG_STATION_INTERVAL_US;

    if (slot < station->next_slot)
        return false;

    station->next_slot = slot + 1;

    HG_RadioFrame frame =
        station->frames[slot % HG_STATION_FRAME_COUNT];

    uint64_t timestamp =
        slot * HG_STATION_INTERVAL_US;

    uint16_t sequence =
        (uint16_t)((slot & 0xfff) << 4);

    frame.data[22] = (uint8_t)sequence;
    frame.data[23] = (uint8_t)(sequence >> 8);

    for (unsigned i = 0; i < 8; ++i)
        frame.data[24 + i] =
            (uint8_t)(timestamp >> (i * 8));

    station->transmitted++;

    bool delivered = HG_RadioInject(
        radio,
        frame.channel,
        frame.rssi_dbm,
        frame.data,
        frame.length,
        station->start_us + timestamp
    );

    if (delivered)
        station->received++;

    return delivered;
}
