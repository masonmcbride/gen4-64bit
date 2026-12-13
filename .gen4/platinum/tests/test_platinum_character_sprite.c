/* SPDX-License-Identifier: MIT */
#include "pch/global_pch.h"
#include "character_sprite.h"
#include "heap.h"
#include "pokemon.h"
#include "resource_native.h"
#include <assert.h>
#include <stdlib.h>

BOOL CommManager_IsInitialized(void) { return FALSE; }
void ErrorMessageReset_PrintErrorAndReset(void) { abort(); }
void ErrorHandling_AssertFail(void) { abort(); }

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

int main(void)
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
