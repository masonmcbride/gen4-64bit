#import <AppKit/AppKit.h>
#include "unicode_text.h"
#include <array>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>
extern "C" void HG_TestGameText(void);

static void roundtrip(const char *text) {
    uint16_t encoded[256];char decoded[2048];
    assert(HG_TextEncode(text,encoded,256)>=0);
    assert(HG_TextDecode(encoded,decoded,sizeof(decoded))>=0);
    assert(!strcmp(text,decoded));
}
static std::vector<uint16_t> encode(const char *s) {
    std::vector<uint16_t> text(256);int n=HG_TextEncode(s,text.data(),text.size());
    assert(n>=0);text.resize(n+1);return text;
}
static void card(const char *directory,const char *event,const char *expected) {
    char path[1024];snprintf(path,sizeof(path),"%s/%s-2010.pcd",directory,event);
    FILE *f=fopen(path,"rb");assert(f);unsigned char raw[856];assert(fread(raw,1,sizeof(raw),f)==sizeof(raw));fclose(f);
    uint16_t text[36];for(int i=0;i<36;++i)text[i]=raw[0x104+i*2]|(raw[0x105+i*2]<<8);
    char title[512];assert(HG_TextDecode(text,title,sizeof(title))>0);assert(!strcmp(title,expected));
    const uint16_t *p=text;
    while(*p!=0xffff){uint32_t cp=HG_TextRead(&p);if(cp!=32)assert(HG_TextGlyph(cp,16,0,nullptr,nullptr));}
}
int main(int argc,char **argv) { @autoreleasepool {
    assert(argc==3);
    HG_TestGameText();
    assert(HG_TextUnicode(0x401)==0xac00); // 가: original Korean game ID, not shifted.
    for(const char *text:{"English Pokémon", "한국어 日本語 鳳王 凤王", "Русский Ελληνικά", "😀 𠮷", "색이 다른 전설의 포켓몬 라이코"})roundtrip(text);
    uint16_t units[32]={};char utf8[512]={};
    assert(HG_TextEncode("가",units,32)==1 && units[0]==0x401); // IME NFD -> NFC.
    assert(HG_TextEncode("😀",units,32)==2);
    const uint16_t *pair=units;assert(HG_TextRead(&pair)==0x1f600 && pair==units+2);
    for(const char *bad:{"\xff", "\xed\xa0\x80", "a\nb", "\xef\xbf\xbf"})assert(HG_TextEncode(bad,units,32)<0);
    units[0]=0x1234;assert(HG_TextEncode("鳳王",units,2)<0 && units[0]==0x1234);
    assert(HG_TextEncode("鳳王",units,3)==2 && units[2]==0xffff);
    uint8_t spaceWidth=255;
    assert(HG_TextGlyph(0x200b,16,0,nullptr,&spaceWidth) && spaceWidth==0);
    assert(HG_TextGlyph(0xa0,16,0,nullptr,&spaceWidth) && spaceWidth==6);
    for(const char *name:{"鳳王","凤王","라이코","😀"}){
        auto text=encode(name);const uint16_t *p=text.data();
        while(*p!=0xffff){uint32_t cp=HG_TextRead(&p);uint8_t tiles[64],width=0;
            assert(HG_TextGlyph(cp,16,0,tiles,&width) && width>0 && width<=16);
            bool ink=false;for(auto b:tiles)ink|=b!=0;assert(ink);
            uint8_t fixedWidth=0;assert(HG_TextGlyph(cp,16,8,nullptr,&fixedWidth) && fixedWidth==8);
        }
    }
    // F has a broad top bar and a narrow bottom stem: catch vertical flips.
    for(unsigned h:{8u,16u}){
        uint8_t tile[64];assert(HG_TextGlyph('F',h,0,tile,nullptr));
        std::vector<int> spans;
        for(unsigned y=0;y<16;++y){int count=0;
            for(int x=0;x<16;++x){int o=((y/8)*2+x/8)*16+(y%8)*2;int p=((tile[o]|tile[o+1]<<8)>>(14-2*(x%8)))&3;count+=p==1;}
            if(count){assert(y<h);spans.push_back(count);}
        }
        assert(!spans.empty() && spans.front()>spans.back());
    }
    card(argv[2],"raikou-shinsegae","색이 다른 전설의 포켓몬 라이코");
    card(argv[2],"raikou-cgv","내가 선택한 전설의 포켓몬 라이코");
    assert(!HG_NameActive() && !HG_NameQueue("鳳王"));
    auto old=encode("Ho-Oh");HG_NameBegin(old.data(),10);assert(HG_NameActive());
    assert(HG_NameTake(units,32)<0 && !HG_NameQueue("12345678901"));
    assert(HG_NameQueue("鳳王") && HG_NameTake(units,32)==2);
    assert(HG_TextDecode(units,utf8,sizeof(utf8))>0 && !strcmp(utf8,"鳳王"));
    assert(HG_NameTake(units,32)<0);HG_NameEnd();assert(!HG_NameActive() && HG_NameTake(units,32)<0);
    HG_NameBegin(old.data(),1);assert(!HG_NameQueue("😀"));HG_NameEnd();

    // Export the actual cached two-bit glyphs, enlarged without smoothing.
    NSArray<NSString *> *rows=@[@"색이 다른 전설의 포켓몬 라이코",@"내가 선택한 전설의 포켓몬 라이코",@"鳳王 凤王 라이코 日本語 😀",@"AbgF"];
    const int zoom=3,width=320*zoom,height=20*(int)rows.count*zoom;
    NSBitmapImageRep *bmp=[[NSBitmapImageRep alloc] initWithBitmapDataPlanes:nullptr pixelsWide:width pixelsHigh:height bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bytesPerRow:width*4 bitsPerPixel:32];
    memset(bmp.bitmapData,255,width*height*4);
    for(NSUInteger row=0;row<rows.count;++row){auto text=encode(rows[row].UTF8String);const uint16_t *p=text.data();int cursor=0;
        while(*p!=0xffff){uint32_t cp=HG_TextRead(&p);uint8_t tile[64],w=12;if(!HG_TextGlyph(cp,16,0,tile,&w)){cursor+=6;continue;}
            for(int y=0;y<16;++y)for(int x=0;x<16;++x){int offset=((y/8)*2+x/8)*16+(y%8)*2;int packed=tile[offset]|tile[offset+1]<<8;
                int ink=(packed>>(14-2*(x%8)))&3;if(!ink)continue;
                for(int dy=0;dy<zoom;++dy)for(int dx=0;dx<zoom;++dx){int px=(cursor+x)*zoom+dx,py=(row*20+y)*zoom+dy;
                    if(px>=width || py>=height)continue;uint8_t *pixel=bmp.bitmapData+(py*width+px)*4;pixel[0]=pixel[1]=pixel[2]=ink==1?0:170;
                }
            }cursor+=w;
        }
    }
    NSString *path=[NSString stringWithUTF8String:argv[1]];
    [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
    assert([[bmp representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:path atomically:YES]);
    puts("Unicode codec, Korean event titles, CJK/emoji glyphs, and bounded naming input passed.");
} }
