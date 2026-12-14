/* Inspect an existing Windows loader mapping, with explicit game-owned state.
 * CRT writable storage and automatic TLS/constructors cannot be reset as game
 * overlays. The resident registration path uses the same common lifecycle.
 * Included by platform/common/overlay_native.c. SPDX-License-Identifier: MIT */
#include "overlay_link_abi.h"

HG_OverlayImage *HG_InspectOverlayImage(const void *anchor)
{
    HMODULE module;
    if (!anchor || !GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
        GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCWSTR)anchor, &module)) {
        errno = ENOENT; return NULL;
    }
    const unsigned char *base = (const unsigned char *)module;
    const IMAGE_DOS_HEADER *dos = (const void *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE || dos->e_lfanew < 0) {
        errno = ENOEXEC; return NULL;
    }
    const IMAGE_NT_HEADERS64 *header = (const void *)(base + dos->e_lfanew);
    if (header->Signature != IMAGE_NT_SIGNATURE ||
        header->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC ||
        !(header->FileHeader.Characteristics & IMAGE_FILE_DLL)) {
        errno = ENOTSUP; return NULL;
    }
    for (HG_OverlayImage *p = images; p; p = p->next)
        if (p->header == header) { errno = EEXIST; return NULL; }
    if (header->OptionalHeader.NumberOfRvaAndSizes > IMAGE_DIRECTORY_ENTRY_TLS &&
        header->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_TLS].Size) {
        errno = ENOTSUP; return NULL;
    }
    /* PE linkers can merge .CRT into .rdata. Section names alone cannot prove
     * absence of automatic initialization. Windows overlay links must export
     * the sorted CRT range; normal CRT-managed DLLs are not resettable images. */
    const void *const *crt_begin = (const void *)GetProcAddress(module,"HG_OverlayCRTBegin");
    const void *const *crt_end = (const void *)GetProcAddress(module,"HG_OverlayCRTEnd");
    uintptr_t low=(uintptr_t)base,high=low+header->OptionalHeader.SizeOfImage;
    if (!crt_begin || !crt_end || (uintptr_t)crt_begin<low ||
        (uintptr_t)crt_end<(uintptr_t)crt_begin || (uintptr_t)crt_end>high-sizeof(void *) ||
        ((uintptr_t)crt_end-(uintptr_t)crt_begin)%sizeof(void *)) {
        errno=ENOTSUP;return NULL;
    }
    for (const void *const *p=crt_begin;p<=crt_end;++p)
        if (*p) { errno=ENOTSUP;return NULL; }
    /* The build validates the remaining MinGW relocation bookkeeping
     * against the link map before putting an image in the game launcher. */
    const uint32_t *link_abi = (const void *)GetProcAddress(module, "HG_OverlayLinkABI");
    int has_relocation_bookkeeping = (uintptr_t)link_abi >= low &&
        (uintptr_t)link_abi <= high - sizeof(*link_abi) && *link_abi == NTR_PE_OVERLAY_LINK_ABI;
    HG_OverlayImage *image = calloc(1, sizeof(*image));
    if (!image) return NULL;
    image->header = header;
    const IMAGE_SECTION_HEADER *section = IMAGE_FIRST_SECTION(header);
    for (unsigned i = 0; i < header->FileHeader.NumberOfSections; ++i, ++section) {
        size_t size = section->Misc.VirtualSize;
        if (!size) continue;
        if (section->VirtualAddress > header->OptionalHeader.SizeOfImage ||
            size > header->OptionalHeader.SizeOfImage - section->VirtualAddress) {
            errno = ENOEXEC; goto fail;
        }
        uintptr_t address = (uintptr_t)base + section->VirtualAddress;
        if (!add_range(&image->segments, address, size, 0)) goto fail;
        if (!memcmp(section->Name, ".CRT", 4) ||
            !memcmp(section->Name, ".ctors", 6) ||
            !memcmp(section->Name, ".tls", 4)) {
            errno = ENOTSUP; goto fail;
        }
        if (!memcmp(section->Name, ".ntrinit", 8)) {
            if (image->initializers || size % sizeof(void (*)(void)) ||
                address % _Alignof(void (*)(void))) { errno = ENOEXEC; goto fail; }
            image->initializers = (void (**)(void))address;
            image->initializer_count = size / sizeof(void (*)(void));
        } else if (!memcmp(section->Name, ".ntrdata", 8) ||
                   !memcmp(section->Name, ".ntrbss", 8)) {
            if (!(section->Characteristics & IMAGE_SCN_MEM_WRITE)) {
                errno = ENOTSUP; goto fail;
            }
            if (!add_range(&image->data, address, size, 1)) goto fail;
        } else if ((section->Characteristics & IMAGE_SCN_MEM_WRITE) &&
                   memcmp(section->Name, ".idata", 6) &&
                   !(has_relocation_bookkeeping && !memcmp(section->Name, ".data", 6))) {
            errno = ENOTSUP; goto fail;
        }
    }
    image->next = images; images = image; return image;
fail:
    {
        int error = errno;
        free_ranges(image->data); free_ranges(image->segments); free(image);
        errno = error; return NULL;
    }
}
