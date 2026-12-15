/* SPDX-License-Identifier: MIT */
#include "pch/global_pch.h"
#include "heap.h"
#include "sprite.h"
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>

#include "applications/bag/main.h"
#include "applications/party_menu/context_menu.h"
#include "item_use_functions.h"
#include "list_menu.h"
#include "menu.h"
#include "character_sprite.h"
#include "pokemon.h"
#include "resource_native.h"
#include <nnsys/fnd.h>
#include <string.h>

/* Menu selections must survive the whole path from a table to the indirect call. */
_Static_assert(sizeof(PartyMenu_GetAction(0)) == sizeof(PartyMenuAction), "party action");
_Static_assert(sizeof(BagApplication_GetItemActionFunc(0)) == sizeof(ItemMenuUseFunc), "bag action");
_Static_assert(sizeof(ItemUseFunction_Get(0, 0)) == sizeof(ItemCheckUseFunc), "item action");
_Static_assert(sizeof(((StringList *)0)->index) == sizeof(PartyMenuAction), "choice storage");
_Static_assert(sizeof(Menu_ProcessInput(NULL)) == sizeof(PartyMenuAction), "menu result");
_Static_assert(sizeof(ListMenu_ProcessInput(NULL)) == sizeof(PartyMenuAction), "list result");

/* These services are outside this allocator regression. */
BOOL CommManager_IsInitialized(void) { return FALSE; }
void ErrorMessageReset_PrintErrorAndReset(void) { abort(); }
void ErrorHandling_AssertFail(void) { abort(); }

_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(CellAnimationData), "cell animation fits");
_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(VRamCellAnimationData), "VRAM animation fits");
_Static_assert(sizeof(((Sprite *)0)->animData) >= sizeof(MultiCellAnimationData), "multi-cell animation fits");
_Static_assert(offsetof(Sprite, animData) % _Alignof(MultiCellAnimationData) == 0, "native animation alignment");

static int game_heap(void)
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

static u8 *activeFile;
static unsigned decryptions, spots;
static void put16(u8 *p, u16 value) { p[0] = value; p[1] = value >> 8; }
static void put32(u8 *p, u32 value) { put16(p, value); put16(p + 2, value >> 16); }

/* Supply a synthetic two-frame NCGR through the actual heap and SDK decoder. */
void *NARC_AllocAndReadWholeMemberByIndexPair(enum NarcID narcID, int member, enum HeapID heapID)
{
    assert(narcID == NARC_INDEX_POKETOOL__POKEGRA__PL_POKEGRA && member == 3);
    activeFile = Heap_Alloc(heapID, 48 + 6400);
    assert(activeFile);
    memset(activeFile, 0, 48 + 6400);
    memcpy(activeFile, "RGCN", 4);
    put16(activeFile + 4, 0xFEFF); put16(activeFile + 6, 0x100);
    put32(activeFile + 8, 48 + 6400);
    put16(activeFile + 12, 16); put16(activeFile + 14, 1);
    memcpy(activeFile + 16, "RAHC", 4);
    put32(activeFile + 20, 32 + 6400);
    put16(activeFile + 24, 10); put16(activeFile + 26, 20);
    put32(activeFile + 28, GX_TEXFMT_PLTT16);
    put32(activeFile + 40, 6400); put32(activeFile + 44, 24);
    return activeFile;
}

/* Isolate the lifetime contract from the cipher and Spinda spot algorithm.
 * Cartridge-backed runtime checks exercise those real game implementations. */
void PokemonSprite_Decrypt(u8 *data, enum NarcID narcID)
{
    assert(HG_ResourceViewCount() == 1);
    assert(data == activeFile + 48);
    assert(narcID == NARC_INDEX_POKETOOL__POKEGRA__PL_POKEGRA);
    memset(data, 0x5A, 6400);
    ++decryptions;
}
void PokemonSprite_DrawSpindaSpots(u8 *data, u32 personality, BOOL animated)
{
    assert(HG_ResourceViewCount() == 1 && data == activeFile + 48);
    assert(personality == 0x12345678 && animated == FALSE);
    memset(data, 0x7B, 6400);
    ++spots;
}

static int character_sprite(void)
{
    _Alignas(32) static u8 arena[1024 * 1024];
    const HeapParam roots[] = {{0x40000, OS_ARENA_MAIN}};
    OS_SetArenaLo(OS_ARENA_MAIN, arena);
    OS_SetArenaHi(OS_ARENA_MAIN, arena + sizeof(arena));
    Heap_InitSystem(roots, 1, HEAP_ID_MAX, 4);
    assert(Heap_Create(0, HEAP_ID_BATTLE, 0x20000));
    u32 available = HeapExp_FndGetTotalFreeSize(HEAP_ID_BATTLE);
    u8 output[16 + 3200 + 16];
    for (int iteration = 0; iteration < 12; ++iteration) {
        int face = iteration % 2 ? FACE_FRONT : FACE_BACK;
        enum Species species = iteration % 3 ? SPECIES_NONE : SPECIES_SPINDA;
        BOOL spinda = face == FACE_FRONT && species == SPECIES_SPINDA;
        memset(output, 0xC3, sizeof(output));
        assert(HG_ResourceViewCount() == 0);
        CharacterSprite_LoadPokemonSprite(NARC_INDEX_POKETOOL__POKEGRA__PL_POKEGRA,
            3, HEAP_ID_BATTLE, output + 16, 0x12345678, FALSE, face, species);
        assert(HG_ResourceViewCount() == 0);
        assert(HeapExp_FndGetTotalFreeSize(HEAP_ID_BATTLE) == available);
        for (unsigned i = 0; i < sizeof(output); ++i) {
            assert(output[i] == (i < 16 || i >= 3216 ? 0xC3 : spinda ? 0x7B : 0x5A));
        }
    }
    assert(decryptions == 12 && spots == 2);
    Heap_Destroy(HEAP_ID_BATTLE);
    return 0;
}

static int nitrosystem_heap(void)
{
    _Alignas(32) static u8 storage[4096];
    assert((uintptr_t)storage > UINT32_MAX);
    assert(ALIGN_PTR(storage, 32) == storage);
    for (unsigned i = 1; i <= 32; ++i)
        assert(ALIGN_PTR(storage + i, 32) == storage + 32);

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

int main(int argc, char **argv)
{
    assert(argc == 2);
    if (!strcmp(argv[1], "game_heap")) return game_heap();
    if (!strcmp(argv[1], "character_sprite")) return character_sprite();
    if (!strcmp(argv[1], "nitrosystem_heap")) return nitrosystem_heap();
    return 2;
}
