/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>
#define BCRYPT_SHA256_ALG_HANDLE ((void *)0x41)
GEN4_IMPORT(bcrypt, LONG, BCryptHash, void *, PUCHAR, ULONG, PUCHAR, ULONG, PUCHAR, ULONG);
