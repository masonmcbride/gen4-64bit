from pathlib import Path
import tempfile
import subprocess

root = Path.cwd()

source = (
    root / "upstream/pokeheartgold/sub/lib/src/wl_intr_rx_end.c"
).read_text()

# Adapt hardware accesses in a temporary test copy only.
replacements = {
    'WL_REG(0x010) = 1;':
        'HG_WifiMacWrite16(&mac, 0x010, 1);',

    '(u16 *)(0x04804000 + current * 2)':
        '(u16 *)(mac.ram + current * 2)',

    '*(u16 *)((u8 *)0x04804000 + current * 2)':
        '*(u16 *)(mac.ram + current * 2)',

    '*(u16 *)(next + 6)':
        '*(u16 *)(mac.ram + next - 0x04804000 + 6)',

    '*(u16 *)(next - bss->rxBufSize + 6)':
        '*(u16 *)(mac.ram + next - 0x04804000 - bss->rxBufSize + 6)',

    '*(vu16 *)0x04805F7E':
        '*(vu16 *)(mac.ram + 0x1F7E)',
}

for old, new in replacements.items():
    assert source.count(old) == 1, old
    source = source.replace(old, new)

source = "\n".join(
    line for line in source.splitlines()
    if not line.startswith("#include")
    and not line.startswith("#pragma")
)

fixture = r'''
#include "wifi_mac.h"
#include "distribution_station.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef volatile uint16_t vu16;
typedef void (*OSAlarmHandler)(void *);

static HG_WifiMac mac;
static HG_VirtualRadio radio;
static HG_DistributionStation station;

typedef struct {
    u16 mode;
    u16 state;
    u16 rxBufSize;
    u32 rxDropCount;
} WlBss;

typedef struct {
    u16 readIndex;
    u16 lastMpSeqCtrl;
} WlRxCtrl;

typedef struct {
    WlBss bss;
    WlRxCtrl rxCtrl;
    u32 hwWorkarounds;
    u32 counter[32];
    int ksidAlarm;
    struct {
        struct {
            struct {
                unsigned nullKeyMode;
            } bits;
        } flags;
    } param;
} WlWork;

static WlWork work;

#define wlWorkPlain (&work)
#define WL_REG(offset) mac.regs[(offset) / 2]

static unsigned tasks;

static u16 *AdjustRingPointer(u16 *p)
{
    unsigned char *addr = (unsigned char *)p;

    if (addr >= mac.ram + 0x1F60)
        addr -= work.bss.rxBufSize;

    return (u16 *)addr;
}

static void AddTask(unsigned priority, unsigned task)
{
    assert(priority == 0);
    assert(task == 15);
    tasks++;
}

/* These paths are outside this beacon-only test.
 * Fail loudly if the original driver unexpectedly uses them.
 */
#define WUpdateCounter() ((void)0)
#define CheckKeyTxEnd() 0u
#define SetFatalErr(...) abort()
#define __VENEER_OS_CancelAlarm(...) abort()
#define __VENEER_OS_SetAlarm(...) abort()
#define __VENEER__ll_udiv(a,b) ((a)/(b))

'''

test = r'''
int main(void)
{
    HG_RadioFrame frame;

    HG_WifiMacReset(&mac);

    assert(HG_RadioInit(&radio));
    /* tools/radio/encode_distribution.py uses channel 7. */
    assert(HG_RadioSetChannel(&radio, 7));

    assert(HG_StationLoad(
        &station,
        "local-runtime/distributions/beacons",
        0
    ));

    work.bss.mode = 2;
    work.bss.rxBufSize = 0x1F60 - 0xBFC;
    work.rxCtrl.readIndex = 0x05FE;
    work.rxCtrl.lastMpSeqCtrl = 0xFFFF;

    HG_WifiMacWrite16(&mac, 0x030, 0x8000);
    HG_WifiMacWrite16(&mac, 0x050, 0x4BFC);
    HG_WifiMacWrite16(&mac, 0x052, 0x5F60);
    HG_WifiMacWrite16(&mac, 0x056, 0x05FE);
    HG_WifiMacWrite16(&mac, 0x05A, 0x05FE);
    HG_WifiMacWrite16(&mac, 0x030, 0x8001);
    HG_WifiMacWrite16(&mac, 0x012, 1);

    unsigned wraps = 0;

    for (unsigned i = 0; i < 100; ++i) {
        uint16_t before = work.rxCtrl.readIndex;

        assert(HG_StationTick(
            &station, &radio,
            i * HG_STATION_INTERVAL_US
        ));

        assert(HG_RadioReceive(&radio, &frame));
        assert(HG_WifiMacReceive(&mac, &frame));
        assert(HG_WifiMacIRQPending(&mac));

        uint16_t expected =
            HG_WifiMacRead16(&mac, 0x054);

        /* Execute the original Nintendo implementation. */
        WlIntrRxEnd();

        assert(work.rxCtrl.readIndex == expected);
        assert(!HG_WifiMacIRQPending(&mac));

        u16 *packet =
            (u16 *)(mac.ram + before * 2);

        assert(packet[0] == 1);
        assert(*AdjustRingPointer(packet + 1) == expected);
        assert(*AdjustRingPointer(packet + 4) == frame.length);
        assert(*AdjustRingPointer(packet + 6) == 0x0080);

        assert(tasks == i + 1);
        assert(work.bss.rxDropCount == 0);

        if (expected < before)
            wraps++;

        /* Test fixture consumes the completed record.
         * Original task 15 is not executed by this test.
         */
        HG_WifiMacWrite16(&mac, 0x05A, expected);
    }

    assert(wraps > 0);

    puts("PASS: original Nintendo WlIntrRxEnd executed");
    puts("PASS: original driver advanced RX cursor");
    puts("PASS: original driver linked RX records");
    puts("PASS: original driver acknowledged interrupt");
    puts("PASS: original driver scheduled task 15");
    printf("PASS: %u receive ring wraps\n", wraps);
    puts("PASS: 100 Arceus beacons processed");

    HG_RadioDestroy(&radio);
    return 0;
}
'''

radio = root / "hardware_drivers/wireless/radio"

with tempfile.TemporaryDirectory() as directory:
    directory = Path(directory)
    generated = directory / "test_original_rx.c"
    executable = directory / "test_original_rx"

    generated.write_text(fixture + source + test)

    subprocess.run([
        "clang",
        "-std=c11",
        "-O2",
        "-pthread",
        "-fsanitize=address,undefined",
        "-I", str(radio),
        str(radio / "virtual_radio.c"),
        str(radio / "distribution_station.c"),
        str(radio / "wifi_mac.c"),
        str(generated),
        "-o", str(executable),
    ], check=True)

    subprocess.run([str(executable)], check=True)
