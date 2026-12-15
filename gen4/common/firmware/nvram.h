#ifndef HG_NATIVE_NVRAM_H
#define HG_NATIVE_NVRAM_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int HG_NVRAM_Initialize(const char *path);
void HG_NVRAM_Shutdown(void);
/* Bounded ARM7 device access through the same firmware owner as PXI. */
int HG_NVRAM_ReadBytes(uint32_t address,void *out,uint32_t bytes);
void HG_NVRAM_Lock(uint32_t owner);
void HG_NVRAM_Unlock(uint32_t owner);
uint8_t HG_NVRAM_ReadStatus(void);
void HG_NVRAM_Reset(void);
uint32_t HG_NVRAM_BindBuffer(void *ptr, uint32_t bytes);
void HG_NVRAM_UnbindBuffer(uint32_t id, void *ptr, uint32_t bytes);
#ifdef __cplusplus
}
#endif
#endif
