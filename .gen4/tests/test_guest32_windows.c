/* Compare original native engine routines with the same guest-layout C lowered
 * into a Windows object. Exercise offset pointers above the 32-bit host range.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define CHECK(c)                                                               \
  do {                                                                         \
    if (!(c)) {                                                                \
      fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #c);                     \
      abort();                                                                 \
    }                                                                          \
  } while (0)
#ifdef GEN4_PLATINUM
extern uint16_t *CharCode_Copy(uint16_t *, const uint16_t *);
extern uint32_t CharCode_Length(const uint16_t *);
extern int CharCode_Compare(const uint16_t *, const uint16_t *);
extern uint32_t g32_CharCode_Copy(void *, uint32_t, uint32_t);
extern uint32_t g32_CharCode_Length(void *, uint32_t);
extern int g32_CharCode_Compare(void *, uint32_t, uint32_t);
#define COPY CharCode_Copy
#define LENGTH CharCode_Length
#define COMPARE CharCode_Compare
#define G_COPY g32_CharCode_Copy
#define G_LENGTH g32_CharCode_Length
#define G_COMPARE g32_CharCode_Compare
#else
extern uint16_t *CopyU16StringArray(uint16_t *, const uint16_t *);
extern int StringLength(const uint16_t *);
extern int StringNotEqual(const uint16_t *, const uint16_t *);
extern uint32_t g32_CopyU16StringArray(void *, uint32_t, uint32_t);
extern int g32_StringLength(void *, uint32_t);
extern int g32_StringNotEqual(void *, uint32_t, uint32_t);
#define COPY CopyU16StringArray
#define LENGTH StringLength
#define COMPARE StringNotEqual
#define G_COPY g32_CopyU16StringArray
#define G_LENGTH g32_StringLength
#define G_COMPARE g32_StringNotEqual
#endif
void ErrorHandling_AssertFail(void) { abort(); }
int main(void) {
  uint16_t ram[64] = {0}, expected[16] = {0};
  CHECK((uintptr_t)ram > UINT32_MAX);
  uint16_t *source = ram + 4;
  source[0] = 163;
  source[1] = 164;
  source[2] = 0xffff;
  CHECK(COPY(expected, source) == expected + 2);
  CHECK(G_COPY(ram, 32, 8) == 36);
  CHECK(!memcmp(ram + 16, expected, 6));
  CHECK(G_LENGTH(ram, 32) == LENGTH(expected));
  CHECK(G_COMPARE(ram, 32, 8) == COMPARE(expected, source));
  source[1] = 162;
  CHECK((G_COMPARE(ram, 32, 8) != 0) == (COMPARE(expected, source) != 0));
  puts("Original guest32 C -> native Windows ABI, offset pointers and engine "
       "comparison: PASS");
  return 0;
}
