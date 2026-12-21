/* The local planner can request a button, an unlocked Fly destination or,
 * in the Pineco routine only, give the party's Impish Pineco an Exp. Share.
 * Game state, field move checks and task creation stay on the frame thread. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "bag.h"
#include "field_system.h"
#include "field_move.h"
#include "field_warp_state.h"
#include "main.h"
#include "map_header.h"
#include "map_object.h"
#include "party_menu.h"
#include "player_avatar.h"
#include "player_avatar_movement.h"
#include "player_data.h"
#include "script_manager.h"
#include "spawn_warp_lookup_internal.h"
#include "sys_flags.h"
#include "task.h"
#include "battle/battle_input.h"
#include "constants/battle_menu.h"
#include "constants/field_move_response.h"
#include "constants/flags.h"
#include "constants/global_fieldmap.h"
#include "constants/heap.h"
#include "constants/items.h"
#include "constants/moves.h"
#include "constants/pokemon.h"
#include "constants/spawns.h"
#include "constants/species.h"
#include "constants/trainers.h"

// main.c keeps the type of its public overlay state private.
extern struct MainOverlayState {
    FSOverlayID mainOverlayId;
    OverlayManager *overlayManager;
    FSOverlayID queuedMainOverlayId;
    const OverlayManagerTemplate *queuedMainOverlayTemplate;
    MainOverlayArgs args;
} gMainOverlayState;
extern const OverlayManagerTemplate gOverlayTemplate_Battle;
extern void HG_RuntimeSetFastForward(int enabled);

static int battle_frame(OverlayManager *child, char *out, size_t size)
{
    if (child->template.exec != gOverlayTemplate_Battle.exec) return -1;
    BattleSetup *setup = child->args;
    if (!setup || setup->battleSpecial) return -1;
    BOOL roamer = setup->battleType == BATTLE_TYPE_ROAMER;
    if (setup->battleType != BATTLE_TYPE_NONE && !roamer) return -1;
    // Battle_Run uses the same data pointer for several different work types.
    enum { BSTATE_BATTLE_MAIN = 9 };
    if (child->exec_state != 2 || child->proc_state != BSTATE_BATTLE_MAIN)
        return snprintf(out, size, "{\"stage\":\"transition\"}\n");
    BattleSystem *bs = child->data;
    if (!bs || !bs->ctx || !bs->battleInput || bs->maxBattlers != 2) return -1;
    BattleInput *input = bs->battleInput;
    BattleMenuCursor cursor = input->menuCursor;
    BattleMon *lead = &bs->ctx->battleMons[BATTLER_PLAYER];
    BattleMon *foe = &bs->ctx->battleMons[BATTLER_ENEMY];
    if (foe->shiny) {
        fprintf(stderr, "[EV] Shiny encounter. Take control!\n");
        return -1;
    }
    const char *menu;
    switch (input->curMenuId) {
    case BATTLE_MENU_NONE:
    case BATTLE_MENU_0: menu = "text"; break;
    case BATTLE_MENU_MAIN_INITIAL:
    case BATTLE_MENU_MAIN:
    case BATTLE_MENU_3: menu = foe->hp > 0 ? "command" : "text"; break;
    // The previous menu ID can persist through the level-up stat panels.
    // Those panels wait for a face button and ignore directional input.
    case BATTLE_MENU_FIGHT: menu = foe->hp > 0 ? "moves" : "text"; break;
    case BATTLE_MENU_KEEP_FORGET_MOVE: menu = "keep"; break;
    case BATTLE_MENU_GIVE_UP_ON_MOVE: menu = "confirmkeep"; break;
    default: return -1; // Hand back switching and other prompts.
    }
    return snprintf(out, size,
        "{\"stage\":\"battle\",\"menu\":\"%s\",\"cursor\":[%d,%d,%d],"
        "\"foe\":%u,\"level\":%u,\"roamer\":%d,\"identity\":%u,\"species\":%u,\"hp\":%d,"
        "\"moves\":[%u,%u,%u,%u],\"pp\":[%u,%u,%u,%u]}\n",
        menu, cursor.enabled, cursor.menuX, cursor.menuY,
        foe->species, foe->level, roamer, lead->personality, lead->species, lead->hp,
        lead->moves[0], lead->moves[1], lead->moves[2], lead->moves[3],
        lead->movePPCur[0], lead->movePPCur[1], lead->movePPCur[2], lead->movePPCur[3]);
}

// The first 24 spawn entries are in Fly flag order within each region.
// Use the game's spawn table for coordinates, including the differently
// named Cianwood, Goldenrod and Ecruteak entries in the source.
static u32 fly_options(FieldSystem *fs, int *slot)
{
    FieldMoveCheckFunc check = FieldMove_GetMoveFunc(FIELD_MOVE_FUNC_CHECK,
        PARTY_MENU_ACTION_RETURN_FLY - PARTY_MENU_ACTION_RETURN_FIELD_MOVE_BEGIN);
    FieldMoveCheckData data = { .mapId = fs->location->mapId, .fieldSystem = fs };
    if (check(&data) != FIELD_MOVE_RESPONSE_OK) return 0;
    Party *party = SaveArray_Party_Get(fs->saveData);
    for (*slot = 0; *slot < Party_GetCount(party); ++*slot) {
        Pokemon *mon = Party_GetMonByIndex(party, *slot);
        if (!GetMonData(mon, MON_DATA_IS_EGG, NULL) && MonHasMove(mon, MOVE_FLY)) break;
    }
    if (*slot == Party_GetCount(party)) return 0;
    SaveVarsFlags *flags = Save_VarsFlags_Get(fs->saveData);
    u32 mask = 0;
    for (int id = SPAWN_NEW_BARK; id <= SPAWN_SAFARI; ++id) {
        int flag = id == SPAWN_SAFARI ? FLYPOINT_SAFARI :
                   id >= SPAWN_PALLET ? FLYPOINT_PALLET + id - SPAWN_PALLET :
                                       FLYPOINT_NEW_BARK + id - SPAWN_NEW_BARK;
        Location dest;
        GetFlyWarpData(id, &dest);
        if (MapHeader_GetRegionNo(data.mapId) == MapHeader_GetRegionNo(dest.mapId) &&
            Save_VarsFlags_FlypointFlagAction(flags, FLAG_ACTION_CHECK, flag))
            mask |= 1u << id;
    }
    return mask;
}

static Pokemon *find_pineco(Party *party)
{
    Pokemon *target = NULL;
    for (int i = 1; i < Party_GetCount(party); ++i) {
        Pokemon *mon = Party_GetMonByIndex(party, i);
        u32 species = GetMonData(mon, MON_DATA_SPECIES_OR_EGG, NULL);
        if ((species == SPECIES_PINECO || species == SPECIES_FORRETRESS) && GetMonNature(mon) == NATURE_IMPISH) {
            if (target) return NULL;
            target = mon;
        }
    }
    return target;
}

static int field_frame(FieldSystem *fs, char *out, size_t size, u32 *fly, int *slot, Pokemon **recipient)
{
    PlayerAvatar *avatar = fs->playerAvatar;
    Party *party = SaveArray_Party_Get(fs->saveData);
    if (!avatar || !avatar->mapObject || !fs->location || !Party_GetCount(party) ||
        PlayerAvatar_GetState(avatar) != PLAYER_STATE_WALKING) return -1;
    Pokemon *lead = Party_GetMonByIndex(party, 0);
    char share[192] = "";
    if (getenv("HEARTGOLD_EV_PINECO")) {
        Pokemon *mon = find_pineco(party);
        if (!mon || GetMonData(lead, MON_DATA_SPECIES_OR_EGG, NULL) != SPECIES_STARYU) {
            fprintf(stderr, "[EV] Need Staryu first and one Impish Pineco or Forretress in the party\n");
            return -1;
        }
        *recipient = mon;
#define TARGET(field) GetMonData(mon, MON_DATA_##field, NULL)
        snprintf(share, sizeof(share),
                 "\"share\":{\"identity\":%u,\"level\":%u,\"hp\":%u,\"item\":%u,\"pokerus\":%u,"
                 "\"ev\":[%u,%u,%u,%u,%u,%u]},",
                 TARGET(PERSONALITY), TARGET(LEVEL), TARGET(HP), TARGET(HELD_ITEM), TARGET(POKERUS),
                 TARGET(HP_EV), TARGET(ATK_EV), TARGET(DEF_EV), TARGET(SPEED_EV), TARGET(SPATK_EV), TARGET(SPDEF_EV));
#undef TARGET
    }
    if (getenv("HEARTGOLD_EV_FLY")) *fly = fly_options(fs, slot);
    // Trainer battles end automation, so the flags stay fixed for this run.
    static char defeated[LAST_TRAINER_INDEX / 4 + 2];
    if (!defeated[0]) {
        for (int i = 0; i <= LAST_TRAINER_INDEX / 4; ++i) {
            unsigned bits = 0;
            for (int j = 0; j < 4; ++j) {
                int id = 4 * i + j;
                if (id >= FIRST_TRAINER_INDEX && id <= LAST_TRAINER_INDEX &&
                    TrainerFlagCheck(fs->saveData, id)) bits |= 1u << j;
            }
            defeated[LAST_TRAINER_INDEX / 4 - i] = "0123456789abcdef"[bits];
        }
    }
#define MON(field) GetMonData(lead, MON_DATA_##field, NULL)
    return snprintf(out, size,
        "{\"stage\":\"field\",%s\"pos\":[%d,%u,%u],\"facing\":%u,\"period\":%d,"
        "\"fly\":%u,\"badges\":%d,\"defeated\":\"%s\","
        "\"species\":%u,\"identity\":%u,\"level\":%u,\"item\":%u,\"pokerus\":%u,"
        "\"hp\":%u,\"max_hp\":%u,\"status\":%u,\"ev\":[%u,%u,%u,%u,%u,%u],"
        "\"moves\":[%u,%u,%u,%u],\"pp\":[%u,%u,%u,%u]}\n",
        share, fs->location->mapId, PlayerAvatar_GetXCoord(avatar), PlayerAvatar_GetZCoord(avatar),
        PlayerAvatar_GetFacingDirection(avatar), GF_RTC_GetTimeOfDayWildParam(),
        *fly, PlayerProfile_CountBadges(Save_PlayerData_GetProfile(fs->saveData)), defeated,
        MON(SPECIES_OR_EGG), MON(PERSONALITY), MON(LEVEL), MON(HELD_ITEM), MON(POKERUS),
        MON(HP), MON(MAX_HP), MON(STATUS), MON(HP_EV), MON(ATK_EV), MON(DEF_EV),
        MON(SPEED_EV), MON(SPATK_EV), MON(SPDEF_EV),
        MON(MOVE1), MON(MOVE2), MON(MOVE3), MON(MOVE4),
        MON(MOVE1_PP), MON(MOVE2_PP), MON(MOVE3_PP), MON(MOVE4_PP));
#undef MON
}

static int planner_connect(const char *path)
{
    struct sockaddr_un address = { .sun_family = AF_UNIX };
    if (strlen(path) >= sizeof(address.sun_path)) return -1;
    strcpy(address.sun_path, path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int yes = 1;
    struct timeval timeout = { .tv_sec = 3 };
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes)) ||
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) ||
        connect(fd, (struct sockaddr *)&address, sizeof(address))) {
        close(fd);
        return -1;
    }
    return fd;
}

uint16_t HG_EVInput(uint16_t buttons, int touch)
{
    static int fd = -1, disabled, ready;
    if (disabled) return buttons;
    const char *path = getenv("HEARTGOLD_EV_SOCKET");
    if (!path || !*path) {
        disabled = 1;
        return buttons;
    }
    OverlayManager *main = gMainOverlayState.overlayManager;
    FieldSystem *fs = main && main->template.exec == Field_AppExec && main->exec_state == 2
        ? main->data : NULL;
    if (fd < 0) {
        // Let the player continue their save normally and release all keys.
        if (!fs || buttons || touch || !FieldSystem_IsPlayerMovementAllowed(fs)) {
            ready = 0;
            return buttons;
        }
        if (++ready < 30) return buttons;
        const char *wanted = getenv("HEARTGOLD_EV_LEAD");
        if (wanted) {
            Party *party = SaveArray_Party_Get(fs->saveData);
            if (!Party_GetCount(party)) return buttons;
            Pokemon *lead = Party_GetMonByIndex(party, 0);
            if (GetMonData(lead, MON_DATA_SPECIES_OR_EGG, NULL) != atoi(wanted) ||
                (getenv("HEARTGOLD_EV_BRACE") && GetMonData(lead, MON_DATA_HELD_ITEM, NULL) != ITEM_MACHO_BRACE)) {
                ready = 0;
                return buttons;
            }
        }
        fd = planner_connect(path);
        if (fd < 0) goto stop;
        if (getenv("HEARTGOLD_EV_FAST")) HG_RuntimeSetFastForward(1);
    }
    if (buttons || touch || !fs) goto stop;
    char frame[1024];
    Pokemon *recipient = NULL;
    int length, slot = -1;
    u32 fly = 0;
    if (fs->processManager->child)
        length = battle_frame(fs->processManager->child, frame, sizeof(frame));
    else if (!FieldSystem_IsPlayerMovementAllowed(fs))
        length = snprintf(frame, sizeof(frame), "{\"stage\":\"busy\"}\n");
    else
        length = field_frame(fs, frame, sizeof(frame), &fly, &slot, &recipient);
    if (length < 0 || length >= (int)sizeof(frame)) {
        fprintf(stderr, "[EV] Unsupported party, movement, application or battle prompt\n");
        goto stop;
    }
    unsigned char key;
    if (send(fd, frame, length, 0) != length || recv(fd, &key, 1, 0) != 1) goto stop;
    switch (key) {
    case 0: case 1: case 2: case 16: case 32: case 64: case 128: return key;
    case 3: {
        // The party menu uses these same operations for an empty held-item slot.
        u32 item = ITEM_EXP__SHARE;
        if (!recipient || GetMonData(recipient, MON_DATA_HELD_ITEM, NULL) != ITEM_NONE ||
            !Bag_TakeItem(Save_Bag_Get(fs->saveData), item, 1, HEAP_ID_FIELD2)) {
            fprintf(stderr, "[EV] Cannot give Exp. Share. Check the Bag and held item.\n");
            goto stop;
        }
        SetMonData(recipient, MON_DATA_HELD_ITEM, &item);
        return 0;
    }
    }
    int id = key - 128;
    if (id >= SPAWN_NEW_BARK && id <= SPAWN_SAFARI && (fly & (1u << id)) &&
        PlayerAvatar_IsBetweenSteps(fs->playerAvatar)) {
        // Same field task, party member and cut-in as confirming in Pokégear.
        Location dest;
        GetFlyWarpData(id, &dest);
        Pokemon *mon = Party_GetMonByIndex(SaveArray_Party_Get(fs->saveData), slot);
        struct FlyTaskEnv *env = FlyTaskEnv_New(HEAP_ID_FIELD2, fs, mon, slot,
                                               dest.mapId, dest.x, dest.y);
        MapObjectManager_PauseAllMovement(fs->mapObjectManager);
        FieldSystem_CreateTask(fs, FieldTask_Fly, env);
        return 0;
    }
stop:
    HG_RuntimeSetFastForward(0);
    if (fd >= 0) close(fd);
    disabled = 1;
    fprintf(stderr, "[EV] Manual control restored\n");
    return buttons;
}
