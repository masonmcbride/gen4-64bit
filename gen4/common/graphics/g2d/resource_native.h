/* SPDX-License-Identifier: MIT */
#ifndef HG_RESOURCE_NATIVE_H
#define HG_RESOURCE_NATIVE_H
#include <stdbool.h>
#include <stddef.h>
#include "../../runtime/byte_order.h"
#ifdef __cplusplus
extern "C" {
#endif
/* Heap hooks describe ownership, not resource contents. Views borrow immutable
 * payload bytes and are destroyed with their original owner (or whole heap). */
void HG_ResourceTrack(void *allocation,size_t size,unsigned heap);
void HG_ResourceRelease(void *allocation);
void HG_ResourceReleaseHeap(unsigned heap);
void HG_ResourceResize(void *allocation,size_t size);
size_t HG_ResourceViewCount(void);
size_t HG_ResourceFileSize(const void *file);
void *HG_ResourceView(void *file,uint32_t block_signature);
int HG_ResourceIsNative(const void *descriptor);
void HG_ResourceRequireNative(const void *descriptor);

typedef struct HG_NCLR_View {
    uint32_t format, extended, size;
    const unsigned char *colors;
} HG_NCLR_View;

typedef struct HG_NCGR_View {
    uint16_t height, width;
    uint32_t pixel_format, mapping, character_format, size;
    const unsigned char *pixels;
} HG_NCGR_View;

const unsigned char *hg_g2d_block(const void *bytes, size_t length,
                                 const char magic[4], const char tag[4], size_t *payload_size);
bool hg_nclr_decode(const void *bytes, size_t length, HG_NCLR_View *out);
bool hg_ncgr_decode(const void *bytes, size_t length, HG_NCGR_View *out);

#ifdef __cplusplus
}
#endif
#endif
