"""Compile selected HeartGold routines against isolated fixtures for regression tests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
from run import CommandLog

ROOT = TESTS.parents[1] / 'heartgold'
BUILD = ORACLE = None
GAME = ROOT.parents[1] / "upstream/pokeheartgold"
DIST = Path(os.environ.get('HG_TEST_DISTRIBUTIONS', ROOT.parents[1] / 'profile/test-fixtures/heartgold/distributions'))
sys.path[:0] = [str(ROOT / folder) for folder in ('compiler', 'assets', 'wireless/radio')]
sys.path[:0] = [str(ROOT.parent / folder) for folder in ('common/compiler', 'common/overlays')]
from source_cartridge import inventory, pack
import native_overlay_link as binding
from native_sources import MAIN_NATIVE_SOURCES, OVERLAY_NATIVE_SOURCES, adapt
from asset_manifest import unicode_tables, RESERVED
import encode_distribution as radio

EVENTS = (
    ('raikou-shinsegae', 9180, 28, '337f35083bbc089019c7b3b6b2dbc69d0954566d39c7bf828ac4a66106380486'),
    ('raikou-cgv', 12160, 30, 'ec35c46d91b05828b87e5540a46795f94b65cd34ed18c51bb527a658422820f6'),
)


def original(member):
    return (GAME / 'src' / member).read_text()


def native(member):
    return adapt('src/' + member, original(member), GAME)


def function(source, name):
    signature = r'(?m)^[A-Za-z_][^\n;{}()]*\b' + re.escape(name) + r'\([^;{}]*\)\s*\{'
    matches = list(re.finditer(signature, source))
    if len(matches) != 1:
        raise AssertionError(f'Expected one definition of {name}, found {len(matches)}')
    match, = matches
    end, depth = match.end(), 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[match.start():end]


class BuildTest(unittest.TestCase):
    def workspace(self, prefix='asset-'):
        return Path(self.enterContext(tempfile.TemporaryDirectory(dir=BUILD, prefix=prefix)))

    @classmethod
    def setUpClass(cls):
        cls.command = CommandLog()
        cls.addClassCleanup(cls.command.save, BUILD / "test-state" / (cls.__name__ + ".commands.json"))

    @classmethod
    def compile_probe(cls, directory, code, *compiler):
        binary = directory / 'test'
        source = binary.with_suffix('.c')
        source.write_text(code)
        cls.command([*compiler, '-std=c11', '-O2', '-fsanitize=address,undefined',
                     '-fno-sanitize-recover=all', source, '-o', binary])
        return binary

    def configure(self, source, output, generator, *options):
        self.command(['cmake', '-S', source, '-B', output, '-G', generator, *options])
        return ['cmake', '--build', output]


class TransitionTiming(BuildTest):
    def test_credits_release_upload_buffers_before_loading_banks(self):
        # The fourth cutscene loads six sprites. Keeping the upload buffers
        # through bank decompression leaves no contiguous space for sprite 5.
        member = 'credits/credits.c'
        self.assertIn('src/' + member, OVERLAY_NATIVE_SOURCES)
        load = function(native(member), 'LoadCutsceneSpriteGfx')
        first_bank = min(load.index('GfGfxLoader_GetCellBankFromOpenNarc('),
                         load.index('GfGfxLoader_GetAnimBankFromOpenNarc('))
        for upload, buffer in (('GX_LoadOBJ(', 'charData'), ('GX_LoadOBJPltt(', 'plttData')):
            with self.subTest(buffer=buffer):
                release = f'Heap_Free({buffer});'
                self.assertEqual(load.count(release), 1)
                self.assertLess(load.index(upload), load.index(release))
                self.assertLess(load.index(release), first_bank)

    def test_move_relearner_list_icons(self):
        # The DS routine advances the whole struct by four bytes per row.
        # On 64-bit hosts the second row then reads halves of two sprite pointers.
        member = 'application/move_relearner/move_relearner_app.c'
        self.assertIn('src/' + member, OVERLAY_NATIVE_SOURCES)
        update = function(native(member), 'MoveRelearner_UpdateListTypeIcons')
        code = r'''
#include <assert.h>
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned u32;
typedef int s32, BOOL;
enum { FALSE, TRUE, MOVE_RELEARNER_VISIBLE_ROWS = 4, MOVE_RELEARNER_SPRITE_LIST_TYPE_ICONS = 4 };
typedef struct { int x, y, visible; u16 move; } ManagedSprite;
typedef struct { u16 *eligibleMoves; u16 scrollOffset; } MoveRelearnerArgs;
typedef struct { MoveRelearnerArgs *args; ManagedSprite *sprites[12]; u8 numMoves; } MoveRelearner;
static void ManagedSprite_SetPositionXY(ManagedSprite *icon, int x, int y) {
    icon->x = x;
    icon->y = y;
}
static void ManagedSprite_SetDrawFlag(ManagedSprite *icon, int flag) { icon->visible = flag; }
static void MoveRelearner_SetTypeIcon(MoveRelearner *menu, u16 move, u16 row) {
    assert(row < MOVE_RELEARNER_VISIBLE_ROWS);
    menu->sprites[MOVE_RELEARNER_SPRITE_LIST_TYPE_ICONS + row]->move = move;
}
''' + update + r'''
int main(void) {
    u16 moves[] = { 11, 22, 33, 44, 55 };
    MoveRelearnerArgs args = { moves, 0 };
    MoveRelearner menu = { .args = &args, .numMoves = 5 };
    ManagedSprite icons[4] = {0};
    for (int i = 0; i < 4; i++)
        menu.sprites[MOVE_RELEARNER_SPRITE_LIST_TYPE_ICONS + i] = &icons[i];

    MoveRelearner_UpdateListTypeIcons(&menu);
    for (int i = 0; i < 4; i++) {
        assert(icons[i].x == 22 && icons[i].y == 40 + 32 * i);
        assert(icons[i].visible && icons[i].move == moves[i]);
    }
    args.scrollOffset = 1;
    MoveRelearner_UpdateListTypeIcons(&menu);
    for (int i = 0; i < 4; i++)
        assert(icons[i].visible && icons[i].move == moves[i + 1]);

    args.scrollOffset = 0;
    menu.numMoves = 1;
    MoveRelearner_UpdateListTypeIcons(&menu);
    assert(icons[0].visible && icons[0].move == moves[0]);
    for (int i = 1; i < 4; i++)
        assert(!icons[i].visible && icons[i].move == moves[i + 1]);
}
'''
        self.command([self.compile_probe(self.workspace('hg-relearner-'), code, 'xcrun', 'clang')])

    def test_dialogue_arrow_uses_shared_blit_signature(self):
        # The Win64 caller used to write byte arguments into stack slots
        # that the blitter reads as halfwords, corrupting the next allocation.
        header = 'include/render_window_internal.h'
        internal = adapt(header, (GAME / header).read_text(), GAME)
        signature = function(original('render_window.c'), 'BlitPixelRect4Bit').split(' {', 1)[0]
        self.assertIn(signature + ';', internal)
        for member in ('render_window_frame_icon.c', 'render_window_icons.c'):
            with self.subTest(member=member):
                self.assertIn('src/' + member, MAIN_NATIVE_SOURCES + OVERLAY_NATIVE_SOURCES)
                source = native(member)
                self.assertIn('#include "render_window_internal.h"', source)
                self.assertNotRegex(source, r'\bvoid\s+BlitPixelRect4Bit\s*\(')
                self.assertIn('BlitPixelRect4Bit(', source)

    def test_save_waiting_icon_tile_width(self):
        # Win64 callers may set only DX for a u16. Reading all of EDX made
        # the saving indicator copy tiles from outside background memory.
        public = (GAME / 'include/render_window.h').read_text()
        header = 'include/render_window_internal.h'
        internal = adapt(header, (GAME / header).read_text(), GAME)
        implementation = function(native('render_window_icons.c'), 'WaitingIcon_New')
        for source in (public, internal, implementation):
            self.assertRegex(source, r'WaitingIcon_New\(Window \*\w+, u16 \w+\)')

    def test_elite_four_particle_storage(self):
        member = 'field/encounter_effect_particles.c'
        self.assertIn('src/' + member, OVERLAY_NATIVE_SOURCES)
        source = native(member)
        start = function(source, 'EncounterEffect_StartParticleMode')
        # DISPCAPCNT bits 16-17 select the LCDC bank. The original comment
        # names D, but the capture and the DS address 0x06840000 both use C.
        capture = int(re.search(r'reg_GX_DISPCAPCNT = (0x[0-9a-fA-F]+);', start)[1], 16)
        self.assertEqual((capture >> 16) & 3, 2)
        self.assertIn('MI_CpuClearFast((void *)HW_LCDC_VRAM_C, HW_VRAM_C_SIZE);', start)

        # Allocation and SPL initialization must agree on the native pool size.
        load = function(source, 'EncounterEffect_LoadParticles')
        self.assertIn('#define PARTICLE_HEAP_SIZE HG_BATTLE_PARTICLE_WORK_BYTES', source)
        self.assertIn('Heap_Alloc(HEAP_ID_FIELD1, PARTICLE_HEAP_SIZE)', load)
        self.assertRegex(load, r'ParticleSystem_New\([^;]+->heap, PARTICLE_HEAP_SIZE,')

    def test_native_blend_registers_and_rocket_cleanup(self):
        for member in ('field/encounter_effect_rocket.c', 'field/encounter_effect_leaders.c',
                       'field/encounter_effect_trainer.c', 'field/encounter_effect_frontier_link.c',
                       'application/plaza_game_mime_jr_top.c', 'application/plaza_game_swalot_plop.c'):
            with self.subTest(member=member):
                source, adapted = original(member), native(member)
                for register, helper in (('G2', 'G2'), ('G2S_DB', 'G2S')):
                    calls = re.findall(r'G2x_SetBlendAlpha_\(\(u32\)&reg_' + register + r'_BLDCNT, (.*)\);', source)
                    for args in calls:
                        self.assertIn(f'{helper}_SetBlendAlpha({args});', adapted)

        rocket = native('field/encounter_effect_rocket.c')
        for name in ('RocketEffect_RunExecutiveIntro', 'EncounterEffect_TeamRocket'):
            # Both work and effect are freed before the per-frame drawing code.
            self.assertRegex(function(rocket, name), r'EncounterEffect_Finish\(effect, task\);\s+return;')

    def test_billboard_pose_is_ready_before_draw(self):
        source = native('texture_animation.c')
        funcs = '\n'.join(function(source, name) for name in (
            'TextureAnimation_LoadTexture', 'TextureAnimation_LoadPalette', 'TextureAnimation_SetFrameIndex'))
        code = r'''
#include <assert.h>
typedef unsigned short u16;
typedef unsigned NNSGfdTexKey, NNSGfdPlttKey, OSIntrMode;
typedef struct { int textureIdx, plttIdx; } BillboardTexPlttIndex;
typedef struct {
    BillboardTexPlttIndex *gfxSequence;
    unsigned textureKey, paletteKey;
    int textureIndex, paletteIndex;
} TextureAnimation;
#define BillboardGfxSequence_GetTexPlttIndex(seq, frame) ((seq)[frame])
#define NNS_GfdGetTexKeyAddr(key) (((key) & 0xffff) << 3)
#define NNS_GfdGetPlttKeyAddr(key) (((key) & 0xffff) << 3)
static unsigned char textures[5][512] = {[3] = {33}, [4] = {44}};
static unsigned char palettes[3][32] = {[1] = {11}, [2] = {22}};
#define TextureAnimation_GetTextureData(a, i) textures[(i)->textureIdx]
#define TextureAnimation_GetPaletteData(a, i) palettes[(i)->plttIdx]
static unsigned irq = 1, texWrites, palWrites;
static int texture = 99, palette = 98; // VRAM left by an unrelated sprite
static OSIntrMode OS_DisableInterrupts(void) { unsigned prev = irq; irq = 0; return prev; }
static void OS_RestoreInterrupts(OSIntrMode prev) { irq = prev; }
static void DoTransfer3dTex(const void *src, unsigned dst, unsigned size) {
    assert(!irq && dst == 40 && size == 512);
    texture = *(const unsigned char *)src;
    texWrites++;
}
static void DoTransfer3dTexPltt(const void *src, unsigned dst, unsigned size) {
    assert(!irq && dst == 56 && size == 32);
    palette = *(const unsigned char *)src;
    palWrites++;
}
''' + funcs + r'''
int main(void) {
    BillboardTexPlttIndex frames[] = {{3, 1}, {4, 1}, {4, 2}};
    TextureAnimation sprite = {frames, (32u << 16) | 5, (4u << 16) | 7, 255, 255};
    TextureAnimation_SetFrameIndex(&sprite, 0);
    assert(irq && texture == 33 && palette == 11);
    TextureAnimation_SetFrameIndex(&sprite, 0);
    TextureAnimation_SetFrameIndex(&sprite, 1);
    assert(irq && texture == 44 && palette == 11 && texWrites == 2 && palWrites == 1);
    irq = 0;
    TextureAnimation_SetFrameIndex(&sprite, 2);
    assert(!irq && texture == 44 && palette == 22 && texWrites == 2 && palWrites == 2);
}
'''
        self.command([self.compile_probe(self.workspace('hg-pose-'), code, 'xcrun', 'clang')])

    def test_cut_in_clips_banner_before_first_vblank(self):
        source = native('field/field_move_cut_in.c')
        code = r'''
#include <assert.h>
typedef unsigned char u8;
typedef int SysTask;
enum { FALSE, TRUE, FX32_ONE = 4096, GX_WND_PLANEMASK_BG0 = 1, GX_WND_PLANEMASK_BG1 = 2,
       GX_WND_PLANEMASK_BG2 = 4, GX_WND_PLANEMASK_BG3 = 8, GX_WND_PLANEMASK_OBJ = 16 };
typedef struct {
    SysTask *windowTask;
    int windowUpdate, windowEnabled, windowInsidePlanes, windowOutsidePlanes;
    int windowInsideEffects, windowOutsideEffects, windowLeft, windowTop, windowRight, windowBottom;
} FieldMoveCutIn;
static int visible, reg_G2_WININ, reg_G2_WINOUT, reg_G2_WIN0H, reg_G2_WIN0V;
static void GX_SetVisibleWnd(int mask) { visible = mask; }
static void FieldMoveCutIn_CreateWindowTask(FieldMoveCutIn *c) { c->windowTask = &visible; }
''' + function(original('field/field_move_cut_in_effects.c'), 'Task_FieldMoveCutIn_UpdateWindow') + '\n'
        code += '\n'.join(function(source, 'FieldMoveCutIn_' + name) for name in (
            'DisableWindow', 'SetWindowPlanes', 'EnableWindow', 'StartWindow'))
        code += r'''
int main(void) {
    FieldMoveCutIn c = {.windowRight = FX32_ONE, .windowTop = 192 * FX32_ONE, .windowBottom = 192 * FX32_ONE};
    FieldMoveCutIn_StartWindow(&c);
    assert(visible && reg_G2_WIN0V == 0xc0c0 && reg_G2_WIN0H == 1);
    assert((reg_G2_WININ & GX_WND_PLANEMASK_BG3) && !(reg_G2_WINOUT & GX_WND_PLANEMASK_BG3));
    c.windowTop = 95 * FX32_ONE;
    c.windowBottom = 97 * FX32_ONE;
    Task_FieldMoveCutIn_UpdateWindow(c.windowTask, &c);
    assert(reg_G2_WIN0V == 0x5f61);
}
'''
        self.command([self.compile_probe(self.workspace('hg-banner-'), code, 'xcrun', 'clang')])

    def test_fly_retires_portrait_before_freeing_graphics(self):
        step = function(native('field/field_move_cut_in.c'), 'FieldMoveCutIn_StepFreeMonGraphics')
        code = r'''
#include <assert.h>
#include <stddef.h>
typedef int BOOL;
enum { FALSE, TRUE };
typedef struct { int listed; } Sprite;
typedef struct { Sprite *monSprite; int state; } FieldMoveCutIn;
static Sprite portrait = { TRUE };
static int released;
static void Sprite_Delete(Sprite *sprite) {
    assert(sprite == &portrait && sprite->listed);
    sprite->listed = FALSE;
}
static void FieldMoveCutIn_FreeMonResources(FieldMoveCutIn *cutIn) {
    assert(!portrait.listed && !released);
    released = TRUE;
}
''' + step + r'''
int main(void) {
    FieldMoveCutIn fly = { &portrait, 10 };
    assert(FieldMoveCutIn_StepFreeMonGraphics(&fly) == FALSE);
    assert(released && !fly.monSprite && fly.state == 11);
}
'''
        self.command([self.compile_probe(self.workspace('hg-fly-'), code, 'xcrun', 'clang')])

    def test_original_brightness_lifecycle(self):
        source = original('screen_fade.c')
        adapted = adapt('src/screen_fade.c', source, GAME)
        self.assertEqual(adapted.count('HG_TransitionTiming(type, &steps, &framesPerStep);'), 1)
        with self.assertRaisesRegex(ValueError, 'source drift'):
            adapt('src/screen_fade.c', source + '\n', GAME)
        effects = original('screen_fade_effects.c')
        funcs = '\n'.join(function(effects, 'BrightnessTransition_' + name) for name in ('Step', 'Run'))
        declaration = re.search(r'typedef struct BrightnessTransition \{.*?\} BrightnessTransition;', effects, re.S).group(0)
        code = r'''
#include <assert.h>
#include <stdlib.h>
#include "POLICY"
typedef int BOOL;
enum { FALSE, TRUE };
enum { SCREEN_FADE_STATE_RUN=1, SCREEN_FADE_STATE_CLEANUP, SCREEN_FADE_STATE_DONE };
typedef struct { int state; void *effect; } ScreenFade;
static int lastBrightness, frees;
static void SetMasterBrightness(int screen, int value) { assert(screen==0); lastBrightness=value; }
static void Heap_Free(void *p) { ++frees; free(p); }
STRUCT
FUNCTIONS
int main(void) {
    const char *settings[]={NULL,"0","1","invalid","10"};
    for(unsigned s=0;s<5;++s) {
        if(settings[s]) setenv("HEARTGOLD_FAST_TRANSITIONS",settings[s],1); else unsetenv("HEARTGOLD_FAST_TRANSITIONS");
        int steps=6, period=2;
        HG_TransitionTiming(0,&steps,&period);
        assert(steps==(s==2?4:6)); assert(period==(s==2?1:2));
        for(int direction=0;direction<2;++direction) {
            int start=direction?16:0, end=direction?0:16;
            BrightnessTransition *t=calloc(1,sizeof(*t));
            *t=(BrightnessTransition){steps,period,0,start*128,end*128,((end-start)*128)/steps,0};
            ScreenFade fade={SCREEN_FADE_STATE_RUN,t};
            int calls=0, before=frees;
            while(!BrightnessTransition_Run(&fade)) { assert(++calls<100); }
            assert(calls==steps*period);
            assert(lastBrightness==end && frees==before+1 && !fade.effect);
            assert(fade.state==SCREEN_FADE_STATE_DONE);
            assert(BrightnessTransition_Run(&fade)); assert(frees==before+1);
        }
    }
    setenv("HEARTGOLD_FAST_TRANSITIONS","1",1);
    for(unsigned type=0;type<=43;++type) {
        int steps=6,period=3; HG_TransitionTiming(type,&steps,&period);
        if(type==43) { assert(steps==6 && period==3); }
        else if(type==40 || type==41) {
            assert(steps==4 && period==1);
            int rectangleSteps=(steps*0xB33)/4096;
            assert(rectangleSteps==2 && steps-rectangleSteps==2);
        } else { assert(steps==4 && period==1); }
    }
    for(int original=1;original<=4;++original) {
        int steps=original,period=1; HG_TransitionTiming(0,&steps,&period);
        assert(steps==original && period==1);
    }
    int bad=0,period=2; HG_TransitionTiming(0,&bad,&period); assert(bad==0 && period==2);
}
'''.replace('POLICY', str(ROOT / 'os/transition_policy.h')).replace('STRUCT', declaration).replace('FUNCTIONS', funcs)
        directory = self.workspace('hg-transition-')
        self.command([self.compile_probe(directory, code, 'xcrun', 'clang')])


class Distributions(BuildTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.work = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=BUILD, prefix='radio-card-tests-')))
        code = '''#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef union { u8 raw[32]; } PokemonDataBlock;
typedef struct { u32 personality; u16 sanity, checksum; PokemonDataBlock dataBlocks[4]; } BoxPokemon;
#define GF_ASSERT assert
static u16 MonEncryptionLCRNG(u32 *seed);
'''
        math = original('math_util.c')
        for name in ('_MonEncryptSegment', '_MonDecryptSegment', 'MonEncryptionLCRNG'):
            code += function(math, name) + '\n'
        code += function(original('pokemon.c'), 'GetSubstruct') + '\n'
        code += '''int main(int argc, char **argv) {
    assert(argc == 3);
    _Static_assert(sizeof(BoxPokemon) == 136, "Original box layout");
    unsigned char card[856], plain[128];
    FILE *in = fopen(argv[1], "rb"); assert(in);
    assert(fread(card, 1, sizeof(card), in) == sizeof(card)); fclose(in);
    BoxPokemon mon; memcpy(&mon, card + 8, sizeof(mon));
    _MonDecryptSegment((u16 *)mon.dataBlocks, 128, mon.checksum);
    _MonDecryptSegment((u16 *)(card + 8 + 136), 100, mon.personality);
    for (unsigned i = 0; i < 4; ++i)
        memcpy(plain + i * 32, GetSubstruct(&mon, mon.personality, i), 32);
    unsigned check = 0;
    for (unsigned i = 0; i < 128; i += 2) check += plain[i] | (plain[i+1] << 8);
    assert((check & 65535) == mon.checksum);
    memcpy(card + 16, plain, 128);
    FILE *out = fopen(argv[2], "wb"); assert(out);
    assert(fwrite(card, 1, sizeof(card), out) == sizeof(card)); fclose(out);
    return 0;
}'''
        cls.decoder = cls.compile_probe(cls.work, code, 'clang')

    def decode(self, card):
        source, output = self.work / 'card.pcd', self.work / 'decoded.wc4'
        source.write_bytes(card)
        self.command([self.decoder, source, output])
        return output.read_bytes()

    def test_archived_raikou_identities_and_all_payload_bytes(self):
        for name, tid, card_id, digest in EVENTS:
            with self.subTest(event=name):
                card = (DIST / (name + '-2010.pcd')).read_bytes()
                decoded = self.decode(card)
                self.assertEqual(hashlib.sha256(decoded).hexdigest(), digest)
                self.assertEqual(radio.wc4_to_pcd(decoded), card)
                mon = decoded[8:244]
                pid, ot = struct.unpack_from('<I', mon)[0], struct.unpack_from('<I', mon, 12)[0]
                self.assertEqual(struct.unpack_from('<H', mon, 8)[0], 243)
                self.assertEqual(ot & 65535, tid)
                self.assertLess((ot >> 16) ^ (ot & 65535) ^ (pid >> 16) ^ (pid & 65535), 8)
                self.assertEqual(pid % 25, 19)  # Rash
                self.assertEqual(mon[0x17], 8)  # Korean
                self.assertEqual(mon[0x84] & 127, 30)
                self.assertEqual(struct.unpack_from('<H', mon, 10)[0], 209)  # Micle Berry
                self.assertEqual(struct.unpack_from('<4H', mon, 40), (192, 396, 245, 311))
                self.assertTrue(mon[0x40] & 1)  # Fateful encounter
                self.assertTrue(struct.unpack_from('<I', card, 0x14c)[0] & (1 << 7))
                self.assertEqual(struct.unpack_from('<H', card, 0x150)[0], card_id)

    def test_all_32_personality_block_selectors_and_corrupt_input(self):
        original = bytearray(self.decode((DIST / 'raikou-shinsegae-2010.pcd').read_bytes()))
        pid = struct.unpack_from('<I', original, 8)[0]
        for selector in range(32):
            struct.pack_into('<I', original, 8, (pid & ~0x3e000) | (selector << 13))
            with self.subTest(selector=selector):
                self.assertEqual(self.decode(radio.wc4_to_pcd(original)), original)
        original[16] ^= 1
        with self.assertRaises(ValueError): radio.wc4_to_pcd(original)
        with self.assertRaises(ValueError): radio.wc4_to_pcd(bytes(100))

    def test_beacons_reassemble_into_the_exact_cards(self):
        for name, _, _, _ in EVENTS:
            card = (DIST / (name + '-2010.pcd')).read_bytes()
            station = DIST / ('beacons-' + name)
            frames = [(station / f'{i:02}.bin').read_bytes() for i in range(9)]
            data_id = struct.unpack_from('<H', frames[0], 71)[0]
            for i, frame in enumerate(frames):
                self.assertEqual(struct.unpack_from('<HHI', frame, 71), (data_id, i, 936))
                self.assertEqual(frame[10:16], radio.MAC)
            payload = radio.rc4(b''.join(frame[79:] for frame in frames), radio.make_key(radio.MAC, data_id))
            self.assertEqual(payload, card[0x104:0x154] + card)
            self.assertEqual(radio.checksum(payload), data_id)
            title = (station / '09-title.bin').read_bytes()
            self.assertEqual(struct.unpack_from('<H', title, 73)[0], 0xffff)
            self.assertEqual(title[79:159], card[0x104:0x154])

    def test_arceus_encoding_is_unchanged(self):
        output = self.work / 'arceus'
        self.command([sys.executable, '-B', ROOT / 'wireless/radio/encode_distribution.py',
                      DIST / 'arceus-tru-2009-hgss.pcd', output])
        for frame in (DIST / 'beacons').glob('*.bin'):
            self.assertEqual((output / frame.name).read_bytes(), frame.read_bytes())


class Scheduling(BuildTest):
    def test_cmake_paths_from_windows_source_records(self):
        from pathlib import PureWindowsPath
        from unittest.mock import patch
        import native_image_graph

        with patch.object(native_image_graph, 'Path', PureWindowsPath):
            source = r'C:\Game Files\native\src\wifi_connection.c'
            for value in (source, PureWindowsPath(source)):
                self.assertEqual(native_image_graph.cmake_path(value), 'C:/Game Files/native/src/wifi_connection.c')
            with self.assertRaisesRegex(ValueError, 'delimiter'):
                native_image_graph.cmake_path(source + ';extra')

    def test_graphics_cache_tracks_outputs_across_plan_changes(self):
        root = self.workspace()
        plan, report = root / 'plan.json', root / 'report.json'
        receipt = root / 'receipt.json'

        def copy(source, target):
            return dict(kind='copy', inputs=[str(root / source)], outputs=[str(root / target)])

        def execute(expected, *jobs):
            plan.write_text(json.dumps(dict(mode='host', binary=str(root), receipt=str(receipt), jobs=jobs)))
            self.command([BUILD / 'hg_asset_compiler', plan, report])
            self.assertEqual(json.loads(report.read_text())['executed'], expected)

        (root / 'a').write_bytes(b'one')
        (root / 'b').write_bytes(b'two')
        a, b, child = copy('a', 'x'), copy('b', 'y'), copy('x', 'z')
        execute(2, a, b)
        execute(1, b, a, child)
        execute(0, a, child, b)
        (root / 'x').write_bytes(b'corrupt')
        execute(1, a, child)
        self.assertEqual((root / 'x').read_bytes(), b'one')
        (root / 'a').write_bytes(b'updated')
        execute(2, a, child)
        self.assertEqual((root / 'z').read_bytes(), b'updated')

    def test_generated_input_publication(self):
        from source_rules import write_if_changed
        file = self.workspace() / 'inputs' / 'image.s'
        write_if_changed(file, 'original')
        before = file.stat()
        write_if_changed(file, 'original')
        self.assertEqual(file.stat().st_mtime_ns, before.st_mtime_ns)
        with self.assertRaises(UnicodeEncodeError):
            write_if_changed(file, 'incomplete\ud800')
        self.assertEqual(file.read_text(), 'original')
        self.assertEqual(list(file.parent.iterdir()), [file])
        write_if_changed(file, 'updated')
        self.assertEqual(file.read_text(), 'updated')
        file.chmod(0o640)
        binary = b'\x00\xff\r\n'
        write_if_changed(file, binary)
        before = file.stat()
        write_if_changed(file, binary)
        self.assertEqual(file.read_bytes(), binary)
        self.assertEqual(file.stat().st_ino, before.st_ino)
        self.assertEqual(file.stat().st_mode & 0o777, 0o640)

    def test_source_plan_rollback(self):
        from compilation import publish_sources
        root = self.workspace() / 'plan'
        files = {'src/one.c': 'one', 'two.h': 'two', 'old.h': ''}
        publish_sources(root, files)
        before = (root / 'two.h').stat()
        publish_sources(root, files)
        self.assertEqual((root / 'two.h').stat().st_ino, before.st_ino)
        with self.assertRaises(UnicodeEncodeError):
            publish_sources(root, {'src/one.c': 'changed', 'two.h': '\ud800'})
        self.assertEqual({name: (root / name).read_text() for name in files}, files)
        with self.assertRaises(ValueError):
            publish_sources(root, {'../escape.h': ''})
        publish_sources(root, {'src/one.c': 'changed', 'two.h': 'two'})
        self.assertFalse((root / 'old.h').exists())
        self.assertEqual((root / 'src/one.c').read_text(), 'changed')
        self.assertEqual((root / 'two.h').stat().st_mtime_ns, before.st_mtime_ns)

    def test_source_batch_rejects_mid_render_edits(self):
        from compilation import source_batch
        from unittest.mock import patch
        root, out = self.workspace(), self.workspace()
        source, header, target = root / 'test.c', root / 'value.h', out / 'test.c'
        source.write_text('#include "value.h"')
        header.write_text('before')
        manifest = out / 'jobs.json'
        manifest.write_text(json.dumps(dict(root=str(root), binary=str(out), recipes=[],
            jobs=[dict(input=str(source), output=str(target), kind='probe')])))

        def render(root, source, job):
            value = header.read_text()
            header.write_text('after')
            return value

        with patch.object(sys, 'argv', ['batch', '--manifest', str(manifest)]):
            with self.assertRaisesRegex(ValueError, 'input path changed'):
                source_batch(render)
        self.assertFalse(target.exists())
        self.assertFalse((out / 'receipt.json').exists())

    def test_sdk_source_batch_recovery(self):
        work = self.workspace('sdk batch ')
        spec = json.loads((BUILD / 'sdk-source-batch/jobs.json').read_text())
        spec.update(binary=str(work), output_roots=[])
        outputs = []
        for i, job in enumerate(spec['jobs']):
            path = work / str(i) / Path(job['output']).name
            outputs.append(path)
            job['output'] = str(path)
        manifest = work / 'jobs.json'
        command = [sys.executable, '-B', ROOT.parent / 'common/compiler/source_rules.py',
                   '--batch', '--manifest', manifest, '--depfile', work / 'inputs.d', '--stamp', work / 'done']
        manifest.write_text(json.dumps(spec))
        self.command(command)
        expected = [p.read_bytes() for p in outputs]
        times = [p.stat().st_mtime_ns for p in outputs]
        self.assertIn('0 transformations', self.command(command))
        self.assertIn('nitro_sdk_data.s', (work / 'inputs.d').read_text())
        (work / 'receipt.json').write_bytes(b'{"inputs":')
        self.command(command)
        self.assertEqual(expected, [p.read_bytes() for p in outputs])
        self.assertIn('0 transformations', self.command(command))
        outputs[0].unlink()
        outputs[1].write_bytes(b'damaged')
        self.command(command)
        self.assertEqual(expected, [p.read_bytes() for p in outputs])
        self.assertEqual(times[2:], [p.stat().st_mtime_ns for p in outputs[2:]])
        outputs[0].write_bytes(b'pending')
        last = next(j for j in reversed(spec['jobs']) if 'catalogue' in j)
        last['kind'] = 'unknown-rule'
        manifest.write_text(json.dumps(spec))
        self.assertIn('unknown-rule', self.command(command, expected=1))
        self.assertEqual(outputs[0].read_bytes(), b'pending')
        last['output'] = str(outputs[0])
        manifest.write_text(json.dumps(spec))
        self.assertIn('exactly one owner', self.command(command, expected=1))

    def test_native_pointer_stride(self):
        from assembly import SourceLayout, compile_region, emit_data, pointer_record
        path = self.workspace() / 'fields.s'
        path.write_text('.data\n.global table\ntable:\n.word callback, 0, 0\ntail:\n.word 345\n')
        layout = SourceLayout.read(path)
        record = pointer_record('table', 0, 16, {0: 'callback', 4: None, 8: None})
        def compile_table():
            return compile_region(layout, '.data', 0, 16, [record], owner='main', requested_owner='main')
        blocks, info = compile_table()
        self.assertEqual(info['native_size'], 32)
        self.assertEqual(info['labels'], {'table': 0, 'tail': 24})
        self.assertEqual(blocks[0]['pointers'], ['callback'])
        self.assertEqual(blocks[0]['bytes'], bytes(16))
        self.assertEqual(blocks[1]['bytes'], (345).to_bytes(8, 'little'))
        layout.raw['.data'][4] = 1
        with self.assertRaisesRegex(ValueError, 'Nonzero original pointer'):
            compile_table()
        layout.raw['.data'][4] = 0
        layout.labels['tail'] = ('.data', 5)
        with self.assertRaisesRegex(ValueError, 'Alias points inside'):
            compile_table()

        # A smaller link group can drop the first four bytes. The original
        # record begins at byte eight and must still be aligned on its own.
        path.write_text('.data\ngap:\n.word 1\nprefix:\n.word 2\ntable:\n.word callback\n')
        blocks, info = compile_region(SourceLayout.read(path), '.data', 0, 12,
            [pointer_record('table', 8, 4, {0: 'callback'})], owner='main', requested_owner='main')
        self.assertEqual(info['labels']['table'], 8)
        for fmt in ('coff', 'macho'):
            subset = emit_data(blocks[1:], fmt)
            self.assertRegex(subset, r'(?s)_?prefix:.*\.p2align 3\s+_?table:\s+\.quad _?callback')

    def test_record_boundaries(self):
        from assembly import Field, Record, SourceLayout, compile_region
        path = self.workspace() / 'boundaries.s'
        path.write_text('.data\nhead:\n.word ptr\nfirst:\nalias:\n.word 42\n')
        layout = SourceLayout.read(path)

        def region(*fields, start=0):
            records = [Record(0, 8, 16, 8, fields, 'item')] if fields else []
            return compile_region(layout, '.data', start, 8, records, owner='main', requested_owner='main')

        # Dropping the first two bytes cannot turn the second half of a pointer into scalar data.
        with self.assertRaisesRegex(ValueError, 'Partial relocation'):
            region(start=2)
        pointer = Field(0, 8, 4, 'data', 'ptr')
        scalar = Field(4, 0, 4)
        for fields in [(pointer,), (pointer, scalar, scalar), (Field(0, 8, 4, 'data', 'other'), scalar)]:
            with self.assertRaises(ValueError):
                region(*fields)
        blocks, info = region(pointer, scalar)
        self.assertEqual(info['labels'], {'first': 0, 'alias': 0, 'head': 8})
        self.assertEqual([b['bytes'] for b in blocks], [b'', (42).to_bytes(8, 'little'), b''])
        self.assertEqual(blocks[-1]['pointers'], ['ptr'])

    def test_guest_table_offsets(self):
        from native_data_ir import geometry
        plan = geometry('actions', dict(kind='native_struct', type='BallCapsuleEditorMenuItem', expected_entries=2))
        self.assertEqual(plan['source_pointers'], [4, 12])
        self.assertEqual(plan['native_pointers'], [8, 24])
        self.assertEqual(plan['native_size'], 32)
        for fields in (dict(pointers=[0, 2]), dict(pointers=[0, 0]), dict(pointers=[6]),
                       dict(pointers=[0], padding={2: 8}), dict(padding={1: -2})):
            with self.assertRaises(ValueError):
                geometry('invalid', dict(source_size=8, **fields))

    def test_wifi_storage_aliases(self):
        from assembly import emit_data, storage_blocks
        blocks = storage_blocks({'tail': 19, 'state': 0}, 20, alternate_entries=True)
        self.assertEqual([len(block['bytes']) for block in blocks], [19, 1])
        self.assertIn('.alt_entry _tail\n_tail:\n.space 1', emit_data(blocks))
        self.assertNotIn('.alt_entry', emit_data(blocks, 'coff'))
        for layout in ({}, {'start': 1}, {'start': 0, 'past': 20}):
            with self.assertRaises(ValueError):
                storage_blocks(layout, 20)

    def test_linker_membership_matches_the_audit(self):
        from source_rules import image_manifest, read_images
        path = self.workspace() / 'main.lsf'
        spec = 'Static main\n{\nObject a.o\n}\nOverlay OVY_0\n{\n  After main\nObject b.o\n}\n'
        path.write_text(spec)
        audit = read_images(path, set())
        self.assertEqual([i['objects'] for i in audit], [['a.o'], ['b.o']])
        original = image_manifest(path)
        self.assertEqual(original['OVY_0']['objects'], ['b.o'])
        original['OVY_0']['objects'].clear()
        self.assertEqual(image_manifest(path)['OVY_0']['objects'], ['b.o'])
        for invalid in ['Object b.o\nObject b.o', 'Object b.o (.text)', 'Object ../b.o', 'After missing']:
            path.write_text(spec.replace('Object b.o', invalid))
            with self.assertRaises(ValueError):
                image_manifest(path)
        path.write_text(spec.replace('Object b.o', 'Library sdk.a\nObject b.c'))
        self.assertEqual(read_images(path, {'b.c'})[1]['libraries'], ['sdk.a'])
        with self.assertRaises(ValueError):
            read_images(path, set())

    def test_compilation_requires_indices_and_final_build_requires_payloads(self):
        self.assertTrue((BUILD / 'build.ninja').is_file())
        def query(target):
            return self.command(['ninja', '-C', BUILD, '-t', 'query', target])
        for target in ('cmake_object_order_depends_target_heartgold_main', 'semantic-slots/complete.stamp'):
            graph = query(target)
            for index in ('heartgold_scr_seq_assets_index','heartgold_zone_event_assets_index'):
                self.assertIn(index,graph,(target,graph))
            for payload in ('heartgold_script_assets','heartgold_zone_event_assets','heartgold_sound_archive_assets'):
                self.assertNotIn('|| '+payload+'\n',graph,(target,graph))
        binary = BUILD / 'heartgold'
        game = query(str(binary.resolve()) if binary.is_symlink() else binary.name)
        self.assertIn('EXECUTABLE_LINKER', game)
        self.assertIn('|| assets', game)
        for payload in ('heartgold_script_assets','heartgold_zone_event_assets'):
            query(payload)

    def test_original_index_writer_matches_original_full_packer(self):
        recipes=(('scr_seq','fielddata/script/scr_seq','scr_seq_archive'),
                 ('move_script','battledata/script/move_script','move_script_archive'),
                 ('subscript','battledata/script/subscript','subscript_archive'),
                 ('zone_event','fielddata/eventdata/zone_event','zone_event'))

        work=self.workspace('original-index-')
        for name,relative,directory in recipes:
            with self.subTest(archive=name):
                order=BUILD/'generated'/f'heartgold_{name}_assets-order.txt'
                self.assertNotIn(b'\r', order.read_bytes())
                archive=work/(name+'.narc')
                self.command([BUILD/'nitroarc-index',archive,order])
                early=archive.with_suffix('.naix').read_bytes()
                self.assertFalse(archive.exists())
                # Compare independent directory traversal and explicit ordering with the same fixture.
                metadata=[]
                original=ROOT.parents[1]/'upstream/pokeheartgold/files'/relative
                for metadata_file, flag in (('.narcignore','-X'),('.narcorder','-T')):
                    if (original / metadata_file).is_file():
                        metadata += [flag, original / metadata_file]
                expected = (ORACLE / 'generated/files' / (relative + '.narc')).read_bytes()
                for options in (['--index-namespace', *metadata], ['-T', order, '-E', '*']):
                    self.command([BUILD / 'nitroarc', '-cf', archive, *options, ORACLE / 'generated' / directory])
                    self.assertEqual(archive.read_bytes(), expected)
                    self.assertEqual(archive.with_suffix('.naix').read_bytes(), early)
        bad=work/'bad.txt'
        for content in ('','same.bin\nsame.bin\n','../escape.bin\n','one.bin\x00two.bin\n'):
            bad.write_text(content)
            with self.subTest(content=content):
                error = self.command([BUILD / 'nitroarc-index', work / 'bad.narc', bad], expected=1)
                self.assertIn('Invalid ordered member list', error)
                self.assertFalse((work / 'bad.naix').exists())

    def test_object_approval(self):
        from compilation import approved_command, approval_text, member_directory, source_key
        root = self.workspace()
        proof = member_directory(root, "overlay", "menu.c") / "codegen.json"
        proof.parent.mkdir(parents=True)
        ir = proof.with_name("original.bc")
        ir.write_bytes(b"approved input")
        registry = root / "registry.json"
        flags = ["clang", "-DLOCAL", "-O2", "-arch", "arm64", "-fPIC"]
        output = "CMakeFiles/overlay.dir/menu.c.o"
        command = [*flags, "-c", "menu.c", "-o", output]
        with self.assertRaisesRegex(RuntimeError, "approval missing"):
            approved_command(registry, command)
        proof.write_text(approval_text(dict(
            command=command, key=source_key(flags, "menu.c"), source="menu.c", ir=str(ir),
            ir_sha256=hashlib.sha256(ir.read_bytes()).hexdigest(), transformed=False)))
        self.assertEqual(approved_command(registry, command)[0],
                         ["clang", "-O2", "-arch", "arm64", "-fPIC", "-c", str(ir), "-o", output])
        with self.assertRaisesRegex(RuntimeError, "changed production command"):
            approved_command(registry, command + ["-DOTHER"])
        ir.write_bytes(b"changed input")
        with self.assertRaisesRegex(RuntimeError, "IR receipt changed"):
            approved_command(registry, command)

    def test_arm7_precompiled_header(self):
        from compilation import compile_arm7
        root = self.workspace()
        out = root / "out"
        out.mkdir()
        header = root / "shared.h"
        sources = [root / f"module{i}.c" for i in range(4)]
        for source in sources:
            source.write_text('#include "shared.h"\nint value(void) { return VALUE; }\n')
        tools = BUILD / "guest32-compiler"
        compiler = json.loads((tools / "codegen-inputs.json").read_text())["compiler"]
        for value in (42, 73):
            header.write_text(f"#pragma once\n#define VALUE {value}\n")
            results, deps = compile_arm7(compiler, sources, out,
                lambda path: (path, ["-target", "armv5te-none-eabi"], []),
                directory=root, codegen=tools / "guest32-codegen")
            self.assertIn(header, deps)
            self.assertTrue(any((out / "prefixes").rglob("*.pch")))
            for result in results:
                self.assertTrue(result["success"], result)
                ir = out / Path(result["member"]).with_suffix(".ll")
                self.assertIn(f"ret i32 {value}", ir.read_text())

    def test_shared_arm7_cache(self):
        from compilation import compile_arm7, dependency_paths, dependency_rule
        paths = ["sprite's $5 #1.h", "dir:part/tab\tname", r"C:\game files\font.h", "日本語.h"]
        self.assertEqual(dependency_paths(dependency_rule("build:arm7.o", paths)), paths)
        import shutil
        tools = BUILD / "guest32-compiler"
        compiler = json.loads((tools / "codegen-inputs.json").read_text())["compiler"]
        for clang, driver in [(shutil.which("clang"), None), (compiler, tools / "guest32-codegen")]:
            with self.subTest(driver=driver):
                self.check_arm7_cache(compile_arm7, clang, driver)

    def check_arm7_cache(self, compile_arm7, clang, driver):

        root = self.workspace("ARM7 inputs $5 #1's ")
        header, first, other = (root / name for name in ("value one.h", "a.c", "b.c"))
        header.write_text("#define VALUE 42\n")
        first.write_text('#include "value one.h"\nint first(void) { return VALUE; }\n')
        other.write_text("int other(void) { return 2; }\n")
        out = root / "out"
        out.mkdir()
        def build(ok=True):
            rows, inputs = compile_arm7(clang, [first, other], out,
                lambda path: (path, ["-target", "armv5te-none-eabi"], []), directory=root, codegen=driver)
            self.assertEqual([row["success"] for row in rows], [ok, True], rows)
            if ok:
                self.assertTrue({first, other, header} <= inputs)
                if driver:
                    self.assertIn(driver.resolve(), inputs)
            else:
                self.assertIn("rejected", str(rows[0]["diagnostics"]))
            return (out / "b.ll").stat().st_mtime_ns

        header.write_text("#error rejected\n")
        unchanged = build(False)
        self.assertFalse((out / "a.ll.receipt.json").exists())
        header.write_text("#define VALUE 42\n")
        self.assertEqual(build(), unchanged)
        ir = out / "a.ll"
        before = ir.stat().st_mtime_ns
        self.assertEqual(build(), unchanged)
        self.assertEqual(ir.stat().st_mtime_ns, before)
        header.write_text("#define VALUE 73\n")
        self.assertEqual(build(), unchanged)
        updated = ir.read_bytes()
        self.assertIn(b"ret i32 73", updated)
        ir.write_text("corrupt")
        self.assertEqual(build(), unchanged)
        self.assertEqual(ir.read_bytes(), updated)
        dep = ir.with_suffix('.d')
        dependencies = dep.read_bytes()
        dep.write_text('corrupt')
        self.assertEqual(build(), unchanged)
        self.assertEqual(dep.read_bytes(), dependencies)
        header.write_text("#error rejected\n")
        self.assertEqual(build(False), unchanged)
        self.assertFalse((out / "a.ll.receipt.json").exists())
        header.write_text("#define VALUE 42\n")
        self.assertEqual(build(), unchanged)
        self.assertIn(b"ret i32 42", ir.read_bytes())
        if driver:
            # Direct ABI discovery must not inherit pooled compiler dependencies.
            pooled = ir.read_bytes()
            rows, _ = compile_arm7(clang, [first], out,
                lambda path: (path, ["-target", "armv5te-none-eabi"], []), directory=root)
            self.assertTrue(rows[0]["success"], rows)
            self.assertEqual(ir.read_bytes(), pooled)
            receipt = json.loads((out / "a.ll.receipt.json").read_bytes())
            self.assertNotIn(str(driver.resolve()), receipt["inputs"])

    def test_real_batch_incremental_headers_and_failure(self):
        cache={line.split(':',1)[0]:line.split('=',1)[1] for line in (BUILD/'CMakeCache.txt').read_text().splitlines()
               if ':' in line and '=' in line and not line.startswith('//')}

        source=self.workspace('batch paths # ')
        output=source/'out'
        header=source/'values.inc'
        header.write_text('.byte 17\n')
        for name in ('first','second'):
            (source/(name+'.s')).write_text('.section .rodata\n.include "values.inc"\n')
        recipes=(ROOT/'assets/assets.cmake').read_text()
        functions=recipes[recipes.index('function(hg_asset_batches '):recipes.index('# Source-owned asset plans.')]
        (source/'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.20)
project(Batch NONE)
set(GEN4_STAGE assets)
set(Python3_EXECUTABLE [==['''+sys.executable+''']==])
set(hg_asset_source [==['''+str(ROOT)+''']==])
include("${hg_asset_source}/../common/compiler/native_sources.cmake")
'''+functions+'''
set(sources "${CMAKE_SOURCE_DIR}/first.s" "${CMAKE_SOURCE_DIR}/second.s")
hg_asset_batches(test script "${CMAKE_BINARY_DIR}/work" "${CMAKE_BINARY_DIR}/bins" "${sources}"
 --game [==['''+str(ROOT.parents[1]/'upstream/pokeheartgold')+''']==]
 --libntr [==['''+str(ROOT.parents[1]/'upstream/libntr')+''']==]
 --generated-files "${CMAKE_BINARY_DIR}/generated/files"
 --clang [==['''+cache['CMAKE_C_COMPILER']+''']==]
 --objcopy [==['''+cache['HG_ASSET_OBJCOPY']+''']==]
 --readelf [==['''+cache['HG_ASSET_READELF']+''']==])
add_custom_target(data ALL DEPENDS "${CMAKE_BINARY_DIR}/bins/first.bin" "${CMAKE_BINARY_DIR}/bins/second.bin")
''')
        command = [*self.configure(source, output, 'Unix Makefiles'), '-j2']
        self.command(command)
        bins=[output/'bins'/f'{name}.bin' for name in ('first','second')]
        self.assertEqual([p.read_bytes() for p in bins],[b'\x11',b'\x11'])
        before=[p.stat().st_mtime_ns for p in bins]
        self.command(command)
        self.assertEqual(before,[p.stat().st_mtime_ns for p in bins])
        bins[1].unlink()
        self.command(command)
        self.assertEqual([p.read_bytes() for p in bins],[b'\x11',b'\x11'])
        header.write_text('.byte 23\n')
        # Force a distinct Make timestamp without a wall-clock sleep. Only
        # this temporary included file changes; the source/manifest do not.
        newer=max(p.stat().st_mtime_ns for p in bins)+2_000_000_000
        os.utime(header,ns=(newer,newer))
        self.command(command)
        self.assertEqual([p.read_bytes() for p in bins],[b'\x17',b'\x17'])
        (source/'second.s').write_text('.data\n.word unresolved_symbol\n')
        # Apple Make can compare modification times at coarse resolution.
        # Backdate outputs instead of sleeping to force this failure probe.
        for binary in bins:
            os.utime(binary,(1,1))
        self.assertIn('unresolved relocations', self.command(command, expected=(1, 2)))
        self.assertFalse((output/'work/batch-0.d').exists())
        self.assertFalse(bins[1].exists())


class SourceCartridge(BuildTest):
    def test_sdk_directory_encoding_and_payload(self):
        work = self.workspace()
        entries = []
        for index,name in enumerate(('data/a','sound/music.sdat','data/sub/b','data/z')):
            source=work/str(index);source.write_bytes(bytes([index+1])*(index+3))
            entries.append(dict(path=name,source=str(source)))
        output=work/'cartridge.nds';manifest=work/'manifest.json'
        result=pack(entries,output,manifest);raw=output.read_bytes()
        self.assertEqual(raw[12:18],b'ADAJ01')
        fnt_offset,fnt_size,fat_offset,fat_size=struct.unpack_from('<IIII',raw,0x40)
        self.assertEqual(fat_size,32)
        fnt=raw[fnt_offset:fnt_offset+fnt_size]
        def lookup(path):
            directory=0
            for part in path.split('/'):
                position,file_id,_=struct.unpack_from('<IHH',fnt,directory*8)
                while True:
                    length=fnt[position];position+=1
                    if not length:raise KeyError(path)
                    name=fnt[position:position+(length&127)].decode();position+=length&127
                    child=None
                    if length&128:child=struct.unpack_from('<H',fnt,position)[0]&4095;position+=2
                    if name==part:
                        if child is None:return file_id
                        directory=child;break
                    if child is None:file_id+=1
        for entry in entries:
            file_id=lookup(entry['path']);start,end=struct.unpack_from('<II',raw,fat_offset+file_id*8)
            self.assertEqual(start%4,0)
            self.assertEqual(raw[start:end],Path(entry['source']).read_bytes())
        self.assertEqual(struct.unpack_from('<I',raw,0x80)[0],len(raw))
        self.assertFalse(result['retail_file_ids_verified'])
        self.assertEqual(json.loads(manifest.read_text())['image_bytes'],len(raw))
        previous=raw;entries[-1]['source']=str(work/'absent')
        with self.assertRaises(FileNotFoundError):pack(entries,output,manifest)
        self.assertEqual(output.read_bytes(),previous)

    def test_overlay_inputs_reach_cartridge(self):
        work = self.workspace('overlay pack ')
        (work / 'filesystem.mk').write_text('NITROFS_FILES := files/a\n\n')
        (work / 'files').mkdir()
        (work / 'files/a').write_bytes(b'resource')
        table = struct.pack('<8I', 0, 0, 0, 0, 0, 0, 1, 0)
        payload = b'example payload'
        (work / 'table').write_bytes(table)
        (work / 'image').write_bytes(payload)
        spec = dict(table='table', table_sha256=hashlib.sha256(table).hexdigest(),
                    files=[dict(path='image', file_id=1, sha256=hashlib.sha256(payload).hexdigest())])
        (work / 'spec.json').write_text(json.dumps(spec))
        cmake = (ROOT / 'assets/assets.cmake').read_text()
        (work / 'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.20)
project(Pack NONE)
set(hg_asset_aux "{work}")
set(hg_asset_source "{ROOT}")
set(Python3_EXECUTABLE "{sys.executable}")
set(game_source "{work}")
set(cartridge_files "{work}/generated")
add_custom_target(heartgold_runtime_cartridge_assets)
''' + cmake[cmake.index('set(HEARTGOLD_ARM9_OVERLAY_SPEC '):])
        build = self.configure(work, work / 'obj', 'Ninja', f'-DHEARTGOLD_ARM9_OVERLAY_SPEC={work}/spec.json')
        command = [*build, '--target', 'heartgold_cartridge']
        self.command(command)
        card = work / 'cartridge/heartgold-source-cartridge.nds'
        raw = card.read_bytes()
        offset, size = struct.unpack_from('<II', raw, 0x50)
        self.assertEqual(raw[offset:offset + size], table)
        self.assertEqual(raw[-len(payload):], payload)
        from nitrofs import read_arm9_overlays
        self.assertEqual(read_arm9_overlays(card), [(struct.unpack('<8I', table), payload)])
        truncated = work / 'truncated.nds'
        truncated.write_bytes(raw[:-1])
        with self.assertRaisesRegex(ValueError, 'outside image'):
            read_arm9_overlays(truncated)
        (work / 'image').write_bytes(b'corrupt')
        self.assertIn('checksum mismatch', self.command(command, expected=1))
        self.assertEqual(card.read_bytes(), raw)

    def test_original_plan_is_independent_of_generated_files(self):
        game=ROOT.parents[1]/'upstream/pokeheartgold'

        generated=self.workspace()
        before=inventory(game,generated)
        self.assertEqual(len(before),384)
        self.assertEqual(len({e['path'] for e in before}),384)
        for entry in before:
            source=Path(entry['source'])
            if source.is_relative_to(generated):source.parent.mkdir(parents=True,exist_ok=True);source.touch()
        self.assertEqual(before,inventory(game,generated))
        title=next(e for e in before if e['path']=='a/0/4/6')
        self.assertTrue(title['source'].endswith('/demo/title/titledemo.narc'))


class Bindings(BuildTest):
    """Use real ARM64 objects and dyld, including cyclic references."""

    def setUp(self):
        self.work = self.workspace('overlay-binding-')
        self.cc = [args.compiler, '-arch', 'arm64']

    def test_pc_box_state_callbacks(self):
        """Type-check the assembly dispatch tables against the native C definitions."""
        from compilation import compiler_arguments, frontend_inputs

        assembly = (GAME / 'asm/overlay_14_state_dispatch_rodata_67.s').read_text()
        callbacks = []
        for table, count in (('gPCBoxStateTable', 179), ('gPCBoxYesNoHandlers', 10)):
            entries = assembly.split(table + ':\n')[1].split('\n\n')[0]
            names = re.findall(r'\bPCBox_\w+', entries)
            self.assertEqual(len(names), count)
            callbacks.extend(names)

        member = 'application/pc_box/pc_box_states.c'
        commands = json.loads((BUILD / 'compile_commands.json').read_text())
        row = next(r for r in commands if r['file'].endswith('/' + member))
        command, _ = frontend_inputs(compiler_arguments(row))
        probe = self.work / 'pc_box_callbacks.c'
        probe.write_text(native(member) + '\nstatic const PCBoxStateFunc callbacks[] = {\n'
                         + ',\n'.join(callbacks) + '\n};\n')
        command[command.index(row['file'])] = str(probe)
        self.command([*command, '-fsyntax-only', '-Werror=return-type', '-Werror=incompatible-function-pointer-types'])

    def test_response_files(self):
        work = self.work
        (work / 'inputs.rsp').write_text('"objects with spaces/main.o"')
        (work / 'args.rsp').write_text('-arch arm64 @inputs.rsp')
        names = ['@executable_path/native-overlays', '@loader_path', '@rpath/liba.dylib']
        self.assertEqual(binding.expand_response(['@args.rsp', *names], work),
                         ['-arch', 'arm64', 'objects with spaces/main.o', *names])
        with self.assertRaisesRegex(FileNotFoundError, r'missing\.rsp'):
            binding.expand_response(['@missing.rsp'], work)

    def test_cross_game_dependency(self):
        probe = self.work / 'boundary.c'

        def build(name, code, *libraries):
            probe.write_text(code)
            output = self.work / name
            self.command([*self.cc, '-dynamiclib', probe, *libraries,
                          f'-Wl,-install_name,@rpath/{name}', '-o', output])
            return output

        support = build('libheartgold_dwc_status.dylib', 'int support(void) { return 1; }')
        foreign = build('libplatinum_image_1.dylib',
                        'extern int support(void); int use(void) { return support(); }', support)
        with self.assertRaisesRegex(ValueError, 'Unverified runtime dependencies for platinum') as caught:
            binding.overlay_bindings_bindings(foreign, {})
        self.assertIn(support.name, str(caught.exception))

    def test_cyclic_bindings_and_reset(self):
        work = self.work
        overlays = ROOT.parent / 'common/overlays'
        includes = ['-I' + str(folder) for folder in (args.sdk.resolve() / 'include', overlays, ROOT / 'os')]
        sources = {1:'''extern int main_provider(void); extern int B_read(void);
const unsigned HG_NativeOverlay1_ID=1;
static int value;
int A_read(void) { return value; }
int A_step(void) { value += main_provider(); return B_read(); }
int (*const A_callback)(void)=B_read;
''',2:'''extern int A_read(void);
const unsigned HG_NativeOverlay2_ID=2;
int B_read(void) { return A_read()+1; }
int (*B_callback)(void)=A_read;
'''}
        (work/'registry.inc').write_text('HG_NATIVE_OVERLAY(1)\nHG_NATIVE_OVERLAY(2)\n')
        main = work/'main.c'
        main.write_text('''#include "ntr_host.h"
#include "overlay_native.h"
#include <assert.h>
#include <dlfcn.h>
extern int HG_PrepareGameOverlays(void);
extern int A_read(void), A_step(void);
extern int (*const A_callback)(void);
extern int (*B_callback)(void);
static unsigned lookup_count;
void *HG_TestLookup(void *handle, const char *name) { ++lookup_count; return dlsym(handle,name); }
int main_provider(void) { return 23; }
int main(int argc, char **argv) {
    (void)argv;
    if (argc>1) { B_callback=0; assert(!HG_PrepareGameOverlays()); return 0; }
    assert(HG_PrepareGameOverlays());
    assert(lookup_count==3); // A_read, B_read and main_provider, each exactly once.
    HG_OverlayImage *a=HG_GetOverlayImage(1), *b=HG_GetOverlayImage(2);
    assert(a && b && HG_LoadOverlayImage(a) && HG_LoadOverlayImage(b));
    assert(HG_StartOverlayImage(a) && HG_StartOverlayImage(b));
    assert(A_read()==0 && A_callback()==1 && B_callback()==0);
    assert(A_step()==24 && A_read()==23);
    assert(HG_UnloadOverlayImage(a) && HG_LoadOverlayImage(a) && HG_StartOverlayImage(a));
    assert(A_read()==0 && A_callback()==1);
    assert(HG_UnloadOverlayImage(a) && HG_UnloadOverlayImage(b));
    assert(HG_ReleaseOverlayImage(a) && HG_ReleaseOverlayImage(b));
    return 0;
}
''')
        # Collect real definitions first, then link the reciprocal imports.
        archives, images, owners = [], {}, {}
        for ident, code in sources.items():
            path = work / f'image_{ident}.c'
            path.write_text(code)
            obj = path.with_suffix('.o')
            self.command([*self.cc, '-c', path, '-o', obj])
            owners.update({symbol: ident for symbol in binding.symbols(obj)})
            archive = work / f'libheartgold_overlay_{ident}.a'
            self.command(['ar', 'rcs', archive, obj])
            archives.append(archive)
        self.command([*self.cc, '-c', main, *includes, '-o', work / 'main.o'])
        providers = binding.generate_contracts([work / 'main.o'], archives, work)

        # Moving the guest generation must leave the published link evidence accurate.
        from compilation import relocate
        stage, final = work / 'stage', work / 'published'
        stage.mkdir()
        moved = binding.generate_contracts([work / 'main.o'], archives, stage, relative_responses=True)
        self.assertEqual(moved, providers)
        relocate(stage, stage, final)
        stage.rename(final)
        for ident in sources:
            response = final / f'image_{ident}.rsp'
            proof = json.loads(response.with_suffix('.link.json').read_text())
            self.assertIn(str(response), proof)
            for path, expected in proof.items():
                self.assertEqual(hashlib.sha256(Path(path).read_bytes()).hexdigest(), expected)
            for line in response.read_text().splitlines():
                self.assertIn(str(final / json.loads(line)), proof)
        for symbol, owner in owners.items():
            self.assertEqual(providers[symbol], owner, symbol)
        for ident in sources:
            image = work / f'libheartgold_image_{ident}.dylib'
            images[ident] = image
            self.command([*self.cc, '-dynamiclib', work / f'image_{ident}.o',
                          '@' + str(work / f'image_{ident}.rsp'), f'-Wl,-install_name,@rpath/{image.name}',
                          '-Wl,-rpath,@loader_path', '-o', image])
        manifest = work / 'bindings.inc'
        binding.overlay_bindings_generate(images, providers, manifest, work / 'bindings.json')
        cc = [*self.cc, '-std=c11', '-UNDEBUG', *includes, '-I' + str(work)]
        loader = work / 'game_overlays.o'
        self.command([*cc, '-Ddlsym=HG_TestLookup', '-c', overlays / 'game_overlays.c', '-o', loader])
        self.command([*cc, loader, overlays / 'overlay_native.c', main, *images.values(),
                      '-Wl,-export_dynamic,-rpath,@executable_path', '-o', work / 'heartgold'])

        # Run without the stub libraries. The temporary workspace owns all artifacts.
        interfaces = list((work / 'interfaces').glob('*.tbd'))
        self.assertTrue(interfaces)
        for path in interfaces:
            path.rename(path.with_suffix('.offline'))
        self.command([work / 'heartgold'])
        error = self.command([work / 'heartgold', 'corrupt'], stream='stderr')
        self.assertIn('HG_BINDING_FAILURE', error)
        with self.assertRaisesRegex(ValueError, 'Incorrect two-level provider'):
            binding.overlay_bindings_generate(images, providers | {'_B_read': 1}, manifest, work / 'wrong-bindings.json')
        binding.overlay_bindings_generate(images, providers, manifest, work / 'bindings.json')


def generate():
    decode, encode = unicode_tables(GAME / 'charmap.txt')
    digest = hashlib.sha256(struct.pack('<65536I', *decode) + struct.pack('<65536H', *encode)).hexdigest()
    assert digest == '42a7e27a2206e69e334901ab40ab87b1f08d692908aa6800604479f0eda04ece', 'Saved name encoding changed; existing extended names require migration'
    for scalar in range(32, 65534):
        if 0x7f <= scalar < 0xa0 or 0xd800 <= scalar <= 0xdfff or 0xfdd0 <= scalar <= 0xfdef:
            continue
        assert encode[scalar] not in RESERVED and decode[encode[scalar]] == scalar
    font = native('font_data.c')
    album = native('application/main_menu/wonder_card_album.c')
    naming = native('naming_screen.c')
    code = '''#include "unicode_text.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef int BOOL; typedef void NARC;
#define TRUE 1
#define FALSE 0
#define EOS 0xffff
#define EXT_CTRL_CODE_BEGIN 0xfffe
#define CHAR_LF 0xe000
#define CHAR_JP_SPACE 1
#define GF_ASSERT assert
#define NELEMS(x) (sizeof(x)/sizeof((x)[0]))
struct GlyphInfo { u8 data[128]; u8 width,height; };
static u16 sFontHalfRowLookupTable[256],sBgColor,sFgColor,sShadowColor;
'''
    for kind in ('enum GlyphShape', 'struct FontHeader', 'struct FontData'):
        code += re.search(r'\b' + kind + r' \{.*?\n\};', font, re.S)[0] + '\n'
    code += '''static u32 GetGlyphWidth_VariableWidth(struct FontData *, int);
static u32 GetGlyphWidth_FixedWidth(struct FontData *, int);
'''
    code += function(original('string_control_code.c'), 'MsgArray_SkipControlCode') + '\n'
    text = original('text.c')
    for name in ('GenerateFontHalfRowLookupTable', 'DecompressGlyphTile'):
        code += function(text, name) + '\n'
    for name in ('HG_FontDataUnicode', 'HG_StringGlyphWidth', 'TryLoadGlyph',
                 'GetStringWidth', 'GetStringWidthFirstLine', 'GetStringWidthMultiline',
                 'StringAllCharsValid', 'GetGlyphWidth_VariableWidth', 'GetGlyphWidth_FixedWidth', 'GetGlyphWidth'):
        code += function(font, name) + '\n'
    code += '''typedef void OverlayManager;
typedef int (*MysteryGiftMenuFunc)(OverlayManager *);
static int WonderCardAlbum_ReturnToCardMenu(OverlayManager *p) {return 31;}
static int WonderCardAlbum_ConfirmTrash(OverlayManager *p) {return 32;}
static int WonderCardAlbum_SelectShare(OverlayManager *p) {return 33;}
static int WonderCardAlbum_SelectTrash(OverlayManager *p) {return 34;}
'''
    code += re.search(r'static const MysteryGiftMenuFunc HG_AlbumActions\[\] = \{.*?\n\};', album, re.S)[0] + '\n'
    for name in ('HG_AlbumActionId', 'HG_AlbumAction'):
        code += function(album, name) + '\n'
    code += function(naming, 'HG_NameErase') + '\n'
    code += '''static int lastLegacy;
static void legacy(struct FontData *f,u16 id,struct GlyphInfo *g) {lastLegacy=id;memset(g,0x55,sizeof(*g));}
void HG_TestGameText(void) {
    u8 widths[509];memset(widths,7,sizeof(widths));
    struct FontData f={0};f.header.numGlyphs=509;f.header.fixedWidth=8;f.header.fixedHeight=16;
    f.glyphWidths=widths;f.glyphWidthFunc=GetGlyphWidth_VariableWidth;f.uncompGlyphFunc=legacy;
    struct GlyphInfo glyph;
    GenerateFontHalfRowLookupTable(3,5,4);
    TryLoadGlyph(&f,123,&glyph);assert(lastLegacy==122 && glyph.width==0x55);
    TryLoadGlyph(&f,0x401,&glyph);assert(glyph.width==12 && glyph.height==16);
    int ink=0;for(unsigned i=0;i<sizeof(glyph.data);++i)for(int shift=0;shift<8;shift+=4){
        int p=(glyph.data[i]>>shift)&15;assert(p==0 || p==3 || p==4);ink|=p==3;
    }assert(ink);
    u16 mixed[]={1,0x401,0xd83d,0xde00,2,EOS};
    assert(GetStringWidth(&f,mixed,1)==41);
    assert(GetStringWidthFirstLine(&f,mixed,1)==41);
    assert(GetStringWidthMultiline(&f,mixed,1)==41);
    assert(StringAllCharsValid(&f,mixed));
    u16 controlled[]={EXT_CTRL_CODE_BEGIN,1,0,EXT_CTRL_CODE_BEGIN,2,0,0x401,EOS};
    assert(StringAllCharsValid(&f,controlled) && GetStringWidth(&f,controlled,0)==12);
    u16 lines[]={0x401,CHAR_LF,1,2,EOS};
    assert(GetStringWidthFirstLine(&f,lines,0)==12 && GetStringWidthMultiline(&f,lines,0)==14);
    assert(GetGlyphWidth(&f,123)==7 && GetGlyphWidth(&f,0x401)==12);
    u16 invisible[2];assert(HG_TextEncode("\u200b",invisible,2)==1);
    assert(GetGlyphWidth(&f,invisible[0])==0 && GetStringWidth(&f,invisible,0)==0);
    f.isFixedWidthFont=1;f.glyphWidthFunc=GetGlyphWidth_FixedWidth;
    TryLoadGlyph(&f,0x401,&glyph);assert(glyph.width==8);
    assert(GetStringWidth(&f,mixed,0)==32);
    for(unsigned i=0;i<NELEMS(HG_AlbumActions);++i){
        assert((uintptr_t)HG_AlbumActions[i]>UINT32_MAX);
        u32 id=HG_AlbumActionId(HG_AlbumActions[i]);assert(id==0x10000+i);
        assert(HG_AlbumAction(id)==HG_AlbumActions[i] && HG_AlbumAction(id)(NULL)==31+(int)i);
    }
    for(uintptr_t state=0;state<31;++state)assert(HG_AlbumActionId((MysteryGiftMenuFunc)state)==state);
    assert(!HG_AlbumAction(0xffff) && !HG_AlbumAction(0x10004) && !HG_AlbumAction(UINT32_MAX));
    u16 name[]={0xd83d,0xde00,EOS,1,1,EOS};
    assert(HG_NameErase(name,2)==0 && name[0]==EOS && name[1]==CHAR_JP_SPACE);
    name[0]=123;assert(name[1]==CHAR_JP_SPACE); // Appending cannot expose the old low surrogate.
    assert(HG_NameErase(name,1)==0 && HG_NameErase(name,0)==0);
    u16 mixedName[]={123,0xd83d,0xde00,EOS};
    assert(HG_NameErase(mixedName,3)==1 && mixedName[0]==123 && mixedName[1]==EOS && mixedName[2]==CHAR_JP_SPACE);
}
'''
    return code


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unicode-output', type=Path)
    parser.add_argument('--build', type=Path, default=os.environ.get('HEARTGOLD_TEST_BINARY_DIR', ROOT.parents[1] / 'build/macos-arm64/heartgold/release/obj'))
    parser.add_argument('--oracle-build', type=Path)
    parser.add_argument('--sdk', type=Path, default=GAME.parent / 'libntr')
    parser.add_argument('--compiler', default='clang')
    args, cases = parser.parse_known_args()
    if args.unicode_output:
        args.unicode_output.parent.mkdir(parents=True, exist_ok=True)
        args.unicode_output.write_text(generate())
    else:
        BUILD = args.build.resolve()
        ORACLE = args.oracle_build.resolve() if args.oracle_build else BUILD
        unittest.main(argv=[sys.argv[0], *cases])
