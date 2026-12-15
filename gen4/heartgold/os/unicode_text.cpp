#include "unicode_text.h"
#ifdef __APPLE__
#import <AppKit/AppKit.h>
#import <CoreText/CoreText.h>
#include <cmath>
#else
#include "../../common/runtime/desktop.h"
#endif
#include "hg_unicode_map.inc"
#include <algorithm>
#include <array>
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

int HG_TextEncode(const char *utf8, uint16_t *out, size_t capacity)
{
    if (!utf8 || !out || !capacity) return -1;
    // Validate the entire normalized name before updating the save buffer.
    std::vector<uint16_t> normalized;
#ifdef __APPLE__
    @autoreleasepool {
        NSString *text = [NSString stringWithUTF8String:utf8].precomposedStringWithCanonicalMapping;
        if (!text || text.length >= capacity) return -1;
        normalized.resize(text.length);
        if (text.length) [text getCharacters:normalized.data() range:NSMakeRange(0, text.length)];
    }
#else
    normalized.resize(std::strlen(utf8) + 1);
    int units = HG_HostUtf8ToNfc(utf8, normalized.data(), normalized.size());
    if (units < 0 || static_cast<size_t>(units) >= capacity) return -1;
    normalized.resize(units);
#endif
    for (size_t i = 0; i < normalized.size(); ++i) {
        uint16_t high = normalized[i];
        if (high >= 0xd800 && high <= 0xdbff) {
            if (++i == normalized.size()) return -1;
            uint16_t low = normalized[i];
            if (low < 0xdc00 || low > 0xdfff) return -1;
            if (!scalarAllowed(0x10000 + ((high - 0xd800u) << 10) + (low - 0xdc00u))) return -1;
        } else {
            if (!scalarAllowed(high) || !HG_UnicodeGame[high]) return -1;
            normalized[i] = HG_UnicodeGame[high];
        }
    }
    std::copy(normalized.begin(), normalized.end(), out);
    out[normalized.size()] = 0xffff;
    return static_cast<int>(normalized.size());
}

int HG_TextDecode(const uint16_t *text, char *out, size_t capacity)
{
    if (!text || !out || !capacity) return -1;
    std::vector<uint16_t> unicode;
    for (size_t index = 0; index < 4096 && *text != 0xffff; ++index) {
        uint32_t cp = HG_TextRead(&text);
        if (!cp) cp = 0xfffd;
        if (cp >= 0x10000) {
            cp -= 0x10000;
            unicode.push_back(0xd800 + (cp >> 10));
            unicode.push_back(0xdc00 + (cp & 1023));
        } else {
            unicode.push_back(static_cast<uint16_t>(cp));
        }
    }
    if (unicode.empty()) { out[0] = 0; return 0; }
#ifdef __APPLE__
    @autoreleasepool {
        NSString *value = [NSString stringWithCharacters:unicode.data() length:unicode.size()];
        const char *bytes = value.UTF8String;
        if (!bytes) return -1;
        size_t size = std::strlen(bytes);
        if (size >= capacity) return -1;
        std::memcpy(out, bytes, size + 1);
        return static_cast<int>(size);
    }
#else
    return HG_HostUtf16ToUtf8(unicode.data(), unicode.size(), out, capacity);
#endif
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
    const unsigned h = std::clamp(height, 8u, 16u);
    const unsigned w = fixed ? std::clamp(fixed, 1u, 16u) : 12u;
    auto pack = [&](unsigned columns, unsigned rows, auto pixel) {
        for (int y = 0; y < (int)rows; ++y) {
            for (int x = 0; x < (int)columns; ++x) {
                unsigned color = pixel(x, y) ? 1 : pixel(x - 1, y - 1) ? 2 : 0;
                unsigned tile = (y / 8) * 2 + x / 8;
                unsigned offset = tile * 16 + (y % 8) * 2;
                unsigned bits = color << (14 - 2 * (x % 8));
                result.tiles[offset] |= bits & 255;
                result.tiles[offset + 1] |= bits >> 8;
            }
        }
    };
#ifdef __APPLE__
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
            pack(16, 16, pixel);
        }
        CFRelease(line); CGContextRelease(ctx); CFRelease(font); CFRelease(str);
        if (!hasGlyph) return result;
    }
#else
    std::array<uint8_t, 256> pixels{};
    if (!HG_HostRasterGlyph(cp, h, std::max(2u, w), pixels.data())) return result;
    pack(w, h, [&](int x, int y) { return x >= 0 && y >= 0 && pixels[y * 16 + x] >= 96; });
#endif
    result.width = static_cast<uint8_t>(w);
    result.valid = true;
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

#ifdef __APPLE__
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
#endif
