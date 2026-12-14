/* Host process operations used by the unchanged native launcher protocol. */
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int HG_GetExecutablePath(char *buffer,uint32_t *size);
int HG_ExecV(const char *path,char *const arguments[]);
int HG_SetEnv(const char *name,const char *value,int overwrite);
int HG_UnsetEnv(const char *name);
#ifdef __cplusplus
}
#endif
