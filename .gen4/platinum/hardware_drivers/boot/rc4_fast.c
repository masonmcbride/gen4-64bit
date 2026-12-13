/* SPDX-License-Identifier: MIT */
#include "crypto/rc4.h"

/* Native translation of the ARM9 fast routine, including its high-byte state representation. */
void CRYPTO_RC4FastEncrypt(CRYPTORC4FastContext *context, const void *input, u32 length, void *output)
{
    const u8 *source = input;
    u8 *destination = output;
    u32 i = context->i;
    u32 j = context->j;

    for (u32 remaining = length; remaining && remaining <= 0x80000000u; --remaining) {
        i += 1u << 24;
        u32 first = context->s[i >> 24];
        j += first;
        u32 second = context->s[j >> 24];
        context->s[i >> 24] = second;
        context->s[j >> 24] = first;
        *destination++ = *source++ ^ (u8)(context->s[(first + second) >> 24] >> 24);
    }
    context->i = i;
    context->j = j;
}
