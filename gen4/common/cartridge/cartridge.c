/* SPDX-License-Identifier: MIT */
#include "../runtime/image_file.h"
#include "../runtime/byte_order.h"
#include <errno.h>
#include <ntr_host.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static HGFileLock cartridge_lock = HG_FILE_LOCK;
static HGImageFile cartridge;
static uint32_t identity;

static int valid_header(const unsigned char *bytes, uint64_t size)
{
#if defined(HG_CARTRIDGE_PLATINUM)
    if (memcmp(bytes + 12, "CPUE01", 6) || bytes[0x1e] > 1 ||
        HG_ReadLE32(bytes + 0x44) != 7092 || HG_ReadLE32(bytes + 0x4c) != 3696 ||
        HG_ReadLE32(bytes + 0x54) != 3904)
        return 0;
#elif defined(HG_CARTRIDGE_HEARTGOLD)
    if (memcmp(bytes + 12, "ADAJ01", 6) || HG_ReadLE32(bytes + 0x44) != 2902 ||
        HG_ReadLE32(bytes + 0x4c) != 3072)
        return 0;
#else
#error "Select a supported game cartridge layout"
#endif
    for (unsigned i = 0x40; i <= 0x58; i += 8) {
        uint32_t offset = HG_ReadLE32(bytes + i);
        if (offset > size || HG_ReadLE32(bytes + i + 4) > size - offset)
            return 0;
    }
    unsigned char fat[3696];
    uint32_t fat_size = HG_ReadLE32(bytes + 0x4c);
    if (!HG_ImageTransfer(&cartridge, HG_ReadLE32(bytes + 0x48), fat, fat_size, HG_READ))
        return 0;
    for (uint32_t i = 0; i < fat_size; i += 8) {
        uint32_t end = HG_ReadLE32(fat + i + 4);
        if (HG_ReadLE32(fat + i) > end || end > size)
            return 0;
    }
    return 1;
}

int HG_CartridgeInitialize(const char *path, void *header) {
    if (!header) {
        errno = EINVAL;
        return 0;
    }
    HG_FileAcquire(&cartridge_lock);
    int ok = 0;
    unsigned char bytes[0x160];
    if (cartridge.initialized) {
        errno = EBUSY;
    } else if (HG_ImageOpen(&cartridge, path, HG_IMAGE_ROM, 0)) {
        if (HG_ImageTransfer(&cartridge, 0, bytes, sizeof bytes, HG_READ) && valid_header(bytes, cartridge.size)) {
            identity = HG_ReadLE32(bytes + 0x15c) ^ (uint32_t)cartridge.size;
            memcpy(header, bytes, sizeof bytes);
            ok = 1;
        } else {
            HG_ImageClose(&cartridge);
            errno = EINVAL;
        }
    }
    HG_FileRelease(&cartridge_lock);
    return ok;
}

void HG_CartridgeTransfer(uint32_t offset, void *dst, uint32_t length) {
    HG_FileAcquire(&cartridge_lock);
    if (!HG_ImageTransfer(&cartridge, offset, dst, length, HG_READ)) {
        perror("native CARD transfer");
        abort();
    }
    HG_FileRelease(&cartridge_lock);
}

uint32_t HG_CartridgeIdentity(void) {
    HG_FileAcquire(&cartridge_lock);
    if (!cartridge.initialized) abort();
    uint32_t result = identity;
    HG_FileRelease(&cartridge_lock);
    return result;
}

void HG_CartridgeShutdown(void) {
    HG_FileAcquire(&cartridge_lock);
    HG_ImageClose(&cartridge);
    HG_FileRelease(&cartridge_lock);
}

static HGFileLock backup_lock = HG_FILE_LOCK;
static HGImageFile backup;

int HG_BackupOpen(const char *path, uint32_t size) {
    HG_FileAcquire(&backup_lock);
    int ok = HG_ImageOpen(&backup, path, HG_IMAGE_BACKUP, size);
    HG_FileRelease(&backup_lock);
    return ok;
}

int HG_BackupSync(void) {
    HG_FileAcquire(&backup_lock);
    int ok = HG_ImageSync(&backup);
    HG_FileRelease(&backup_lock);
    return ok;
}

void HG_BackupClose(void) {
    HG_FileAcquire(&backup_lock);
    HG_ImageClose(&backup);
    HG_FileRelease(&backup_lock);
}

uint32_t HG_BackupSize(void) {
    HG_FileAcquire(&backup_lock);
    uint32_t result = (uint32_t)backup.size;
    HG_FileRelease(&backup_lock);
    return result;
}

static int flash(HGImageOperation op, uint32_t offset, void *data, uint32_t length) {
    HG_FileAcquire(&backup_lock);
    bool ok = HG_ImageTransfer(&backup, offset, data, length, op);
    HG_FileRelease(&backup_lock);
    return ok;
}

int HG_BackupRead(uint32_t offset, void *data, uint32_t length) {
    return flash(HG_READ, offset, data, length);
}

int HG_BackupWrite(uint32_t offset, const void *data, uint32_t length, int program) {
    return flash(program ? HG_PROGRAM : HG_WRITE, offset, (void *)data, length);
}

int HG_BackupErase(uint32_t offset, uint32_t length) {
    return flash(HG_ERASE, offset, NULL, length);
}

int HG_BackupVerify(uint32_t offset, const void *data, uint32_t length) {
    return flash(HG_VERIFY, offset, (void *)data, length);
}
