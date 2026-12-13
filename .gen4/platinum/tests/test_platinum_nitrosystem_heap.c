/* SPDX-License-Identifier: MIT */
#include <nitro.h>
#include <nnsys/fnd.h>
#include <assert.h>
#include <stdint.h>
#include <string.h>

int main(void)
{
    _Alignas(32) static u8 storage[4096];
    assert((uintptr_t)storage > UINT32_MAX);

    NNSFndHeapHandle root = NNS_FndCreateExpHeap(storage, sizeof(storage));
    assert(root != NNS_FND_HEAP_INVALID_HANDLE);
    u32 available = NNS_FndGetTotalFreeSizeForExpHeap(root);

    void *front = NNS_FndAllocFromExpHeapEx(root, 511, 4);
    void *back = NNS_FndAllocFromExpHeapEx(root, 63, -32);
    assert(front && back);
    assert((uintptr_t)front % _Alignof(void *) == 0);
    assert((uintptr_t)back % 32 == 0);
    memset(back, 0x67, 63);

    NNSFndHeapHandle nested = NNS_FndCreateFrmHeap(front, 511);
    assert(nested != NNS_FND_HEAP_INVALID_HANDLE);
    void *data = NNS_FndAllocFromFrmHeapEx(nested, 31, 4);
    assert(data && NNS_FndFindContainHeap(data) == nested);
    memset(data, 0x12, 31);
    NNS_FndDestroyFrmHeap(nested);
    assert(NNS_FndFindContainHeap(front) == root);

    for (int i = 0; i < 63; ++i) {
        assert(((u8 *)back)[i] == 0x67);
    }
    NNS_FndFreeToExpHeap(root, back);
    NNS_FndFreeToExpHeap(root, front);
    assert(NNS_FndGetTotalFreeSizeForExpHeap(root) == available);
    NNS_FndDestroyExpHeap(root);
    return 0;
}
