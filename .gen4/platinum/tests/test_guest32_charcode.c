#include <nitro/types.h>

#include "constants/charcode.h"
#include "charcode_util.h"

#include <assert.h>
#include <stdint.h>

uint32_t g32_CharCode_Copy(void *ram, uint32_t destination, uint32_t source);
uint32_t g32_CharCode_Length(void *ram, uint32_t source);
int g32_CharCode_Compare(void *ram, uint32_t first, uint32_t second);

int main(void)
{
    enum { SOURCE = 2, DESTINATION = 16 };
    charcode_t ram[24] = { 0 };
    assert((uintptr_t)ram > UINT32_MAX);
    charcode_t *source = ram + SOURCE / sizeof(charcode_t);
    charcode_t *destination = ram + DESTINATION / sizeof(charcode_t);
    source[0] = CHAR_WIDE_1;
    source[1] = CHAR_WIDE_2;
    source[2] = CHAR_EOS;

    charcode_t expected[3];
    charcode_t *expected_end = CharCode_Copy(expected, source);
    uint32_t guest_end = g32_CharCode_Copy(ram, DESTINATION, SOURCE);
    assert(guest_end == DESTINATION + (expected_end - expected) * sizeof(charcode_t));
    assert(CharCode_Compare(destination, expected) == 0);
    assert(g32_CharCode_Length(ram, DESTINATION) == CharCode_Length(expected));
    assert(g32_CharCode_Compare(ram, DESTINATION, SOURCE) == 0);
    assert(destination[3] == 0);
    source[1] = CHAR_WIDE_0;
    assert(g32_CharCode_Compare(ram, DESTINATION, SOURCE) != 0);
    return 0;
}
