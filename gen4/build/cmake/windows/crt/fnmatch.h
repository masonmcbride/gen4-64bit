#pragma once
#include <windows.h>
#include <shlwapi.h>
static inline int fnmatch(const char *pattern, const char *path, int flags)
{
    (void)flags;
    return !PathMatchSpecA(path, pattern);
}
