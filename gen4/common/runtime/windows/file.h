/* UTF-8 paths at the public boundary, UTF-16 at Win32 I/O. */
#pragma once
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <windows.h>
static inline int HG_WindowsFileError(void) {
  switch (GetLastError()) {
  case ERROR_FILE_NOT_FOUND:
  case ERROR_PATH_NOT_FOUND:
    errno = ENOENT;
    break;
  case ERROR_ACCESS_DENIED:
    errno = EACCES;
    break;
  case ERROR_SHARING_VIOLATION:
  case ERROR_LOCK_VIOLATION:
    errno = EBUSY;
    break;
  case ERROR_DISK_FULL:
    errno = ENOSPC;
    break;
  default:
    errno = EIO;
    break;
  }
  return 0;
}
static inline wchar_t *HG_WindowsPath(const char *path) {
  if (!path) {
    errno = EINVAL;
    return NULL;
  }
  int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
  if (!n) {
    errno = EINVAL;
    return NULL;
  }
  wchar_t *result = malloc((size_t)n * sizeof(*result));
  if (result && !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1,
                                     result, n)) {
    free(result);
    errno = EINVAL;
    return NULL;
  }
  return result;
}

/* The caller serializes accesses to the handle's file position. */
static inline int HG_WindowsTransfer(HANDLE file, uint32_t offset, void *data,
                                     size_t length, int writing) {
  LARGE_INTEGER position;
  position.QuadPart = offset;
  if (!SetFilePointerEx(file, position, NULL, FILE_BEGIN))
    return HG_WindowsFileError();
  unsigned char *bytes = data;
  while (length) {
    DWORD request = length > 1024 * 1024 ? 1024 * 1024 : (DWORD)length;
    DWORD done;
    BOOL ok = writing ? WriteFile(file, bytes, request, &done, NULL)
                      : ReadFile(file, bytes, request, &done, NULL);
    if (!ok)
      return HG_WindowsFileError();
    if (!done) {
      errno = EIO;
      return 0;
    }
    bytes += done;
    length -= done;
  }
  return 1;
}
