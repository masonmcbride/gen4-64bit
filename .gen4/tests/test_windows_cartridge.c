/* Exercise the cartridge transport with a disposable synthetic NitroFS header. */
#include <assert.h>
#include <ntr_host.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static void put32(uint8_t *bytes, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        bytes[i] = (uint8_t)(value >> (8 * i));
}

static void write_fixture(const char *path, const void *bytes, size_t count)
{
    FILE *file = fopen(path, "wb");
    assert(file);
    assert(fwrite(bytes, 1, count, file) == count);
    assert(fclose(file) == 0);
}

int main(int argc, char **argv)
{
    char path[MAX_PATH];
    assert(argc == 2 && GetTempFileNameA(argv[1], "ntr", 0, path));
    uint8_t image[16384] = {0};
    put32(image + 0x40, 0x200);
    put32(image + 0x48, 0x2000);
    put32(image + 0x50, 0x3000);
#ifdef HG_CARTRIDGE_PLATINUM
    memcpy(image + 12, "CPUE01", 6);
    put32(image + 0x44, 7092);
    put32(image + 0x4c, 3696);
    put32(image + 0x54, 3904);
#else
    memcpy(image + 12, "ADAJ01", 6);
    put32(image + 0x44, 2902);
    put32(image + 0x4c, 3072);
#endif
    put32(image + 0x15c, 12345);
    uint8_t header[0x160];
    memset(header, 0xa5, sizeof header);
    write_fixture(path, image, 1);
    assert(!HG_CartridgeInitialize(path, header));
    for (size_t i = 0; i < sizeof header; ++i)
        assert(header[i] == 0xa5);

    put32(image + 0x2000, 9);
    put32(image + 0x2004, 8);
    write_fixture(path, image, sizeof image);
    assert(!HG_CartridgeInitialize(path, header));
    put32(image + 0x2004, 10);
    write_fixture(path, image, sizeof image);
    assert(HG_CartridgeInitialize(path, header));
    assert(!HG_CartridgeInitialize(path, header));
    assert(memcmp(header, image, sizeof header) == 0);
    assert(HG_CartridgeIdentity() == (12345 ^ sizeof image));
    HG_CartridgeTransfer(0x2000, header, sizeof header);
    assert(memcmp(header, image + 0x2000, sizeof header) == 0);
    HG_CartridgeShutdown();
    assert(DeleteFileA(path));
    puts("Windows cartridge header, malformed extent rejection and readback passed");
}
