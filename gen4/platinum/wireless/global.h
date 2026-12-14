#ifndef PLATINUM_WFC_GLOBAL_H
#define PLATINUM_WFC_GLOBAL_H

#include <nitro.h>
#include <nitro/std/string.h>
#include <errno.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include <ac/dwc_ac.h>

enum { WDS_PAYLOAD_SIZE = 112, WDS_MAX_RESULTS = 16 };

typedef struct {
    u16 group;
    u8 strength;
    u8 payload[WDS_PAYLOAD_SIZE];
} WdsBeacon;

BOOL DWCi_WdsDecodeBeacon(WdsBeacon *result, const WMBssDesc *descriptor, const MATHCRC16Table *crc);
BOOL DWCi_WdsChooseAp(DWCWDSData *output, const WdsBeacon *beacons, unsigned count);

#endif
