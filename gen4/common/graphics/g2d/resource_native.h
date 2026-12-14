#ifndef HG_RESOURCE_NATIVE_H
#define HG_RESOURCE_NATIVE_H
#include <stddef.h>
#include <stdint.h>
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
/* Sprite banks belong to the caller's heap. File views use native storage. */
void *HGDecodeCellBank(void *resource, unsigned heap,
                       void *(*allocateBank)(unsigned, size_t), void (*releaseBank)(void *));
void *HG_ResourceView(void *file,uint32_t block_signature);
int HG_ResourceIsNative(const void *descriptor);
void HG_ResourceRequireNative(const void *descriptor);
#ifdef __cplusplus
}
#endif
#endif
