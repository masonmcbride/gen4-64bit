/* Compare native string routines to the guest ABI on the same inputs. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(GEN4_SDK_CRC)
#include <nitro/math/crc.h>

int main(void)
{
    const char input[] = "123456789";
    MATHCRC16Table table;
    MATH_CRC16CCITTInitTable(&table);
    assert(MATH_CalcCRC16CCITT(&table, input, sizeof(input) - 1) == 0x29B1);

    MATHCRC16Context context;
    MATH_CRC16CCITTInit(&context);
    MATH_CRC16CCITTUpdate(&table, &context, input, 4);
    MATH_CRC16CCITTUpdate(&table, &context, input + 4, 5);
    assert(MATH_CRC16CCITTGetHash(&context) == 0x29B1);
    return 0;
}

#elif defined(GEN4_GUEST)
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
  /* Win64 may place the stack below 4 GiB. Exercise a high image address. */
  static uint16_t ram[64];
  uint16_t expected[16] = {0};
  assert((uintptr_t)ram > UINT32_MAX);
  uint16_t *source = ram + 4;
  source[0] = 163;
  source[1] = 164;
  source[2] = 0xffff;
  assert(COPY(expected, source) == expected + 2);
  assert(G_COPY(ram, 32, 8) == 36);
  assert(!memcmp(ram + 16, expected, 6));
  assert(G_LENGTH(ram, 32) == LENGTH(expected));
  assert(G_COMPARE(ram, 32, 8) == COMPARE(expected, source));
  source[1] = 162;
  assert((G_COMPARE(ram, 32, 8) != 0) == (COMPARE(expected, source) != 0));
  assert(ram[19] == 0);
  return 0;
}
#elif defined(GEN4_PLATINUM)
#include <nitro/types.h>

#include "constants/charcode.h"
#include "charcode_util.h"
#include "global/assert.h"

void ErrorHandling_AssertFail(void)
{
    abort();
}

int main(void)
{
    _Static_assert(sizeof(charcode_t) == 2, "Platinum character codes are 16-bit");
    _Static_assert(sizeof(u32) == 4, "Nitro u32 must retain its DS width");

    const charcode_t source[] = { CHAR_WIDE_1, CHAR_WIDE_2, CHAR_EOS };
    printf("input %u %u %u\n", (unsigned)source[0], (unsigned)source[1], (unsigned)source[2]);
    charcode_t result[4];
    charcode_t *copy_end = CharCode_Copy(result, source);
    u32 len = CharCode_Length(result);
    BOOL comparison = CharCode_Compare(result, source);
    assert(copy_end == result + 2 && len == 2 && comparison == 0);
    printf("copy %td %u %d %u %u %u\n", copy_end - result, len, comparison,
        (unsigned)result[0], (unsigned)result[1], (unsigned)result[2]);

    charcode_t *int_end = CharCode_FromInt(result, 12, PADDING_MODE_ZEROES, 3);
    assert(int_end == result + 3);
    assert(result[0] == CHAR_WIDE_0 && result[1] == CHAR_WIDE_1);
    assert(result[2] == CHAR_WIDE_2 && result[3] == CHAR_EOS);
    printf("digits %td %u %u %u %u\n", int_end - result,
        (unsigned)result[0], (unsigned)result[1], (unsigned)result[2], (unsigned)result[3]);

    const charcode_t format[] = { CHAR_FORMAT_ARG, 0x0100, 2, 7, 9, CHAR_EOS };
    BOOL is_arg = CharCode_IsFormatArg(format);
    u32 type = CharCode_FormatArgType(format);
    u32 first = CharCode_FormatArgParam(format, 0);
    u32 second = CharCode_FormatArgParam(format, 1);
    charcode_t *format_end = CharCode_SkipFormatArg(format);
    assert(is_arg && type == 0x0100 && first == 7 && second == 9 && format_end == format + 5);
    printf("format %d %u %u %u %td\n", is_arg, type, first, second, format_end - format);
    return 0;
}

#else
#include "string_util.h"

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
  assert(CopyU16StringArray(output, source) == output + 2);
  assert(StringLength(output) == 2 && !StringNotEqual(output, source));
  assert(StringFill(output, CHAR_JP_0, 3) == output + 3);
  assert(output[0] == CHAR_JP_0 && output[2] == CHAR_JP_0);
  assert(ConvertUIntToDecimalString(output, 12, PRINTING_MODE_LEADING_ZEROS,
                                   3) == output + 3);
  assert(output[0] == CHAR_JP_0 && output[1] == CHAR_JP_1 &&
        output[2] == CHAR_JP_2 && output[3] == EOS);
  puts("Native Windows HeartGold original string code and SDK widths: PASS");
  return 0;
}
#endif
