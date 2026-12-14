#include "../../heartgold/wireless/radio/distribution_station.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static HG_VirtualRadio radio;
static HG_DistributionStation station;

int main(int argc, char **argv)
{
    assert(argc == 2);
    HG_RadioFrame frame;

    assert(HG_RadioInit(&radio));

    assert(HG_StationLoad(
        &station,
        argv[1],
        0
    ));

    assert(HG_RadioSetChannel(&radio, 1));
    assert(!HG_StationTick(&station, &radio, 0));
    assert(!HG_RadioReceive(&radio, &frame));

    puts("PASS: station invisible on wrong channel");

    /* wireless/radio/encode_distribution.py broadcasts this fixture on channel 7. */
    assert(HG_RadioSetChannel(&radio, 7));

    for (unsigned i = 1; i <= 20; ++i) {
        uint64_t t =
            i * HG_STATION_INTERVAL_US;

        assert(HG_StationTick(&station, &radio, t));
        assert(HG_RadioReceive(&radio, &frame));

        assert(frame.channel == 7);
        assert(frame.timestamp_us == t);

        assert(!HG_StationTick(&station, &radio, t));

        HG_RadioFrame *original =
            &station.frames[i % 10];

        assert(frame.length == original->length);

        assert(memcmp(
            frame.data + 32,
            original->data + 32,
            frame.length - 32
        ) == 0);
    }

    assert(station.transmitted == 21);
    assert(station.received == 20);

    puts("PASS: loaded all ten Arceus frames");
    puts("PASS: 10.24 ms broadcast interval");
    puts("PASS: repeated distribution cycles");
    puts("PASS: distribution payload preserved");

    HG_RadioDestroy(&radio);
    return 0;
}
