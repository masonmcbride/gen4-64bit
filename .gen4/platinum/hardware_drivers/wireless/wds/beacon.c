#include "platinum_wds.h"
#include "crypto/rc4.h"

#include <stddef.h>
#include <string.h>

enum {
    WDS_AP_NUMBER_OFFSET = 32,
    WDS_WEP_OFFSET = 68,
    WDS_WEP_MODE_OFFSET = 101,
    WDS_FLAGS_OFFSET = 102,
    WDS_CRC_OFFSET = 110,
};

extern const u8 platinumWdsKeyPrefix[4];

_Static_assert(offsetof(WMBssDesc, gameInfo.userGameInfo) == 80, "WDS beacon data offset");
_Static_assert(offsetof(WMBssDesc, gameInfo.tgid) == 72, "WDS beacon group offset");

BOOL DWCi_WdsDecodeBeacon(WdsBeacon *result, const WMBssDesc *descriptor, const MATHCRC16Table *crc)
{
    if (!descriptor || descriptor->length * 2 < offsetof(WMBssDesc, gameInfo.userGameInfo) + WDS_PAYLOAD_SIZE ||
        descriptor->gameInfo.magicNumber != 1 || descriptor->gameInfo.ggid != 0x857) {
        return FALSE;
    }

    u8 key[8];
    memcpy(key, platinumWdsKeyPrefix, 4);
    memcpy(key + 4, descriptor->bssid + 2, 4);
    CRYPTORC4FastContext context;
    CRYPTO_RC4FastInit(&context, key, sizeof(key));
    CRYPTO_RC4FastDecrypt(&context, descriptor->gameInfo.userGameInfo, WDS_PAYLOAD_SIZE, result->payload);

    u16 check = result->payload[WDS_CRC_OFFSET] | (result->payload[WDS_CRC_OFFSET + 1] << 8);
    if (check && MATH_CalcCRC16(crc, result->payload, WDS_CRC_OFFSET) != check) {
        return FALSE;
    }
    u8 encodedRssi = (u8)descriptor->rssi;
    result->strength = (encodedRssi >> 2) + ((encodedRssi & 2) ? 0 : 25);
    result->group = descriptor->gameInfo.tgid;
    return TRUE;
}

static BOOL ValidAp(const u8 *payload)
{
    if (!(payload[WDS_FLAGS_OFFSET] & 2) || payload[WDS_WEP_MODE_OFFSET] > 3) {
        return FALSE;
    }
    for (unsigned i = 0; i < sizeof(((DWCWDSData *)0)->apnum); ++i) {
        u8 c = payload[WDS_AP_NUMBER_OFFSET + i];
        if (c < 0x20 || c > 0x7e) return FALSE;
    }
    return TRUE;
}

BOOL DWCi_WdsChooseAp(DWCWDSData *output, const WdsBeacon *beacons, unsigned count)
{
    const WdsBeacon *chosen = NULL;
    for (unsigned i = 0; i < count; ++i) {
        const WdsBeacon *beacon = &beacons[i];
        if ((!chosen || beacon->strength >= chosen->strength) && ValidAp(beacon->payload)) {
            chosen = beacon;
        }
    }
    if (!chosen) return FALSE;

    memcpy(output->ssid, chosen->payload, sizeof(output->ssid));
    memcpy(output->wep, chosen->payload + WDS_WEP_OFFSET, sizeof(output->wep));
    memcpy(output->apnum, chosen->payload + WDS_AP_NUMBER_OFFSET, sizeof(output->apnum));
    output->wepMode = chosen->payload[WDS_WEP_MODE_OFFSET];
    return TRUE;
}
