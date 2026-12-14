#ifndef HG_WVR_ARM7_H
#define HG_WVR_ARM7_H
#include <nitro.h>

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
#endif
