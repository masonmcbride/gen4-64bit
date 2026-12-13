/* Original engine routines compiled against the actual native SDK headers. */
#include "string_util.h"
#include <stdlib.h>
#define CHECK(expr)                                                            \
  do {                                                                         \
    if (!(expr)) {                                                             \
      fprintf(stderr, "FAIL: %s\n", #expr);                                    \
      abort();                                                                 \
    }                                                                          \
  } while (0)
#include <stdio.h>
int main(void) {
#ifdef SOULSILVER
  _Static_assert(GAME_VERSION == VERSION_SOULSILVER, "SoulSilver variant selected");
#else
  _Static_assert(GAME_VERSION == VERSION_HEARTGOLD, "HeartGold variant selected");
#endif
  _Static_assert(sizeof(u16) == 2 && sizeof(u32) == 4 && sizeof(void *) == 8,
                 "Windows engine/SDK widths");
  const u16 source[] = {CHAR_JP_1, CHAR_JP_2, EOS};
  u16 output[8] = {0};
  CHECK(CopyU16StringArray(output, source) == output + 2);
  CHECK(StringLength(output) == 2 && !StringNotEqual(output, source));
  CHECK(StringFill(output, CHAR_JP_0, 3) == output + 3);
  CHECK(output[0] == CHAR_JP_0 && output[2] == CHAR_JP_0);
  CHECK(ConvertUIntToDecimalString(output, 12, PRINTING_MODE_LEADING_ZEROS,
                                   3) == output + 3);
  CHECK(output[0] == CHAR_JP_0 && output[1] == CHAR_JP_1 &&
        output[2] == CHAR_JP_2 && output[3] == EOS);
  puts("Native Windows HeartGold original string code and SDK widths: PASS");
  return 0;
}
