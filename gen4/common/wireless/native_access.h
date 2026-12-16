/* HeartGold access controller and local authorization. */
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
uint32_t HG_NativeSocHostAddress(const void *entry);
typedef void *(*HG_NativeNetAlloc)(uintptr_t, uint32_t);
typedef void (*HG_NativeNetFree)(uintptr_t, void *, uint32_t);
int HG_NativeACCreate(HG_NativeNetAlloc alloc, HG_NativeNetFree free);
int HG_NativeACProcess(void);
int HG_NativeACStatus(void);
int HG_NativeACDestroy(void);
int HG_NativeACIsActive(void);
int HG_NativeACPhase(void);

/* Poll returns 0 pending, 1 authorized, -1 denied/error. Authorization never
 * substitutes for the original NAS, GameSpy, or Plaza lobby callbacks. */
int HG_LocalPlazaJoinPoll(void);
void HG_LocalPlazaJoinReset(void);
int HG_LocalPlazaJoinIsPending(void);
/* Optional native integration for the general-inquiries counter. */
const char *HG_LocalPlazaCaseSignalMessage(int bank, int message);
#ifdef __cplusplus
}
#endif
