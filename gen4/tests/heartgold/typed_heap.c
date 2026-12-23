/* Compile the same two types for both sides of docs/compilation.svg. */
typedef unsigned short u16;
typedef unsigned int u32;
typedef struct { u32 id; u16 *hp; } HUD;
typedef struct { u32 count; u16 *lead; u16 hp[4]; } Party;

#ifdef GUEST
_Static_assert(sizeof(HUD) == 8 && sizeof(Party) == 16, "DS sizes");
_Static_assert(__builtin_offsetof(Party, hp[2]) == 12, "DS interior address");

u32 hit(HUD *hud, Party *party) {
    hud->hp = party->lead = &party->hp[2];
    *hud->hp -= 7;
    return *party->lead;
}
#else
#include "guest32/guest32.h"
#include <assert.h>
#include <stddef.h>
#include <stdlib.h>

_Static_assert(sizeof(HUD) == 16 && sizeof(Party) == 24, "native sizes");
_Static_assert(offsetof(Party, hp[2]) == 20, "native interior address");
extern u32 hit(void *ram, u32 hud, u32 party);

int main(void) {
    enum { H = 0x02001000, P = 0x02001040 };
    void *ram = g32_create_ds(0x02002000);
    HUD *hud = calloc(1, sizeof *hud);
    Party *party = calloc(1, sizeof *party);
    assert(ram && hud && party);
    *hud = (HUD){ .id = 3 };
    *party = (Party){ .count = 4, .hp = { 18, 56, 42, 21 } };
    const G32_Field hud_fields[] = {
        { 0, offsetof(HUD, id), 4, G32_FIELD_SCALAR, 0 },
        { 4, offsetof(HUD, hp), 4, G32_FIELD_DATA_POINTER, 2 },
    };
    const G32_Field party_fields[] = {
        { 0, offsetof(Party, count), 4, G32_FIELD_SCALAR, 0 },
        { 4, offsetof(Party, lead), 4, G32_FIELD_DATA_POINTER, 2 },
        { 8, offsetof(Party, hp), 8, G32_FIELD_SCALAR, 0 },
    };
    const G32_TypedRange objects[] = {
        { H, 8, sizeof *hud, hud, hud_fields, 2 },
        { P, 16, sizeof *party, party, party_fields, 3 },
    };
    assert(g32_bind_typed_ranges(ram, objects, 2));
    assert(hit(ram, H, P) == 35);
    assert(hud->hp == &party->hp[2] && party->lead == hud->hp);
    assert(g32_read_bits(ram, H + 4, 4, 0) == P + 12);
    assert(g32_read_bits(ram, P + 4, 4, 0) == P + 12);
    assert(hud->id == 3 && party->count == 4);
    assert(party->hp[0] == 18 && party->hp[1] == 56 && party->hp[2] == 35 && party->hp[3] == 21);
    g32_destroy(ram);
    free(party);
    free(hud);
}
#endif
