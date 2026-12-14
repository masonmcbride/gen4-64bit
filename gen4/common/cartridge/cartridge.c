/* SPDX-License-Identifier: MIT */

#include "cartridge.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <ntr_host.h>
#include <pthread.h>

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

bool HG_CartridgeOpen(HGCartridge *cart, const char *path)
{
    if (!cart || !path || cart->initialized) {
        errno = EINVAL;
        return false;
    }

    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return false;

    struct stat st;
    if (fstat(fd, &st) != 0 ||
        !S_ISREG(st.st_mode) ||
        st.st_size < 0 ||
        (uint64_t)st.st_size > UINT32_MAX) {
        close(fd);
        errno = EINVAL;
        return false;
    }

    cart->fd = fd;
    cart->size = (uint64_t)st.st_size;
    cart->initialized = true;
    return true;
}

bool HG_CartridgeRead(
    const HGCartridge *cart,
    uint32_t offset,
    void *destination,
    size_t length
)
{
    if (!cart || !cart->initialized ||
        (length != 0 && !destination) ||
        length > UINTPTR_MAX - (uintptr_t)destination) {
        errno = EINVAL;
        return false;
    }

    const uint64_t start = offset;

    if (start > cart->size ||
        (uint64_t)length > cart->size - start) {
        errno = ERANGE;
        return false;
    }

    unsigned char *dst = destination;
    size_t remaining = length;
    uint64_t position = start;

    while (remaining != 0) {
        size_t request = remaining;
        if (request > 1024 * 1024)
            request = 1024 * 1024;

        ssize_t n = pread(
            cart->fd, dst, request, (off_t)position
        );

        if (n < 0 && errno == EINTR)
            continue;

        if (n <= 0) {
            if (n == 0)
                errno = EIO;
            return false;
        }

        dst += (size_t)n;
        remaining -= (size_t)n;
        position += (size_t)n;
    }

    return true;
}

void HG_CartridgeClose(HGCartridge *cart)
{
    if (!cart || !cart->initialized)
        return;

    close(cart->fd);
    cart->fd = -1;
    cart->size = 0;
    cart->initialized = false;
}

/* Process-owned descriptor. Shutdown is called only after CARD_WaitRomAsync. */
static pthread_mutex_t cartridge_lock = PTHREAD_MUTEX_INITIALIZER;
static HGCartridge native_cartridge;
static uint32_t native_identity;
static uint32_t word(const unsigned char *p) {
    return p[0] | (uint32_t)p[1]<<8 | (uint32_t)p[2]<<16 | (uint32_t)p[3]<<24;
}
int HG_CartridgeInitialize(const char *path, void *header) {
    unsigned char bytes[0x160];
    if (!header) { errno = EINVAL; return 0; }
    if (!HG_CartridgeOpen(&native_cartridge, path)) return 0;
    if (!HG_CartridgeRead(&native_cartridge, 0, bytes, sizeof bytes)) goto invalid;
#if defined(HG_CARTRIDGE_PLATINUM)
    if (memcmp(bytes+12, "CPUE01", 6) || bytes[0x1e] > 1 ||
        word(bytes+0x44) != 7092 || word(bytes+0x4c) != 3696 ||
        word(bytes+0x54) != 3904) goto invalid;
#elif defined(HG_CARTRIDGE_HEARTGOLD)
    if (memcmp(bytes+12, "ADAJ01", 6) || word(bytes+0x44) != 2902 ||
        word(bytes+0x4c) != 3072) goto invalid;
#else
#error "Select a supported game cartridge layout"
#endif
    for (unsigned i=0x40; i<=0x58; i+=8) {
        uint64_t offset=word(bytes+i), length=word(bytes+i+4);
        if (offset > native_cartridge.size || length > native_cartridge.size-offset)
            goto invalid;
    }
    /* Check every serialized extent without allocating or interpreting file data. */
    for (unsigned i = 0; i < word(bytes+0x4c); i += 8) {
        unsigned char extent[8];
        if (!HG_CartridgeRead(&native_cartridge, word(bytes+0x48)+i,
                              extent, sizeof extent) ||
            word(extent) > word(extent+4) ||
            word(extent+4) > native_cartridge.size) goto invalid;
    }
    /* A virtual identity tied to this source image, not a physical chip ID. */
    native_identity = word(bytes+0x15c) ^ (uint32_t)native_cartridge.size;
    memcpy(header, bytes, sizeof bytes);
    return 1;
invalid:
    HG_CartridgeClose(&native_cartridge); errno=EINVAL; return 0;
}
void HG_CartridgeTransfer(uint32_t offset, void *dst, uint32_t length) {
    if (pthread_mutex_lock(&cartridge_lock)) abort();
    if (!HG_CartridgeRead(&native_cartridge, offset, dst, length)) {
        perror("native CARD transfer"); abort();
    }
    if (pthread_mutex_unlock(&cartridge_lock)) abort();
}
uint32_t HG_CartridgeIdentity(void) {
    if (!native_cartridge.initialized) abort();
    return native_identity;
}
void HG_CartridgeShutdown(void) {
    /* Caller has quiesced producers and drained CARD. Also wait for host I/O. */
    if (pthread_mutex_lock(&cartridge_lock)) abort();
    HG_CartridgeClose(&native_cartridge);
    if (pthread_mutex_unlock(&cartridge_lock)) abort();
}

/* Persistent save-memory backing for the active cartridge. */
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int descriptor = -1;
static uint32_t capacity;

static int transfer(int fd, uint32_t offset, void *data, size_t length, int writing)
{
    unsigned char *bytes = data;
    while (length) {
        ssize_t n = writing ? pwrite(fd, bytes, length, offset)
                            : pread(fd, bytes, length, offset);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { if (!n) errno = EIO; return 0; }
        offset += (uint32_t)n; bytes += n; length -= (size_t)n;
    }
    return 1;
}

int HG_BackupOpen(const char *path, uint32_t size)
{
    pthread_mutex_lock(&lock);
    int ok = 0, created = 0, fd = -1;
    if (descriptor >= 0 || !path || !*path || !size) { errno = EINVAL; goto done; }
    fd = open(path, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd >= 0) created = 1;
    else if (errno == EEXIST) fd = open(path, O_RDWR | O_CLOEXEC);
    if (fd < 0) goto done;
    /* A second running game must not write the same cartridge backup. */
    if (flock(fd, LOCK_EX | LOCK_NB)) goto done;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) { errno = EINVAL; goto done; }
    if (created) {
        unsigned char blank[4096]; memset(blank, 0xff, sizeof blank);
        for (uint32_t offset = 0; offset < size;) {
            uint32_t n = size-offset < sizeof blank ? size-offset : sizeof blank;
            if (!transfer(fd, offset, blank, n, 1)) goto done;
            offset += n;
        }
        if (fsync(fd)) goto done;
    } else if (st.st_size != size) { errno = EINVAL; goto done; }
    descriptor = fd; capacity = size; ok = 1;
done:
    if (!ok && fd >= 0) {
        int error = errno;
        /* Never resize or replace an existing save, even if malformed. */
        if (created) unlink(path);
        close(fd); errno = error;
    }
    pthread_mutex_unlock(&lock);
    return ok;
}

int HG_BackupSync(void)
{
    pthread_mutex_lock(&lock);
    int ok = descriptor >= 0 && fsync(descriptor) == 0;
    pthread_mutex_unlock(&lock);
    return ok;
}

void HG_BackupClose(void)
{
    pthread_mutex_lock(&lock);
    if (descriptor >= 0) close(descriptor);
    descriptor = -1; capacity = 0;
    pthread_mutex_unlock(&lock);
}

uint32_t HG_BackupSize(void)
{
    pthread_mutex_lock(&lock);
    uint32_t result = capacity;
    pthread_mutex_unlock(&lock);
    return result;
}

static int valid(uint32_t offset, const void *data, uint32_t length)
{
    if (descriptor < 0 || offset > capacity || length > capacity-offset ||
        (length && !data) || length > UINTPTR_MAX-(uintptr_t)data) {
        errno = EINVAL; return 0;
    }
    return 1;
}

int HG_BackupRead(uint32_t offset, void *data, uint32_t length)
{
    pthread_mutex_lock(&lock);
    int ok = valid(offset, data, length) && transfer(descriptor, offset, data, length, 0);
    pthread_mutex_unlock(&lock);
    return ok;
}

/* Write commands replace a page (the device's erase/write operation). Program
 * commands can only clear bits. Erasing restores all bits to one. */
static int modify(uint32_t offset, const void *data, uint32_t length, int mode)
{
    pthread_mutex_lock(&lock);
    unsigned char bytes[4096];
    int ok = valid(offset, mode == 2 ? bytes : data, mode == 2 ? 0 : length);
    if (offset > capacity || length > capacity-offset) ok = 0;
    const unsigned char *input = data;
    while (ok && length) {
        uint32_t n = length < sizeof bytes ? length : sizeof bytes;
        if (mode == 2) memset(bytes, 0xff, n);
        else if (mode == 1) {
            ok = transfer(descriptor, offset, bytes, n, 0);
            for (uint32_t i = 0; i < n && ok; ++i) bytes[i] &= input[i];
        } else memcpy(bytes, input, n);
        if (ok) ok = transfer(descriptor, offset, bytes, n, 1);
        offset += n; length -= n;
        if (input) input += n;
    }
    if (ok) ok = fsync(descriptor) == 0;
    pthread_mutex_unlock(&lock);
    return ok;
}

int HG_BackupWrite(uint32_t offset, const void *data, uint32_t length, int program)
{ return modify(offset, data, length, program ? 1 : 0); }
int HG_BackupErase(uint32_t offset, uint32_t length)
{ return modify(offset, NULL, length, 2); }

int HG_BackupVerify(uint32_t offset, const void *data, uint32_t length)
{
    pthread_mutex_lock(&lock);
    int ok = valid(offset, data, length);
    unsigned char bytes[4096];
    const unsigned char *expected = data;
    while (ok && length) {
        uint32_t n = length < sizeof bytes ? length : sizeof bytes;
        ok = transfer(descriptor, offset, bytes, n, 0);
        if (ok && memcmp(bytes, expected, n)) { errno = EIO; ok = 0; }
        offset += n; expected += n; length -= n;
    }
    pthread_mutex_unlock(&lock);
    return ok;
}
