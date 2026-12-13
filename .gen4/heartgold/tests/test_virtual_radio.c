#include "../hardware_drivers/wireless/radio/virtual_radio.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static HG_VirtualRadio radio;

int main(void)
{
    HG_RadioFrame received;

    const uint8_t frame[] = {
        0x80, 0x00, 0x00, 0x00,
        0xff, 0xff, 0xff, 0xff,
        0xff, 0xff, 0x00, 0x09,
        0xbf, 0x12, 0x34, 0x56
    };

    assert(HG_RadioInit(&radio));
    assert(!HG_RadioReceive(&radio, &received));

    assert(HG_RadioSetChannel(&radio, 6));

    assert(!HG_RadioInject(
        &radio, 1, -40, frame, sizeof(frame), 1000
    ));

    assert(HG_RadioInject(
        &radio, 6, -40, frame, sizeof(frame), 2000
    ));

    assert(HG_RadioReceive(&radio, &received));

    assert(received.length == sizeof(frame));
    assert(received.channel == 6);
    assert(received.rssi_dbm == -40);
    assert(received.timestamp_us == 2000);
    assert(memcmp(received.data, frame, sizeof(frame)) == 0);

assert(!HG_RadioReceive(&radio, &received));

    for (size_t i = 0; i < HG_RADIO_QUEUE_SIZE; ++i)
        assert(HG_RadioInject(
            &radio, 6, -40, frame, sizeof(frame), i
        ));

    assert(!HG_RadioInject(
        &radio, 6, -40, frame, sizeof(frame), 999
    ));

    assert(radio.dropped == 1);

    for (size_t i = 0; i < HG_RADIO_QUEUE_SIZE; ++i) {
        assert(HG_RadioReceive(&radio, &received));
        assert(received.timestamp_us == i);
    }

    assert(!HG_RadioReceive(&radio, &received));

    assert(HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), 1000));
    assert(HG_RadioSetChannel(&radio, 6));
    assert(HG_RadioReceive(&radio, &received));
    assert(HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), 1001));
    assert(!HG_RadioSetChannel(&radio, 0));
    assert(radio.count == 1);
    assert(HG_RadioSetChannel(&radio, 1));
    assert(!HG_RadioReceive(&radio, &received));
    assert(radio.dropped == 2);
    assert(!HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), 1002));
    assert(HG_RadioSetChannel(&radio, 6));
    assert(!HG_RadioReceive(&radio, &received));

    HG_RadioDestroy(&radio);

    puts("PASS: virtual radio channel filtering");
    puts("PASS: byte-exact frame delivery");
    puts("PASS: FIFO ordering and overflow handling");

    return 0;
}
