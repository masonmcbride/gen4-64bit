#include "platinum_wds.h"
#include "crypto/rc4.h"

#include <assert.h>
#include <string.h>

extern const u8 platinumWdsKeyPrefix[4];

static void MakeBeacon(WMBssDesc *beacon, const MATHCRC16Table *crc, const char *ssid, u16 group, u16 rssi)
{
    memset(beacon, 0, sizeof(*beacon));
    beacon->length = sizeof(*beacon) / 2;
    beacon->rssi = rssi;
    beacon->bssid[5] = 1;
    beacon->gameInfo.magicNumber = 1;
    beacon->gameInfo.ggid = 0x857;
    beacon->gameInfo.tgid = group;
    u8 payload[WDS_PAYLOAD_SIZE] = {0};
    memcpy(payload, ssid, strlen(ssid));
    memcpy(payload + 32, "SPOT000001", 10);
    memcpy(payload + 68, "sample", 6);
    payload[101] = 3;
    payload[102] = 2;
    u16 check = MATH_CalcCRC16(crc, payload, 110);
    payload[110] = (u8)check;
    payload[111] = (u8)(check >> 8);

    u8 key[8];
    memcpy(key, platinumWdsKeyPrefix, 4);
    memcpy(key + 4, beacon->bssid + 2, 4);
    CRYPTORC4FastContext context;
    CRYPTO_RC4FastInit(&context, key, sizeof(key));
    CRYPTO_RC4FastEncrypt(&context, payload, sizeof(payload), beacon->gameInfo.userGameInfo);
}

int main(void)
{
    MATHCRC16Table crc;
    MATHi_CRC16InitTableRev(&crc, 0xa001);
    WMBssDesc descriptor;
    WdsBeacon options[3];
    MakeBeacon(&descriptor, &crc, "first", 1, 16);
    assert(DWCi_WdsDecodeBeacon(&options[0], &descriptor, &crc));
    assert(options[0].group == 1 && options[0].strength == 29);
    MakeBeacon(&descriptor, &crc, "second", 2, 20);
    assert(DWCi_WdsDecodeBeacon(&options[1], &descriptor, &crc));
    assert(options[1].group == 2 && options[1].strength == 30);
    MakeBeacon(&descriptor, &crc, "third", 3, 22);
    assert(DWCi_WdsDecodeBeacon(&options[2], &descriptor, &crc));
    assert(options[2].strength == 5);
    descriptor.gameInfo.userGameInfo[7] ^= 0x100;
    WdsBeacon ignored;
    assert(!DWCi_WdsDecodeBeacon(&ignored, &descriptor, &crc));
    descriptor.gameInfo.ggid = 0;
    assert(!DWCi_WdsDecodeBeacon(&ignored, &descriptor, &crc));

    DWCWDSData result = {0};
    assert(DWCi_WdsChooseAp(&result, options, 3));
    assert(!memcmp(result.ssid, "second", 6) && !memcmp(result.apnum, "SPOT000001", 10));
    assert(result.wepMode == 3 && !memcmp(result.wep, "sample", 6));
    options[1].payload[32] = 0;
    options[0].payload[101] = 4;
    assert(DWCi_WdsChooseAp(&result, options, 3));
    assert(!memcmp(result.ssid, "third", 5));

    assert(!DWC_AC_StartupGetWDSInfo(&result));
    assert(DWC_AC_ProcessGetWDSInfo() == DWC_WDS_STATE_FAILED);
    DWC_AC_CleanupGetWDSInfo();
}
