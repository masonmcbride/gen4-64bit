"""Compile the game's adapted font routines and album dispatch in the host test."""
from pathlib import Path
import argparse
import hashlib
import re
import sys
import struct
import tempfile

ROOT = Path(__file__).resolve().parents[2] / 'heartgold'
sys.path.insert(0, str(ROOT / 'compiler'))
sys.path.insert(0, str(ROOT / 'assets'))
from native_sources import adapt
from unicode_map import tables, RESERVED
from test_radio_distribution import function


def generate():
    game = ROOT.parents[1] / 'upstream/pokeheartgold'
    decode, encode = tables(game / 'charmap.txt')
    digest = hashlib.sha256(struct.pack('<65536I', *decode) + struct.pack('<65536H', *encode)).hexdigest()
    assert digest == '42a7e27a2206e69e334901ab40ab87b1f08d692908aa6800604479f0eda04ece', 'Saved name encoding changed; existing extended names require migration'
    for scalar in range(32, 65534):
        if 0x7f <= scalar < 0xa0 or 0xd800 <= scalar <= 0xdfff or 0xfdd0 <= scalar <= 0xfdef:
            continue
        assert encode[scalar] not in RESERVED and decode[encode[scalar]] == scalar
    font = adapt('src/font_data.c', (game / 'src/font_data.c').read_text(), game)
    album = adapt('src/application/main_menu/wonder_card_album.c',
                  (game / 'src/application/main_menu/wonder_card_album.c').read_text(), game)
    naming = adapt('src/naming_screen.c', (game / 'src/naming_screen.c').read_text(), game)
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
    code += function(game / 'src/string_control_code.c', 'MsgArray_SkipControlCode') + '\n'
    for name in ('GenerateFontHalfRowLookupTable', 'DecompressGlyphTile'):
        code += function(game / 'src/text.c', name) + '\n'
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'font.c';path.write_text(font)
        for name in ('HG_FontDataUnicode', 'HG_StringGlyphWidth', 'TryLoadGlyph',
                     'GetStringWidth', 'GetStringWidthFirstLine', 'GetStringWidthMultiline',
                     'StringAllCharsValid', 'GetGlyphWidth_VariableWidth', 'GetGlyphWidth_FixedWidth', 'GetGlyphWidth'):
            code += function(path, name) + '\n'
        path.write_text(album)
        code += '''typedef void OverlayManager;
typedef int (*MysteryGiftMenuFunc)(OverlayManager *);
static int WonderCardAlbum_ReturnToCardMenu(OverlayManager *p) {return 31;}
static int WonderCardAlbum_ConfirmTrash(OverlayManager *p) {return 32;}
static int WonderCardAlbum_SelectShare(OverlayManager *p) {return 33;}
static int WonderCardAlbum_SelectTrash(OverlayManager *p) {return 34;}
'''
        code += re.search(r'static const MysteryGiftMenuFunc HG_AlbumActions\[\] = \{.*?\n\};', album, re.S)[0] + '\n'
        for name in ('HG_AlbumActionId', 'HG_AlbumAction'): code += function(path,name) + '\n'
        path.write_text(naming)
        code += function(path,'HG_NameErase') + '\n'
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
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(generate())
