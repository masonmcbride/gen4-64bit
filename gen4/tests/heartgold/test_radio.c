#include "../../common/wireless/radio.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static HG_VirtualRadio radio;
static HG_DistributionStation station;

static void test_queue(void)
{
    HG_RadioFrame received;

    const uint8_t frame[] = {
        0x80, 0x00, 0x00, 0x00,
        0xff, 0xff, 0xff, 0xff,
        0xff, 0xff, 0x00, 0x09,
        0xbf, 0x12, 0x34, 0x56
    };

    assert(!HG_RadioReceive(&radio, &received));

    assert(HG_RadioSetChannel(&radio, 6));

    assert(!HG_RadioInject(&radio, 1, -40, frame, sizeof(frame), 1000));

    assert(HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), 2000));

    assert(HG_RadioReceive(&radio, &received));

    assert(received.length == sizeof(frame));
    assert(received.channel == 6);
    assert(received.rssi_dbm == -40);
    assert(received.timestamp_us == 2000);
    assert(memcmp(received.data, frame, sizeof(frame)) == 0);

    assert(!HG_RadioReceive(&radio, &received));

    for (size_t i = 0; i < HG_RADIO_QUEUE_SIZE; ++i)
        assert(HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), i));

    assert(!HG_RadioInject(&radio, 6, -40, frame, sizeof(frame), 999));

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

    puts("PASS: virtual radio channel filtering");
    puts("PASS: byte-exact frame delivery");
    puts("PASS: FIFO ordering and overflow handling");
}

static void receive_beacon(unsigned slot, HG_RadioFrame *frame)
{
    uint64_t time = (uint64_t)slot * HG_STATION_INTERVAL_US;
    assert(HG_StationTick(&station, &radio, time));
    assert(HG_RadioReceive(&radio, frame));
    assert(frame->channel == 7);
    assert(frame->timestamp_us == time);
}

static void test_station(void)
{
    HG_RadioFrame frame;
    assert(HG_RadioSetChannel(&radio, 1));
    assert(!HG_StationTick(&station, &radio, 0));
    assert(!HG_RadioReceive(&radio, &frame));
    puts("PASS: station invisible on wrong channel");

    assert(HG_RadioSetChannel(&radio, 7));
    for (unsigned i = 1; i <= 20; ++i) {
        receive_beacon(i, &frame);
        assert(!HG_StationTick(&station, &radio, i * HG_STATION_INTERVAL_US));
        const HG_RadioFrame *original = &station.frames[i % 10];
        assert(frame.length == original->length);
        assert(memcmp(frame.data + 32, original->data + 32, frame.length - 32) == 0);
    }
    assert(station.transmitted == 21);
    assert(station.received == 20);

    puts("PASS: loaded all ten Arceus frames");
    puts("PASS: 10.24 ms broadcast interval");
    puts("PASS: repeated distribution cycles");
    puts("PASS: distribution payload preserved");
}

static void test_mac(void)
{
    static HG_WifiMac mac;
    HG_RadioFrame frame;
    HG_WifiMacReset(&mac);
    uint16_t unsupported = 0x5a5a;
    assert(!HG_WifiMacTryRead16(&mac, 0x158, &unsupported));
    assert(unsupported == 0x5a5a);
    assert(!HG_WifiMacTryRead16(&mac, 0x011, &unsupported));
    assert(!HG_WifiMacTryRead16(&mac, 0x1000, &unsupported));
    G32_Device device = HG_WifiGuest32Device(&mac);
    uint64_t mmio = 0;
    assert(!device.read(device.context, 0x04808158, 2, &mmio));
    assert(!device.read(device.context, 0x04808010, 4, &mmio));
    assert(!device.span(device.context, 0x04808010, 2));
    assert(!device.span(device.context, 0x04805fff, 2));
    assert(!device.span(device.context, 0x04804000, UINT32_MAX));
    assert(!device.write(device.context, 0x04804000, 0, 1));
    assert(!device.write(device.context, 0x04808011, 2, 1));
    assert(!device.read(device.context, 0x04804000, 9, &mmio));
    assert(device.write(device.context, 0x04805ff8, 8, UINT64_C(0x8070605040302010)));
    assert(device.read(device.context, 0x04805ff8, 8, &mmio));
    assert(mmio == UINT64_C(0x8070605040302010));
    assert(device.span(device.context, 0x04804000, 0x2000) == mac.ram);
    assert(device.write(device.context, 0x04804000, 4, 0x12345678));
    assert(device.read(device.context, 0x04804000, 4, &mmio));
    assert(mmio == 0x12345678);
    assert(device.write(device.context, 0x04808012, 2, 1));
    assert(device.read(device.context, 0x04808012, 2, &mmio) && mmio == 1);
    /* The ARM7 device attaches a channel and hardware-specific masks. */
    static const uint16_t masks[HG_WIFI_REG_COUNT] = { [3] = 0x003f };
    mac.masks = masks;
    mac.radio = &radio;
    mmio = UINT64_MAX;
    assert(device.write(&mac, 0x04808006, 2, 0xffff));
    assert(device.read(&mac, 0x04808006, 2, &mmio) && mmio == 0x3f);
    assert(!device.write(&mac, 0x04808007, 2, 0));
    assert(!HG_WifiMacWrite16(&mac, 0x1000, 0));
    assert(HG_WifiMacWrite16(&mac, 0x040, 1));
    assert(HG_WifiMacRead16(&mac, 0x03c) == 0x200);
    assert(HG_WifiMacWrite16(&mac, 0x03c, 2));
    assert(HG_WifiMacRead16(&mac, 0x010) == (1 << 11));
    assert(HG_WifiMacWrite16(&mac, 0x15a, 0x1234));
    assert(HG_WifiMacWrite16(&mac, 0x158, 0x50fe));
    assert(HG_WifiMacWrite16(&mac, 0x158, 0x60fe));
    assert(HG_WifiMacRead16(&mac, 0x15c) == 0x34);
    assert(HG_WifiMacWrite16(&mac, 0x17e, 13));
    assert(HG_WifiMacWrite16(&mac, 0x17c, 5));
    assert(radio.channel == 13);
    HG_WifiMacReset(&mac);

    assert(HG_RadioSetChannel(&radio, 7));
    /* Original InitRxCtrl mode 2 configuration. */
    assert(HG_WifiMacWrite16(&mac, 0x030, 0x8000));
    assert(HG_WifiMacWrite16(&mac, 0x050, 0x4BFC));
    assert(HG_WifiMacWrite16(&mac, 0x052, 0x5F60));
    assert(HG_WifiMacWrite16(&mac, 0x056, 0x05FE));
    assert(HG_WifiMacWrite16(&mac, 0x05A, 0x05FE));
    assert(HG_WifiMacWrite16(&mac, 0x030, 0x8001));

    assert(HG_WifiMacRead16(&mac, 0x054) == 0x05FE);

    receive_beacon(0, &frame);
    assert(HG_WifiMacReceive(&mac, &frame));

    assert(mac.ram[0xBFC] == 1);

    assert(memcmp(mac.ram + 0xBFC + 12, frame.data, frame.length) == 0);

    unsigned expected =
        0x05FE + ((12 + frame.length + 3) & ~3u) / 2;

    assert(HG_WifiMacRead16(&mac, 0x054) == expected);
    assert(HG_WifiMacRead16(&mac, 0x010) == 1);
    assert(!HG_WifiMacIRQPending(&mac));

    puts("PASS: Arceus beacon delivered to MAC memory");
    puts("PASS: hardware receive cursor advancement");

    assert(HG_WifiMacWrite16(&mac, 0x012, 1));
    assert(HG_WifiMacIRQPending(&mac));

    assert(HG_WifiMacWrite16(&mac, 0x010, 1));
    assert(!HG_WifiMacIRQPending(&mac));

    puts("PASS: interrupt masking and acknowledgement");

    /* Repeat receptions to exercise ring wrapping. */
    for (unsigned i = 1; i <= 100; ++i) {
        uint16_t cursor =
            HG_WifiMacRead16(&mac, 0x054);

        assert(HG_WifiMacWrite16(&mac, 0x05A, cursor));

        receive_beacon(i, &frame);
        assert(HG_WifiMacReceive(&mac, &frame));

        assert(HG_WifiMacWrite16(&mac, 0x010, 1));

        cursor = HG_WifiMacRead16(&mac, 0x054);
        assert(cursor >= 0x05FE && cursor < 0x0FB0);
    }

    assert(mac.accepted == 101);
    assert(mac.dropped == 0);

    puts("PASS: receive ring wrapping");
    puts("PASS: 101 Arceus beacon receptions");
}

int main(int argc, char **argv)
{
    assert(argc >= 2);
    assert(HG_RadioInit(&radio));
    if (strcmp(argv[1], "virtual_radio") == 0) {
        assert(argc == 2);
        test_queue();
    } else {
        assert(argc == 3);
        assert(HG_StationLoad(&station, argv[2], 0));
        if (strcmp(argv[1], "distribution_station") == 0)
            test_station();
        else {
            assert(strcmp(argv[1], "wifi_mac") == 0);
            test_mac();
        }
    }
    HG_RadioDestroy(&radio);
    return 0;
}
