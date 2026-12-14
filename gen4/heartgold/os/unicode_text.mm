#import <AppKit/AppKit.h>
#import <CoreText/CoreText.h>
#include "unicode_text.h"
#include "hg_unicode_map.inc"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <map>
#include <mutex>
#include <tuple>
#include <vector>

uint32_t HG_TextUnicode(uint16_t code) { return HG_GameUnicode[code]; }
uint32_t HG_TextRead(const uint16_t **text) {
    uint16_t first=*(*text)++;
    if(first>=0xd800 && first<=0xdbff) {
        uint16_t second=**text;
        if(second>=0xdc00 && second<=0xdfff) { ++*text; return 0x10000+((first-0xd800)<<10)+(second-0xdc00); }
        return 0xfffd;
    }
    return HG_TextUnicode(first);
}
static bool scalarAllowed(uint32_t cp) {
    return cp>=32 && cp<=0x10ffff && !(cp>=0x7f && cp<0xa0) &&
        !(cp>=0xd800 && cp<=0xdfff) && !(cp>=0xfdd0 && cp<=0xfdef) && (cp&0xffff)<0xfffe;
}
int HG_TextEncode(const char *utf8,uint16_t *out,size_t capacity) {
    @autoreleasepool {
        if(!utf8 || !out || !capacity)return -1;
        NSString *s=[[NSString alloc] initWithUTF8String:utf8];
        if(!s)return -1;
        s=s.precomposedStringWithCanonicalMapping;
        std::vector<uint16_t> result;
        for(NSUInteger i=0;i<s.length;++i) {
            uint32_t cp=[s characterAtIndex:i];
            if(cp>=0xd800 && cp<=0xdbff) {
                if(++i>=s.length)return -1;
                uint16_t low=[s characterAtIndex:i];
                if(low<0xdc00 || low>0xdfff)return -1;
                cp=0x10000+((cp-0xd800)<<10)+(low-0xdc00);
            }
            if(!scalarAllowed(cp))return -1;
            if(cp>65535) { result.push_back(0xd800+((cp-0x10000)>>10));result.push_back(0xdc00+((cp-0x10000)&1023)); }
            else { uint16_t code=HG_UnicodeGame[cp];if(!code)return -1;result.push_back(code); }
        }
        if(result.size()>=capacity)return -1;
        std::copy(result.begin(),result.end(),out);out[result.size()]=0xffff;
        return (int)result.size();
    }
}
int HG_TextDecode(const uint16_t *text,char *out,size_t capacity) {
    @autoreleasepool {
        if(!text || !out || !capacity)return -1;
        NSMutableString *s=[NSMutableString string];
        for(size_t n=0;*text!=0xffff && n<4096;++n) {
            uint32_t cp=HG_TextRead(&text);if(!cp)cp=0xfffd;
            if(cp>65535) { unichar pair[]={unichar(0xd800+((cp-0x10000)>>10)),unichar(0xdc00+((cp-0x10000)&1023))};[s appendString:[NSString stringWithCharacters:pair length:2]]; }
            else { unichar ch=cp;[s appendString:[NSString stringWithCharacters:&ch length:1]]; }
        }
        const char *bytes=s.UTF8String;size_t size=strlen(bytes);
        if(size>=capacity)return -1;memcpy(out,bytes,size+1);return (int)size;
    }
}
struct Glyph { uint8_t tiles[64]={};uint8_t width=0;bool valid=false; };
static std::mutex glyphLock;
static std::map<std::tuple<uint32_t,unsigned,unsigned>,Glyph> glyphs;
static Glyph raster(uint32_t cp,unsigned height,unsigned fixed) {
    Glyph result;
    if(!scalarAllowed(cp))return result;
    if((cp>=0x200b && cp<=0x200d) || cp==0x2060 || cp==0xfeff ||
            (cp>=0xfe00 && cp<=0xfe0f) || (cp>=0xe0100 && cp<=0xe01ef)) {
        result.valid=true;return result;
    }
    if(cp==0x20 || cp==0xa0 || cp==0x1680 || (cp>=0x2000 && cp<=0x200a) || cp==0x202f || cp==0x205f || cp==0x3000) {
        result.valid=true;result.width=fixed?std::clamp(fixed,1u,16u):cp==0x3000?12:6;return result;
    }
    @autoreleasepool {
        unichar chars[2];size_t count=1;
        if(cp<=65535)chars[0]=cp;
        else { cp-=0x10000;chars[0]=0xd800+(cp>>10);chars[1]=0xdc00+(cp&1023);count=2; }
        CFStringRef str=CFStringCreateWithCharacters(NULL,chars,count);
        CTFontRef base=CTFontCreateUIFontForLanguage(kCTFontUIFontSystem,16,NULL);
        if(!str || !base){if(str)CFRelease(str);if(base)CFRelease(base);return result;}
        CTFontRef font=CTFontCreateForString(base,str,CFRangeMake(0,count));CFRelease(base);
        if(!font){CFRelease(str);return result;}
        CFStringRef fontName=CTFontCopyPostScriptName(font);
        bool lastResort=CFStringFind(fontName,CFSTR("LastResort"),kCFCompareCaseInsensitive).location!=kCFNotFound;
        CFRelease(fontName);
        bool color=(CTFontGetSymbolicTraits(font)&kCTFontTraitColorGlyphs)!=0;
        uint8_t rgba[16*16*4]={};
        CGColorSpaceRef space=CGColorSpaceCreateDeviceRGB();
        CGContextRef ctx=CGBitmapContextCreate(rgba,16,16,8,64,space,kCGImageAlphaPremultipliedLast|kCGBitmapByteOrder32Big);
        CGColorSpaceRelease(space);
        if(!ctx){CFRelease(font);CFRelease(str);return result;}
        NSDictionary *attrs=@{(__bridge NSString *)kCTFontAttributeName:(__bridge id)font,
            (__bridge NSString *)kCTForegroundColorFromContextAttributeName:@YES};
        NSAttributedString *attr=[[NSAttributedString alloc] initWithString:(__bridge NSString *)str attributes:attrs];
        CTLineRef line=CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)attr);
        CGRect bounds=CTLineGetImageBounds(line,ctx);
        bool hasGlyph=!lastResort && !CGRectIsEmpty(bounds) && std::isfinite(bounds.size.width);
        if(hasGlyph) {
            unsigned h=std::clamp(height,8u,16u),w=fixed?std::clamp(fixed,1u,16u):12u;
            // Fit both axes to the DS cell; retain vertical detail in dense
            // ideographs instead of shrinking their height to fit the width.
            double sx=std::min(1.0,(w-1.0)/std::max(1.0,bounds.size.width));
            double sy=std::min(1.0,(h-2.0)/std::max(1.0,bounds.size.height));
            CGContextSetShouldAntialias(ctx,true);CGContextSetShouldSmoothFonts(ctx,false);CGContextSetGrayFillColor(ctx,1,1);
            CGContextTranslateCTM(ctx,0.5-bounds.origin.x*sx,1.0-bounds.origin.y*sy);
            CGContextScaleCTM(ctx,sx,sy);CGContextSetTextPosition(ctx,0,0);CTLineDraw(line,ctx);
            // Core Graphics bitmap rows already run from top to bottom. Crop
            // to the requested font height without reversing the glyph.
            auto alpha=[&](int x,int y){return x>=0 && x<16 && y>=0 && y<(int)h ? rgba[((16-h+y)*16+x)*4+3] : 0;};
            auto pixel=[&](int x,int y){
                unsigned a=alpha(x,y);if(a<96)return false;
                if(!color)return true;
                const uint8_t *p=rgba+((16-h+y)*16+x)*4;
                unsigned luminance=(54*p[0]+183*p[1]+19*p[2])/256;
                // Preserve outlines and dark details when color emoji are
                // reduced to the game's foreground/shadow palette.
                return luminance*255<a*150 || alpha(x-1,y)<64 || alpha(x+1,y)<64 || alpha(x,y-1)<64 || alpha(x,y+1)<64;
            };
            for(unsigned y=0;y<16;++y)for(unsigned x=0;x<16;++x) {
                unsigned ink=pixel(x,y)?1:pixel((int)x-1,(int)y-1)?2:0;
                unsigned tile=(y/8)*2+x/8,offset=tile*16+(y%8)*2;
                uint16_t row=result.tiles[offset]|(result.tiles[offset+1]<<8);
                row|=ink<<(14-2*(x%8));result.tiles[offset]=row;result.tiles[offset+1]=row>>8;
            }
            result.width=w;result.valid=true;
        }
        CFRelease(line);CGContextRelease(ctx);CFRelease(font);CFRelease(str);
    }
    return result;
}
int HG_TextGlyph(uint32_t scalar,unsigned height,unsigned fixed,uint8_t tiles[64],uint8_t *width) {
    std::lock_guard<std::mutex> guard(glyphLock);auto key=std::make_tuple(scalar,height,fixed);
    auto found=glyphs.find(key);
    if(found==glyphs.end()) { if(glyphs.size()>=4096)glyphs.clear();found=glyphs.emplace(key,raster(scalar,height,fixed)).first; }
    const Glyph &glyph=found->second;if(!glyph.valid)return 0;
    if(tiles)memcpy(tiles,glyph.tiles,64);if(width)*width=glyph.width;return 1;
}
int HG_TextCodeWidth(uint16_t code,unsigned height,unsigned fixed) {
    uint8_t width=0;return HG_TextGlyph(HG_TextUnicode(code),height,fixed,NULL,&width)?width:-1;
}
int HG_TextValid(uint16_t code) { return HG_TextCodeWidth(code,16,0)>=0; }
static std::mutex nameLock;
static bool active=false,pending=false;
static unsigned maxUnits=0;
static std::vector<uint16_t> currentName,queuedName;
void HG_NameBegin(const uint16_t *name,unsigned max_units) {
    std::lock_guard<std::mutex> guard(nameLock);maxUnits=std::min(max_units,31u);currentName.clear();
    for(unsigned i=0;name && i<maxUnits && name[i]!=0xffff;++i)currentName.push_back(name[i]);
    currentName.push_back(0xffff);queuedName.clear();pending=false;active=true;
}
void HG_NameEnd(void) { std::lock_guard<std::mutex> guard(nameLock);active=false;pending=false;queuedName.clear();currentName.clear(); }
void HG_NameSync(const uint16_t *name,unsigned units) {
    std::lock_guard<std::mutex> guard(nameLock);if(!active || pending || !name)return;
    currentName.assign(name,name+std::min(units,maxUnits));currentName.push_back(0xffff);
}
int HG_NameActive(void) { std::lock_guard<std::mutex> guard(nameLock);return active; }
int HG_NameQueue(const char *utf8) {
    std::lock_guard<std::mutex> guard(nameLock);if(!active)return 0;
    std::vector<uint16_t> encoded(maxUnits+1);int n=HG_TextEncode(utf8,encoded.data(),encoded.size());
    if(n<0)return 0;encoded.resize(n+1);queuedName=encoded;currentName=encoded;pending=true;return 1;
}
int HG_NameTake(uint16_t *name,unsigned capacity) {
    std::lock_guard<std::mutex> guard(nameLock);
    if(!active || !pending || queuedName.size()>capacity)return -1;
    std::copy(queuedName.begin(),queuedName.end(),name);pending=false;return (int)queuedName.size()-1;
}
static void nameError(void) {
    NSAlert *alert=[NSAlert new];alert.messageText=@"That name does not fit.";
    alert.informativeText=@"Use a shorter name without control characters. Emoji can use two name slots.";[alert runModal];
}
void HG_NamePaste(void) { if(!HG_NameActive())return;NSString *s=[NSPasteboard.generalPasteboard stringForType:NSPasteboardTypeString];if(s && !HG_NameQueue(s.UTF8String))nameError(); }
void HG_NameEdit(void) {
    if(!HG_NameActive())return;
    char text[512]={};unsigned limit;
    {std::lock_guard<std::mutex> guard(nameLock);HG_TextDecode(currentName.data(),text,sizeof(text));limit=maxUnits;}
    NSAlert *alert=[NSAlert new];alert.messageText=@"Enter a name";
    alert.informativeText=[NSString stringWithFormat:@"Use any installed keyboard or input method. The game has %u name slots.",limit];
    NSTextField *field=[[NSTextField alloc] initWithFrame:NSMakeRect(0,0,320,30)];field.stringValue=[NSString stringWithUTF8String:text];alert.accessoryView=field;
    [alert addButtonWithTitle:@"Use Name"];[alert addButtonWithTitle:@"Cancel"];
    alert.window.initialFirstResponder=field;
    if([alert runModal]==NSAlertFirstButtonReturn && !HG_NameQueue(field.stringValue.UTF8String))nameError();
}
