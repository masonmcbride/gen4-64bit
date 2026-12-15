/* SPDX-License-Identifier: MIT */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
typedef SRWLOCK HGFileLock;
#define HG_FILE_LOCK SRWLOCK_INIT
#ifdef __cplusplus
extern "C"
#endif
wchar_t *HG_WindowsPath(const char *path);
#else
#include <pthread.h>
typedef pthread_mutex_t HGFileLock;
#define HG_FILE_LOCK PTHREAD_MUTEX_INITIALIZER
#endif

typedef enum { HG_IMAGE_ROM, HG_IMAGE_BACKUP, HG_IMAGE_FIRMWARE } HGImageKind;
typedef enum { HG_READ, HG_WRITE, HG_READ_DISK, HG_PROGRAM, HG_ERASE, HG_VERIFY } HGImageOperation;

typedef struct {
    HGImageKind kind;
#ifdef _WIN32
    HANDLE fd;
    unsigned char *view;
#else
    int fd;
#endif
    uint64_t size;
    bool initialized;
    bool created;
} HGImageFile;

void HG_FileAcquire(HGFileLock *lock);
void HG_FileRelease(HGFileLock *lock);
bool HG_ImageOpen(HGImageFile *file, const char *path, HGImageKind kind, uint32_t size);
void HG_ImageClose(HGImageFile *file);
void HG_ImageRollback(HGImageFile *file, const char *path);
bool HG_ImageSync(HGImageFile *file);
/* Serialize transfers on a shared file. Win32 fallback I/O uses the file position. */
/* Writes, flash programming and erasure flush once per successful request. */
bool HG_ImageTransfer(HGImageFile *file, uint32_t offset, void *data, size_t length, HGImageOperation op);
