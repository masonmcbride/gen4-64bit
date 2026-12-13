#include <nitro/math/crc.h>

#include <assert.h>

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
