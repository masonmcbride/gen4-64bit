/* SPDX-License-Identifier: MIT */
#include "pch/global_pch.h"
#include "heap.h"
#include "sprite.h"
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>

/* These services are outside this allocator regression. */
BOOL CommManager_IsInitialized(void) { return FALSE; }
void ErrorMessageReset_PrintErrorAndReset(void) { abort(); }
void ErrorHandling_AssertFail(void) { abort(); }

_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(CellAnimationData), "cell animation fits");
_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(VRamCellAnimationData), "VRAM animation fits");
_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(MultiCellAnimationData), "multi-cell animation fits");
_Static_assert(offsetof(Sprite, animData) % _Alignof(MultiCellAnimationData) == 0, "native animation alignment");

int main(void)
{
    _Alignas(32) static u8 arena[3 * 1024 * 1024];
    const HeapParam roots[] = {{0x140000, OS_ARENA_MAIN}};
    OS_SetArenaLo(OS_ARENA_MAIN, arena);
    OS_SetArenaHi(OS_ARENA_MAIN, arena + sizeof(arena));
    Heap_InitSystem(roots, 1, HEAP_ID_MAX, 4);
    u32 rootFree = HeapExp_FndGetTotalFreeSize(0);

    for (int iteration = 0; iteration < 3; ++iteration) {
        /* Field entry still needs native sprite objects after consuming nearly
         * the original 0xC4000-byte DS budget. Test the actual game heap API. */
        assert(Heap_Create(0, HEAP_ID_FIELD1, 0xC4000));
        void *scene = Heap_Alloc(HEAP_ID_FIELD1, 0xC4000 - 5000);
        assert(scene);
        Sprite *sprites = Heap_Alloc(HEAP_ID_FIELD1, 96 * sizeof(Sprite));
        Sprite **freeSprites = Heap_AllocAtEnd(HEAP_ID_FIELD1, 96 * sizeof(Sprite *));
        assert(sprites && freeSprites);
        assert((uintptr_t)sprites % _Alignof(Sprite) == 0);
        memset(sprites, 0x5A, 96 * sizeof(Sprite));
        assert(Heap_CreateAtEnd(HEAP_ID_FIELD1, HEAP_ID_FIELD2, 0x2000));
        void *nested = Heap_Alloc(HEAP_ID_FIELD2, 0x2000);
        assert(nested);
        Heap_Free(nested);
        Heap_Destroy(HEAP_ID_FIELD2);
        Heap_Free(freeSprites);
        Heap_Free(sprites);
        Heap_Free(scene);
        Heap_Destroy(HEAP_ID_FIELD1);
        assert(HeapExp_FndGetTotalFreeSize(0) == rootFree);
    }
    return 0;
}
