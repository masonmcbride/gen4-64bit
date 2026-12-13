#include "../hardware_drivers/wireless/radio/wifi_mac.h"
#include "../hardware_drivers/wireless/radio/wifi_guest32.h"
#include "../hardware_drivers/wireless/radio/distribution_station.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static HG_WifiMac mac;
static HG_VirtualRadio radio;
static HG_DistributionStation station;

int main(void)
{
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
    assert(device.span(device.context, 0x04804000, 0x2000) == mac.ram);
    assert(device.write(device.context, 0x04804000, 4, 0x12345678));
    assert(device.read(device.context, 0x04804000, 4, &mmio));
    assert(mmio == 0x12345678);
    assert(device.write(device.context, 0x04808012, 2, 1));
    assert(device.read(device.context, 0x04808012, 2, &mmio) && mmio == 1);
    HG_WifiMacReset(&mac);


    assert(HG_RadioInit(&radio));
    /* Match the channel advertised by the generated Arceus beacon fixture. */
    assert(HG_RadioSetChannel(&radio, 7));

    assert(HG_StationLoad(
        &station,
        "local-runtime/distributions/beacons",
        0
    ));

    /* Original InitRxCtrl mode 2 configuration. */
    assert(HG_WifiMacWrite16(&mac, 0x030, 0x8000));
    assert(HG_WifiMacWrite16(&mac, 0x050, 0x4BFC));
    assert(HG_WifiMacWrite16(&mac, 0x052, 0x5F60));
    assert(HG_WifiMacWrite16(&mac, 0x056, 0x05FE));
    assert(HG_WifiMacWrite16(&mac, 0x05A, 0x05FE));
    assert(HG_WifiMacWrite16(&mac, 0x030, 0x8001));

    assert(HG_WifiMacRead16(&mac, 0x054) == 0x05FE);

    assert(HG_StationTick(&station, &radio, 0));
    assert(HG_RadioReceive(&radio, &frame));
    assert(HG_WifiMacReceive(&mac, &frame));

    assert(mac.ram[0xBFC] == 1);

    assert(memcmp(
        mac.ram + 0xBFC + 12,
        frame.data,
        frame.length
    ) == 0);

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

        assert(HG_StationTick(
            &station, &radio,
            i * HG_STATION_INTERVAL_US
        ));

        assert(HG_RadioReceive(&radio, &frame));
        assert(HG_WifiMacReceive(&mac, &frame));

        assert(HG_WifiMacWrite16(&mac, 0x010, 1));

        cursor = HG_WifiMacRead16(&mac, 0x054);
        assert(cursor >= 0x05FE && cursor < 0x0FB0);
    }

    assert(mac.accepted == 101);
    assert(mac.dropped == 0);

    puts("PASS: receive ring wrapping");
    puts("PASS: 101 Arceus beacon receptions");

    HG_RadioDestroy(&radio);
    return 0;
}
