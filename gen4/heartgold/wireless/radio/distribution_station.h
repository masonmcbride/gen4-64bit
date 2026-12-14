#ifndef HG_DISTRIBUTION_STATION_H
#define HG_DISTRIBUTION_STATION_H

#include "virtual_radio.h"

#define HG_STATION_FRAME_COUNT 10
#define HG_STATION_INTERVAL_US 10240

typedef struct {
    HG_RadioFrame frames[HG_STATION_FRAME_COUNT];
    uint64_t start_us;
    uint64_t next_slot;
    uint64_t transmitted;
    uint64_t received;
} HG_DistributionStation;

bool HG_StationLoad(
    HG_DistributionStation *station,
    const char *directory,
    uint64_t start_us
);

bool HG_StationTick(
    HG_DistributionStation *station,
    HG_VirtualRadio *radio,
    uint64_t now_us
);

#endif
