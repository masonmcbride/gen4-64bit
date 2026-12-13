/* SPDX-License-Identifier: MIT */
#include "crypto/rc4.h"

/* Native translation of the overlay 97 ARM byte-stream routine. */
void CRYPTO_RC4Encrypt(CRYPTORC4Context *context, const void *input, u32 length, void *output)
{
    const u8 *source = input;
    u8 *destination = output;
    u8 i = context->i;
    u8 j = context->j;

    for (u32 remaining = length; remaining && remaining <= 0x80000000u; --remaining) {
        u8 first = context->s[++i];
        j += first;
        u8 second = context->s[j];
        context->s[i] = second;
        context->s[j] = first;
        *destination++ = *source++ ^ context->s[(u8)(first + second)];
    }
    context->i = i;
    context->j = j;
}
