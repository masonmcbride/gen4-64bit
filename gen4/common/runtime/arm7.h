#ifndef GEN4_ARM7_H
#define GEN4_ARM7_H
#include <nitro.h>
#ifndef _WIN32
#include "../wireless/radio.h"
#endif
#ifdef __cplusplus
extern "C" {
#endif

#ifndef _WIN32
struct WmspWork;
struct WlInitParam;
/* A native original WMSP provider must supply this entire lifecycle. The
 * simulator's different WMSPWork layout is not interchangeable with it. */
typedef struct HG_WvrArm7Backend {
    struct WmspWork *work;
    void (*init)(struct WlInitParam *, u32 *);
    void (*cancelVAlarm)(void);
    void (*cancelAllAlarms)(void);
    OSThread *(*requestThread)(void);
    OSThread *(*indicateThread)(void);
    void (*terminate)(void);
    u16 *(*callbackBuffer)(void);
    void (*returnResult)(void *);
    void (*setLEDPattern)(int);
    void (*setLED)(int);
} HG_WvrArm7Backend;
/* The backend must outlive all asynchronous commands. NULL never advertises
 * readiness. heapHandle belongs to the original ARM7 WL heap arena. */
BOOL HG_WvrArm7Initialize(const HG_WvrArm7Backend *backend, s32 heapHandle);

typedef struct {
    uint16_t count, control;
    uint64_t epoch, delivered;
} HG_Arm7Timer;

typedef struct {
    void *ram;
    void (*poll)(void *, void *);
    uint8_t wram[0x18000], ext[0x20000];
    uint32_t io[0x400 / 4];
    uint64_t epoch;
    HG_Arm7Timer timer[4];
    HG_VirtualRadio radio;
    HG_DistributionStation station;
    HG_WifiMac mac;
    G32_Device wifi;
    bool polling, station_loaded;
} HG_Arm7Bus;

/* Each zero-initialized bus lives as long as its guest. The caller owns the IRQ handler. */
G32_Device HG_Arm7Device(HG_Arm7Bus *bus, void *ram, const uint16_t *masks, void (*poll)(void *, void *));
uint32_t HG_Arm7Pending(HG_Arm7Bus *bus);
#endif

void HG_ConfigureArm7Runtime(int (*start)(void), void (*poll)(void));
int HG_Arm7WirelessIsReady(void);
#ifdef HG_ORIGINAL_ARM7_WIRELESS
void HG_InitializeArm7Wireless(void);
#endif
void WMi_PortAcknowledge(void);
int HG_Arm7TakeAcknowledgement(void);

#ifdef HG_GUEST32_H
/* The ARM7 owner releases the shared callback slot at a guest safe point. */
static inline int HG_Arm7ConsumeWmAcknowledgement(void *arena)
{
    if (!HG_Arm7TakeAcknowledgement()) return 0;
    uint16_t *control = (uint16_t *)g32_resolve(arena, UINT32_C(0x027fff96), sizeof(*control), 0);
    *control &= UINT16_C(0xfffe);
    return 1;
}
#endif

#ifdef __cplusplus
}
#endif
#endif
