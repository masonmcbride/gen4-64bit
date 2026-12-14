#pragma once
#ifdef __cplusplus
extern "C" {
#endif
int HG_StartupTracing(void);
void HG_StartupMark(const char *stage);
void HG_StartupPresented(double host_seconds);
#ifdef __cplusplus
}
#endif
