from pathlib import Path
import re
import subprocess
import tempfile

root = Path.cwd()
src = root / "upstream/pokeheartgold/sub/lib/src"
header = (
    root / "upstream/pokeheartgold/sub/include/wl_internal.h"
).read_text()


def structure(name):
    pattern = (
        r"typedef struct " + name +
        r"\s*\{.*?\}\s*" + name + r"\s*;"
    )
    match = re.search(pattern, header, re.S)
    assert match, name
    return match.group()


def function(filename, name):
    text = (src / filename).read_text()

    match = re.search(
        r"^void " + name + r"\([^;]*?\)\s*\{",
        text, re.M
    )

    assert match, name

    start = match.start()
    pos = match.end()
    depth = 1

    while depth:
        if text[pos] == "{":
            depth += 1
        elif text[pos] == "}":
            depth -= 1
        pos += 1

    return text[start:pos]


types = "\n".join(
    structure(name) for name in (
        "WlRateSet",
        "WlRxFrame",
        "WlBeaconBody",
        "WlElements",
        "WlBssDesc",
        "WlCmdCfm",
        "WlMlmeScanCfm",
        "WlBss",
    )
)

fixture = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef volatile uint16_t vu16;
'''

helpers = r'''
#define WL_RX_BODY(frame, type) \
    ((type *)((WlRxFrame *)(frame) + 1))

static struct {
    WlBss bss;
    struct {
        u16 state;
        struct {
            struct {
                u16 cfmSpace;
            } scan;
        } work;

        struct {
            struct {
                u16 knownBssidCount;
                u16 knownBssid[16][3];
            } *scan;
            struct {
                u16 channel;
            } *join;
        } req;

        struct {
            WlMlmeScanCfm *scan;
        } cfm;
    } mlme;
} work;

#define WlMlme __typeof__(work.mlme)
#define WlWork __typeof__(work)
#define wlWork (&work)
#define wlWorkPlain (&work)

static const u16 null_address[3] = {0};
#define NULL_ADRS null_address

static u8 WL_ReadByte(const void *p)
{
    return *(const u8 *)p;
}

static void WL_WriteByte(void *p, u32 value)
{
    *(u8 *)p = (u8)value;
}

static void __VENEER_MIi_CpuClear16(
    u32 value, void *p, u32 size)
{
    assert(value == 0);
    memset(p, 0, size);
}

#define __VENEER_MIi_CpuClear32 \
    __VENEER_MIi_CpuClear16

static int MatchMacAdrs(
    const u16 *a, const u16 *b)
{
    return memcmp(a, b, 6) == 0;
}

static void WSetMacAdrs1(
    u16 *dest, const u16 *src)
{
    memcpy(dest, src, 6);
}

static int WCheckSSID(
    u32 length, const u8 *ssid)
{
    (void)ssid;
    return length == 0;
}

static void WElement2RateSet(
    const u8 *element, WlRateSet *rates)
{
    rates->basic = 0;
    rates->supported = 0;

    for (unsigned i = 0; i < element[1]; ++i) {
        u8 rate = element[2 + i];
        unsigned value = rate & 127;

        assert(value == 2 || value == 4);

        u16 bit = value == 2 ? 1 : 2;

        rates->supported |= bit;

        if (rate & 128)
            rates->basic |= bit;
    }
}

static void ClearTimeOut(void)
{
    abort();
}

static void AddTask(int priority, u32 index)
{
    (void)priority;
    (void)index;
    abort();
}
'''

test = r'''
static union {
    WlRxFrame frame;
    u8 bytes[4096];
} storage;

static union {
    WlMlmeScanCfm cfm;
    u8 bytes[4096];
} result;

static unsigned read16(const u8 *p)
{
    return p[0] | ((unsigned)p[1] << 8);
}

static unsigned read32(const u8 *p)
{
    return read16(p) | (read16(p + 2) << 16);
}

int main(int argc, char **argv)
{
    const char *station = argc > 1 ? argv[1] : "local-runtime/distributions/beacons";
    unsigned expected_id = argc > 2 ? strtoul(argv[2], NULL, 0) : 0x4a07;
    _Static_assert(
        sizeof(WlRxFrame) == 44,
        "Original RX frame size"
    );

    _Static_assert(
        offsetof(WlRxFrame, frameCtrl) == 20,
        "Original 802.11 header offset"
    );

    _Static_assert(
        sizeof(WlBssDesc) == 64,
        "Original scan descriptor size"
    );

    __typeof__(*work.mlme.req.scan) request = {0};
    __typeof__(*work.mlme.req.join) join = {0};

    /* Match the generated Arceus fixture; verify the original parser below. */
    join.channel = 7;

    work.mlme.req.scan = &request;
    work.mlme.req.join = &join;

    work.bss.channel = 7;
    work.bss.bssid[0] = 0xffff;
    work.bss.rateSet.basic = 3;
    work.bss.rateSet.supported = 3;

    for (unsigned i = 0; i < 10; ++i) {
        char path[256];

        snprintf(
            path, sizeof(path),
            "%s/%02u%s.bin",
            station, i, i == 9 ? "-title" : ""
        );

        FILE *f = fopen(path, "rb");
        assert(f);

        memset(&storage, 0, sizeof(storage));

        WlRxFrame *frame = &storage.frame;

        size_t length = fread(
            storage.bytes + offsetof(WlRxFrame, frameCtrl),
            1, 2048, f
        );

        assert(!ferror(f));
        fclose(f);

        assert(length >= 36);
        assert(frame->frameCtrl == 0x0080);

        frame->length = length - 24;
        frame->frameLength = length;
        frame->status = 1;
        frame->rssi = 0x80;

        WlBeaconBody *body =
            WL_RX_BODY(frame, WlBeaconBody);

        WlElements elements = {0};

        elements.elements = body->elements;
        elements.length = frame->length - 12;
        elements.match = 3;
        elements.found = 0x38;
        elements.rxStatus = frame->status;
        elements.capaInfo = body->capaInfo;

        /* Original Nintendo information-element parser. */
        ElementChecker(&elements);

        assert(elements.gameInfo);
        assert(elements.found & 0x400);
        assert(elements.match & 1);
        assert(elements.match & 8);
        assert(elements.channel == 7);

        memset(&result, 0, sizeof(result));

        work.mlme.state = 0x13;
        work.mlme.work.scan.cfmSpace = 512;
        work.mlme.cfm.scan = &result.cfm;

        /* Original Nintendo scan descriptor construction. */
        RxProbeResFrame(frame, &elements);

        assert(result.cfm.bssCount == 1);

        WlBssDesc *desc =
            (WlBssDesc *)result.cfm.bssDesc;

        assert(desc->gameInfoLength == 128);
        assert(desc->channel == 7);

        assert(memcmp(
            desc->data,
            elements.gameInfo + 10,
            128
        ) == 0);

        assert(read32(desc->data + 4) == 0x400318);
        assert(read16(desc->data + 16) == expected_id);

        unsigned index = read16(desc->data + 18);

        assert(index == (i == 9 ? 0xffff : i));

        printf(
            "PASS: original scan parser frame %u "
            "GGID=%08x ID=%04x index=%04x\n",
            i,
            read32(desc->data + 4),
            read16(desc->data + 16),
            index
        );
    }

    puts("PASS: Nintendo vendor element recognized");
    puts("PASS: all ten scan descriptors generated");
    puts("PASS: all 128 game-information bytes preserved");

    return 0;
}
'''

code = (
    fixture + types + helpers
    + function("wl_rx_deauth.c", "ElementChecker")
    + function("wl_rx_probe_res.c", "RxProbeResFrame")
    + test
)

with tempfile.TemporaryDirectory() as directory:
    directory = Path(directory)

    generated = directory / "test_original_beacon.c"
    executable = directory / "test_original_beacon"

    generated.write_text(code)

    subprocess.run([
        "clang",
        "-std=gnu11",
        "-O2",
        "-fsanitize=address,undefined",
        str(generated),
        "-o", str(executable)
    ], check=True)

    for station, data_id in (('beacons', '0x4a07'), ('beacons-raikou-shinsegae', '0x9900'), ('beacons-raikou-cgv', '0x1acc')):
        subprocess.run([str(executable), str(root / 'local-runtime/distributions' / station), data_id], check=True)
