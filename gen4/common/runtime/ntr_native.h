#ifndef NTR_NATIVE_COMPAT_H
#define NTR_NATIVE_COMPAT_H
#include <stdint.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
uint64_t _ll_udiv(uint64_t, uint64_t);
float _f_ulltof(uint64_t);
float _fdiv(float, float);
uint32_t NTR_StrToU32(const char *, char **, int);
void NTR_QSort(void *, size_t, size_t, int (*)(const void *, const void *));
#ifdef __cplusplus
}
#endif

#ifdef HG_MSL_INTERNAL
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t u8;
/* The reader holds a native pointer while parsing text. */
typedef struct StringReader { const char *str; int offset; } StringReader;
_Static_assert(offsetof(StringReader, offset) == sizeof(const char *), "reader EOF offset");
extern const u16 NTR_Digit[128];
extern const u8 __upper_mapC[128];
int NTR_StringRead(void *, int, int);
u32 NTR_ParseCore(int, int, int (*)(void *, int, int), void *, int *, int *, int *);
#endif
#endif
