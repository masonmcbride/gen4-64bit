#include <nitro/types.h>

#include "constants/charcode.h"
#include "charcode_util.h"
#include "global/assert.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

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
