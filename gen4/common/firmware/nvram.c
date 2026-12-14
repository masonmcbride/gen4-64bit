/* Host SPI firmware service for original NitroDWC. */
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include "../runtime/windows/file.h"
#else
#define _POSIX_C_SOURCE 200809L
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif
#include <fcntl.h>
#include <pthread.h>
#include <sys/stat.h>
#include <unistd.h>
#endif
#ifdef HG_NVRAM_UNIT_TEST
#include "test_nvram_nitro.h"
#else
#include <nitro.h>
#endif
#include "nvram.h"
#include <stdint.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FLASH_SIZE 0x40000u
#define BIND_CAP 32
static uint32_t flash_size;
static int wel;
static uint16_t words[16];
static unsigned expected, bad, active;
static struct {uint32_t id, bytes; void *ptr;} binds[BIND_CAP];
static uint32_t serial;

#ifdef _WIN32
static HANDLE flash_file = INVALID_HANDLE_VALUE;
static SRWLOCK flash_io_lock = SRWLOCK_INIT;
static SRWLOCK lock = SRWLOCK_INIT;
static int is_open(void) { return flash_file != INVALID_HANDLE_VALUE; }
static void acquire(void) { AcquireSRWLockExclusive(&lock); }
static void release(void) { ReleaseSRWLockExclusive(&lock); }
static void close_flash(void) {
    CloseHandle(flash_file);
    flash_file = INVALID_HANDLE_VALUE;
}

static int io(uint32_t pos, void *ptr, uint32_t bytes, int writing)
{
    AcquireSRWLockExclusive(&flash_io_lock);
    int ok = HG_WindowsTransfer(flash_file, pos, ptr, bytes, writing);
    if (ok && writing && !FlushFileBuffers(flash_file))
        ok = HG_WindowsFileError();
    ReleaseSRWLockExclusive(&flash_io_lock);
    return ok;
}
#else
static int flash_fd = -1;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int is_open(void) { return flash_fd >= 0; }
static void acquire(void) { pthread_mutex_lock(&lock); }
static void release(void) { pthread_mutex_unlock(&lock); }
static void close_flash(void) {
    close(flash_fd);
    flash_fd = -1;
}

static int io(uint32_t pos, void *ptr, uint32_t bytes, int writing) {
    uint32_t done = 0;
    while (done < bytes) {
        ssize_t n = writing ? pwrite(flash_fd, (char *)ptr+done, bytes-done, pos+done)
                            : pread(flash_fd, (char *)ptr+done, bytes-done, pos+done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        done += (uint32_t)n;
    }
    return 1;
}
#endif

static int write_page(uint32_t pos, void *ptr, uint32_t bytes) {
    if (!io(pos, ptr, bytes, 1)) return 0;
#ifdef _WIN32
    return 1;  /* io flushes the file under the Win32 transfer lock. */
#else
    return fsync(flash_fd) == 0;
#endif
}

static _Thread_local uint32_t transaction_owner;
void HG_NVRAM_Lock(uint32_t owner) {
    if (!owner || transaction_owner) abort();
    acquire(); transaction_owner=owner;
}
void HG_NVRAM_Unlock(uint32_t owner) {
    if (!owner || transaction_owner!=owner) abort();
    transaction_owner=0; release();
}
uint8_t HG_NVRAM_ReadStatus(void) {
    if(!transaction_owner)acquire();
    uint8_t status=wel?2:0;
    if(!transaction_owner)release();
    return status;
}
void HG_NVRAM_Reset(void) {
    if(!transaction_owner)acquire();
    wel=0;
    if(!transaction_owner)release();
}

static int span(uint32_t pos, uint32_t bytes) {
    return bytes && pos <= flash_size && bytes <= flash_size-pos;
}
int HG_NVRAM_ReadBytes(uint32_t address,void *out,uint32_t bytes){
    if(!out||!is_open()||!span(address,bytes))return 0;
    if(!transaction_owner)acquire();
    int result=io(address,out,bytes,0);
    if(!transaction_owner)release();
    return result;
}
uint32_t HG_NVRAM_BindBuffer(void *p, uint32_t bytes) {
    if (!is_open() || !p || !bytes) return 0;
    uint32_t id = 0;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (!binds[i].ptr && serial < 0x0fffffffu) {
        id = 0xe0000000u | ++serial;
        binds[i].id=id; binds[i].ptr=p; binds[i].bytes=bytes; break;
    }
    release();
    return id;
}
void HG_NVRAM_UnbindBuffer(uint32_t id, void *p, uint32_t bytes) {
    if (!id) return;
    int found=0;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (binds[i].id==id && binds[i].ptr==p && binds[i].bytes==bytes) {
        memset(&binds[i],0,sizeof binds[i]); found=1; break;
    }
    release();
    if (!found) abort();
}
static void *resolve(uint32_t id, uint32_t bytes) {
    void *p=NULL;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (binds[i].id==id && binds[i].ptr && bytes<=binds[i].bytes) {
        p=binds[i].ptr; break;
    }
    release();
    return p;
}
static uint8_t execute(uint8_t command, unsigned count) {
    uint32_t addr=((uint32_t)(words[0]&255)<<16)|words[1], size=0, id=0;
    void *ptr;
    switch (command) {
    case 0x20: if(count!=1)return 2; wel=1; return 0; // WREN
    case 0x21: case 0x2d: if(count!=1)return 2; wel=0; return 0; // WRDI/reset
    case 0x22: // RDSR, split pointer in three original SPI words
        if(count!=3)return 2;
        id=((uint32_t)(words[0]&255)<<24)|((uint32_t)words[1]<<8)|(words[2]>>8);
        ptr=resolve(id,1); if(!ptr)return 2;
        *(uint8_t *)ptr=wel?2:0; return 0;
    case 0x23: case 0x24: // READ
        if(count!=6)return 2;
        size=((uint32_t)words[2]<<16)|words[3];
        id=((uint32_t)words[4]<<16)|words[5];
        if(!span(addr,size) || !(ptr=resolve(id,size)))return 2;
        return io(addr,ptr,size,0)?0:3;
    case 0x25: case 0x26: // original page-write protocol
        if(count!=5)return 2;
        size=words[2]; id=((uint32_t)words[3]<<16)|words[4];
        if(!span(addr,size) || !(ptr=resolve(id,size)))return 2;
        if(!wel)return 3;
        wel=0;
        if(size > 256-(addr&255))size=256-(addr&255);
        return write_page(addr, ptr, size) ? 0:3;
    default: return 1; // do not invent unsupported firmware operations
    }
}
static void on_nvram(PXIFifoTag tag, uPtr raw, BOOL err) {
    if (tag!=PXI_FIFO_TAG_NVRAM || raw>UINT32_MAX) abort();
    uint32_t word=(uint32_t)raw;
    if(word&0x02000000u) {expected=bad=0; active=1; memset(words,0,sizeof words);}
    if(!active)return;
    unsigned index=(word>>16)&15u;
    if(err || index!=expected || expected>=16)bad=1;
    else {words[index]=(uint16_t)word; expected++;}
    if(!(word&0x01000000u))return;
    uint8_t cmd=(uint8_t)(words[0]>>8);
    uint8_t status=bad?2:execute(cmd,expected);
    active=0;
    uint32_t answer=0x03000000u|((uint32_t)(cmd|0x80)<<8)|status;
    if(PXI_SendWordByFifo7(PXI_FIFO_TAG_NVRAM,answer,FALSE)!=PXI_FIFO_SUCCESS)abort();
}

int HG_NVRAM_Initialize(const char *path)
{
    if (is_open() || !path || !*path) {
        errno = EINVAL;
        return 0;
    }
#ifdef _WIN32
    wchar_t *name = HG_WindowsPath(path);
    if (!name)
        return 0;
    DWORD flags = FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT;
    HANDLE file = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ,
                              NULL, CREATE_NEW, flags, NULL);
    int created = file != INVALID_HANDLE_VALUE;
    if (!created && (GetLastError() == ERROR_FILE_EXISTS || GetLastError() == ERROR_ALREADY_EXISTS))
        file = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ,
                           NULL, OPEN_EXISTING, flags, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        free(name);
        return HG_WindowsFileError();
    }
    flash_file = file;
    FILE_ATTRIBUTE_TAG_INFO attributes;
    if (GetFileType(file) != FILE_TYPE_DISK ||
        !GetFileInformationByHandleEx(file, FileAttributeTagInfo, &attributes, sizeof attributes) ||
        (attributes.FileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY)))
        goto fail;
#else
    int fd = open(path, O_RDWR | O_NOFOLLOW | O_CLOEXEC | O_CREAT | O_EXCL, 0600);
    int created = fd >= 0;
    if (!created && errno == EEXIST)
        fd = open(path, O_RDWR | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 0;
    flash_fd = fd;
#endif
    if (created) {
        uint8_t blank[4096];
        memset(blank, 0xff, sizeof blank);
        for (uint32_t i = 0; i < FLASH_SIZE; i += sizeof blank)
            if (!io(i, blank, sizeof blank, 1))
                goto fail;
        uint8_t location[2] = {0xc0, 0x7f}; /* 0x3fe00 / 8; DWC pages start at 0x3fa00. */
        if (!write_page(0x20, location, sizeof location))
            goto fail;
    }
#ifdef _WIN32
    LARGE_INTEGER size;
    if (!GetFileSizeEx(file, &size)) goto fail;
    int64_t length = size.QuadPart;
#else
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) goto fail;
    int64_t length = st.st_size;
#endif
    if (length != FLASH_SIZE && length != 2 * FLASH_SIZE) goto fail;
    flash_size = (uint32_t)length;
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, on_nvram);
    if (!PXI_IsCallbackReady(PXI_FIFO_TAG_NVRAM, PXI_PROC_ARM7)) {
        PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, NULL);
        goto fail;
    }
#ifdef _WIN32
    free(name);
#endif
    return 1;
fail:
    close_flash();
    flash_size = 0;
#ifdef _WIN32
    if (created) DeleteFileW(name);
    free(name);
#else
    if (created) unlink(path);
#endif
    return 0;
}

void HG_NVRAM_Shutdown(void)
{
    if (!is_open()) return;
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, NULL);
    close_flash();
    flash_size = 0;
}
