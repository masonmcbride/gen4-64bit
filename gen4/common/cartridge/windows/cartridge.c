/* Win32 file transport for the Silicon cartridge header and NitroFS checks. */
#define WIN32_LEAN_AND_MEAN
#include "../../runtime/windows/file.h"
#include <ntr_host.h>
#include <stdio.h>
#include <string.h>

static SRWLOCK cartridge_lock = SRWLOCK_INIT;
static HANDLE cartridge = INVALID_HANDLE_VALUE;
static const unsigned char *cartridge_view;
static uint64_t cartridge_size;
static uint32_t cartridge_identity;

static uint32_t word(const unsigned char *bytes)
{
    return bytes[0] | (uint32_t)bytes[1] << 8 | (uint32_t)bytes[2] << 16 |
           (uint32_t)bytes[3] << 24;
}

static int read_cartridge(HANDLE file, const unsigned char *view, uint32_t offset, void *dst, uint32_t length)
{
    if (!view)
        return HG_WindowsTransfer(file, offset, dst, length, 0);
    memcpy(dst, view + offset, length);
    return 1;
}

static int valid_header(HANDLE file, const unsigned char *view, const unsigned char *bytes, uint64_t size)
{
#if defined(HG_CARTRIDGE_PLATINUM)
    if (memcmp(bytes + 12, "CPUE01", 6) || bytes[0x1e] > 1 ||
        word(bytes + 0x44) != 7092 || word(bytes + 0x4c) != 3696 ||
        word(bytes + 0x54) != 3904)
        return 0;
#elif defined(HG_CARTRIDGE_HEARTGOLD)
    if (memcmp(bytes + 12, "ADAJ01", 6) || word(bytes + 0x44) != 2902 ||
        word(bytes + 0x4c) != 3072)
        return 0;
#else
#error "Select a supported game cartridge layout"
#endif
    for (unsigned i = 0x40; i <= 0x58; i += 8) {
        uint32_t offset = word(bytes + i);
        if (offset > size || word(bytes + i + 4) > size - offset)
            return 0;
    }
    unsigned char fat[3696];
    uint32_t fat_size = word(bytes + 0x4c);
    if (!read_cartridge(file, view, word(bytes + 0x48), fat, fat_size))
        return 0;
    for (uint32_t i = 0; i < fat_size; i += 8) {
        if (word(fat + i) > word(fat + i + 4) || word(fat + i + 4) > size)
            return 0;
    }
    return 1;
}

int HG_CartridgeInitialize(const char *path, void *header)
{
    if (!header || !path || !*path) {
        errno = EINVAL;
        return 0;
    }
    wchar_t *name = HG_WindowsPath(path);
    if (!name)
        return 0;
    AcquireSRWLockExclusive(&cartridge_lock);
    int ok = 0;
    if (cartridge != INVALID_HANDLE_VALUE) {
        errno = EBUSY;
        goto done;
    }
    HANDLE file = CreateFileW(name, GENERIC_READ, FILE_SHARE_READ, NULL,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        HG_WindowsFileError();
        goto done;
    }
    LARGE_INTEGER size;
    unsigned char bytes[0x160];
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &size) ||
        size.QuadPart < sizeof bytes || size.QuadPart > UINT32_MAX) {
        CloseHandle(file);
        errno = EINVAL;
        goto done;
    }
    // Mapping avoids a filesystem round trip for each small NitroFS read.
    // Share types that do not support mapping still use the descriptor.
    HANDLE mapping = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
    const unsigned char *view = NULL;
    if (mapping) {
        view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0);
        CloseHandle(mapping);
    }
    if (!read_cartridge(file, view, 0, bytes, sizeof bytes) ||
        !valid_header(file, view, bytes, (uint64_t)size.QuadPart)) {
        if (view) UnmapViewOfFile(view);
        CloseHandle(file);
        errno = EINVAL;
        goto done;
    }
    cartridge = file;
    cartridge_view = view;
    cartridge_size = (uint64_t)size.QuadPart;
    cartridge_identity = word(bytes + 0x15c) ^ (uint32_t)cartridge_size;
    memcpy(header, bytes, sizeof bytes);
    ok = 1;
done:
    ReleaseSRWLockExclusive(&cartridge_lock);
    free(name);
    return ok;
}

void HG_CartridgeTransfer(uint32_t offset, void *dst, uint32_t length)
{
    AcquireSRWLockExclusive(&cartridge_lock);
    if (cartridge == INVALID_HANDLE_VALUE || offset > cartridge_size ||
        length > cartridge_size - offset || (length && !dst) ||
        length > UINTPTR_MAX - (uintptr_t)dst) {
        errno = EINVAL;
        perror("native CARD transfer");
        abort();
    }
    if (length && !read_cartridge(cartridge, cartridge_view, offset, dst, length)) {
        perror("native CARD transfer");
        abort();
    }
    ReleaseSRWLockExclusive(&cartridge_lock);
}

uint32_t HG_CartridgeIdentity(void)
{
    AcquireSRWLockShared(&cartridge_lock);
    if (cartridge == INVALID_HANDLE_VALUE)
        abort();
    uint32_t identity = cartridge_identity;
    ReleaseSRWLockShared(&cartridge_lock);
    return identity;
}

void HG_CartridgeShutdown(void)
{
    AcquireSRWLockExclusive(&cartridge_lock);
    if (cartridge_view)
        UnmapViewOfFile(cartridge_view);
    cartridge_view = NULL;
    if (cartridge != INVALID_HANDLE_VALUE)
        CloseHandle(cartridge);
    cartridge = INVALID_HANDLE_VALUE;
    cartridge_size = 0;
    ReleaseSRWLockExclusive(&cartridge_lock);
}
