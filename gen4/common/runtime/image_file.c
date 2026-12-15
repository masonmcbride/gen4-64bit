/* SPDX-License-Identifier: MIT */
#include "image_file.h"
#include <errno.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
static bool file_error(void) {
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
    }
    return false;
}

wchar_t *HG_WindowsPath(const char *path) {
    int n = path ? MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0) : 0;
    if (!n) {
        errno = EINVAL;
        return NULL;
    }
    wchar_t *result = malloc((size_t)n * sizeof(*result));
    if (result && !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, result, n)) {
        free(result);
        errno = EINVAL;
        return NULL;
    }
    return result;
}

void HG_FileAcquire(HGFileLock *lock) { AcquireSRWLockExclusive(lock); }
void HG_FileRelease(HGFileLock *lock) { ReleaseSRWLockExclusive(lock); }
static void drop_view(HGImageFile *file)
{
    if (file->kind == HG_IMAGE_BACKUP) free(file->view);
    else if (file->view) UnmapViewOfFile(file->view);
    file->view = NULL;
}

bool HG_ImageSync(HGImageFile *file) {
    if (!file->initialized) return false;
    if (FlushFileBuffers(file->fd)) return true;
    file_error();
    drop_view(file);
    return false;
}

static bool measure(HGImageFile *file) {
    LARGE_INTEGER length;
    if (!GetFileSizeEx(file->fd, &length)) return file_error();
    file->size = (uint64_t)length.QuadPart;
    return true;
}

static bool open_image(HGImageFile *file, const char *path, HGImageKind kind) {
    wchar_t *name = HG_WindowsPath(path);
    if (!name) return false;
    DWORD access = GENERIC_READ, flags = FILE_ATTRIBUTE_NORMAL;
    HANDLE fd = INVALID_HANDLE_VALUE;
    if (kind == HG_IMAGE_FIRMWARE) flags |= FILE_FLAG_OPEN_REPARSE_POINT;
    if (kind != HG_IMAGE_ROM) {
        access |= GENERIC_WRITE;
        fd = CreateFileW(name, access, FILE_SHARE_READ, NULL, CREATE_NEW, flags, NULL);
        file->created = fd != INVALID_HANDLE_VALUE;
        if (!file->created && GetLastError() != ERROR_FILE_EXISTS && GetLastError() != ERROR_ALREADY_EXISTS) {
            file_error();
            free(name);
            return false;
        }
    }
    if (!file->created)
        fd = CreateFileW(name, access, FILE_SHARE_READ, NULL, OPEN_EXISTING, flags, NULL);
    if (fd == INVALID_HANDLE_VALUE) file_error();
    free(name);
    if (fd == INVALID_HANDLE_VALUE) return false;
    file->fd = fd;
    file->initialized = true;
    FILE_ATTRIBUTE_TAG_INFO attributes;
    if (GetFileType(fd) != FILE_TYPE_DISK || !measure(file) ||
        (kind == HG_IMAGE_FIRMWARE &&
         (!GetFileInformationByHandleEx(fd, FileAttributeTagInfo, &attributes, sizeof attributes) ||
          (attributes.FileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY))))) {
        errno = EINVAL;
        return false;
    }
    if (kind == HG_IMAGE_ROM && file->size && file->size <= UINT32_MAX) {
        HANDLE mapping = CreateFileMappingW(fd, NULL, PAGE_READONLY, 0, 0, NULL);
        if (mapping) {
            file->view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0);
            CloseHandle(mapping);
        }
    }
    return true;
}
#else
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

void HG_FileAcquire(HGFileLock *lock) { if (pthread_mutex_lock(lock)) abort(); }
void HG_FileRelease(HGFileLock *lock) { if (pthread_mutex_unlock(lock)) abort(); }
bool HG_ImageSync(HGImageFile *file) { return file->initialized && !fsync(file->fd); }

static bool measure(HGImageFile *file) {
    struct stat st;
    if (fstat(file->fd, &st) || !S_ISREG(st.st_mode)) {
        errno = EINVAL;
        return false;
    }
    file->size = (uint64_t)st.st_size;
    return true;
}

static bool open_image(HGImageFile *file, const char *path, HGImageKind kind) {
    int flags = O_CLOEXEC | (kind == HG_IMAGE_ROM ? O_RDONLY : O_RDWR);
    if (kind == HG_IMAGE_FIRMWARE) flags |= O_NOFOLLOW;
    if (kind != HG_IMAGE_ROM) {
        file->fd = open(path, flags | O_CREAT | O_EXCL, 0600);
        file->created = file->fd >= 0;
        if (!file->created && errno != EEXIST) return false;
    }
    if (!file->created) file->fd = open(path, flags);
    if (file->fd < 0) return false;
    file->initialized = true;
    if (kind == HG_IMAGE_BACKUP && flock(file->fd, LOCK_EX | LOCK_NB)) return false;
    return measure(file);
}
#endif

void HG_ImageClose(HGImageFile *file) {
    if (!file || !file->initialized) return;
#ifdef _WIN32
    drop_view(file);
    CloseHandle(file->fd);
#else
    close(file->fd);
#endif
    *file = (HGImageFile){0};
}

#ifdef _WIN32
static void discard_created(HANDLE original, const char *path) {
    wchar_t *name = HG_WindowsPath(path);
    if (!name) return;
    HANDLE current = CreateFileW(name, DELETE | FILE_READ_ATTRIBUTES, FILE_SHARE_READ,
                                 NULL, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    free(name);
    if (current == INVALID_HANDLE_VALUE) return;
    BY_HANDLE_FILE_INFORMATION a, b;
    if (GetFileInformationByHandle(original, &a) && GetFileInformationByHandle(current, &b) &&
        a.dwVolumeSerialNumber == b.dwVolumeSerialNumber &&
        a.nFileIndexHigh == b.nFileIndexHigh && a.nFileIndexLow == b.nFileIndexLow) {
        FILE_DISPOSITION_INFO remove = { TRUE };
        SetFileInformationByHandle(current, FileDispositionInfo, &remove, sizeof remove);
    }
    CloseHandle(current);
}
#endif

void HG_ImageRollback(HGImageFile *file, const char *path) {
    int error = errno;
    /* A failed initialization must leave a replacement save alone. */
#ifdef _WIN32
    /* Pin the identity before releasing the writer lock. Requesting DELETE
     * during normal play would prevent readers from opening a new save. */
    HANDLE original = file->created ? ReOpenFile(file->fd, FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, 0) : INVALID_HANDLE_VALUE;
    HG_ImageClose(file);
    if (original != INVALID_HANDLE_VALUE) {
        discard_created(original, path);
        CloseHandle(original);
    }
#else
    struct stat opened, current;
    if (file->created && !fstat(file->fd, &opened) && !lstat(path, &current) &&
        opened.st_dev == current.st_dev && opened.st_ino == current.st_ino)
        unlink(path);
    HG_ImageClose(file);
#endif
    errno = error;
}

/* The caller checks the entire request before any partial I/O. */
static bool transfer(HGImageFile *file, uint32_t offset, void *data, size_t length, HGImageOperation op) {
    const bool writing = op == HG_WRITE;
    if (!length) return true;
#ifdef _WIN32
    if (file->view && op == HG_READ) {
        memcpy(data, file->view + offset, length);
        return true;
    }
    LARGE_INTEGER position;
    position.QuadPart = offset;
    if (!SetFilePointerEx(file->fd, position, NULL, FILE_BEGIN)) return file_error();
#endif
    unsigned char *bytes = data;
    while (length) {
        size_t chunk = length > 1024 * 1024 ? 1024 * 1024 : length;
#ifdef _WIN32
        DWORD done;
        BOOL ok = writing ? WriteFile(file->fd, bytes, (DWORD)chunk, &done, NULL)
                          : ReadFile(file->fd, bytes, (DWORD)chunk, &done, NULL);
        if (!ok || !done) {
            if (ok) errno = EIO;
            else file_error();
            if (writing) drop_view(file);
            return false;
        }
        if (writing && file->view) memcpy(file->view + offset, bytes, done);
#else
        ssize_t done = writing ? pwrite(file->fd, bytes, chunk, offset)
                               : pread(file->fd, bytes, chunk, offset);
        if (done < 0 && errno == EINTR) continue;
        if (done < 0) return false;
        if (!done) {
            errno = EIO;
            return false;
        }
#endif
        offset += (uint32_t)done;
        bytes += done;
        length -= (size_t)done;
    }
    return true;
}

bool HG_ImageTransfer(HGImageFile *file, uint32_t offset, void *data, size_t length, HGImageOperation op) {
    if (!file || !file->initialized || (unsigned)op > HG_VERIFY ||
        (op != HG_ERASE && ((length && !data) || length > UINTPTR_MAX - (uintptr_t)data))) {
        errno = EINVAL;
        return false;
    }
    if (offset > file->size || length > file->size - offset) {
        errno = ERANGE;
        return false;
    }
    if (op == HG_READ || op == HG_READ_DISK)
        return transfer(file, offset, data, length, op);
    if (file->kind == HG_IMAGE_ROM) {
        errno = EACCES;
        return false;
    }
    if (op == HG_WRITE)
        return transfer(file, offset, data, length, op) && HG_ImageSync(file);

    /* Programming only clears bits. Verify against disk even with a read cache. */
    unsigned char page[4096];
    const unsigned char *input = data;
    if (op == HG_ERASE) memset(page, 0xff, sizeof page);
    while (length) {
        size_t n = length < sizeof page ? length : sizeof page;
        if (op != HG_ERASE) {
            if (!transfer(file, offset, page, n, HG_READ_DISK)) return false;
            if (op == HG_PROGRAM) {
                for (size_t i = 0; i < n; ++i) page[i] &= input[i];
            } else if (memcmp(page, input, n)) {
                errno = EIO;
                return false;
            }
            input += n;
        }
        if (op != HG_VERIFY && !transfer(file, offset, page, n, HG_WRITE)) return false;
        offset += (uint32_t)n;
        length -= n;
    }
    return op == HG_VERIFY || HG_ImageSync(file);
}

bool HG_ImageOpen(HGImageFile *file, const char *path, HGImageKind kind, uint32_t size) {
    if (!file || file->initialized || !path || !*path || (kind != HG_IMAGE_ROM && !size)) {
        errno = EINVAL;
        return false;
    }
    *file = (HGImageFile){.kind = kind};
    if (!open_image(file, path, kind)) goto fail;
    if (file->created) {
        /* Only new flash images start erased. Preserve malformed files for recovery. */
        file->size = size;
        if (!HG_ImageTransfer(file, 0, NULL, size, HG_ERASE)) goto fail;
        if (!measure(file)) goto fail;
    }
    bool extended = kind == HG_IMAGE_FIRMWARE && file->size == 2ull * size;
    if (file->size > UINT32_MAX || (kind != HG_IMAGE_ROM && file->size != size && !extended)) {
        errno = EINVAL;
        goto fail;
    }
#ifdef _WIN32
    /* Cache small reads on WSL shares. Programming and verification always read disk. */
    if (kind == HG_IMAGE_BACKUP && (file->view = malloc(size))) {
        if (file->created) memset(file->view, 0xff, size);
        else if (!HG_ImageTransfer(file, 0, file->view, size, HG_READ_DISK)) drop_view(file);
    }
#endif
    return true;
fail:
    HG_ImageRollback(file, path);
    return false;
}
