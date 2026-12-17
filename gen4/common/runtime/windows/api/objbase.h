/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>
GEN4_IMPORT(ole32, HRESULT, CoCreateGuid, GUID *);
GEN4_IMPORT(ole32, int, StringFromGUID2, const GUID &, PWSTR, int);
