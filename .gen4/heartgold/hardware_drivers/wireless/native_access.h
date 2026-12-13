#ifndef HG_NATIVE_ACCESS_H
#define HG_NATIVE_ACCESS_H
#include <stdint.h>
uint32_t HG_NativeSocHostAddress(const void *entry);
typedef void *(*HG_NativeNetAlloc)(uintptr_t, uint32_t);
typedef void (*HG_NativeNetFree)(uintptr_t, void *, uint32_t);
int HG_NativeACCreate(HG_NativeNetAlloc alloc, HG_NativeNetFree free);
int HG_NativeACProcess(void);
int HG_NativeACStatus(void);
int HG_NativeACDestroy(void);
int HG_NativeACIsActive(void);
int HG_NativeACPhase(void);
#endif
