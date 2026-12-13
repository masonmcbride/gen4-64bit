#include "unicode_text.h"
#include "host_text.h"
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
    std::vector<uint16_t> normalized(std::strlen(utf8) + 1);
    int units = HG_HostUtf8ToNfc(utf8, normalized.data(), normalized.size());
    if (units < 0 || static_cast<size_t>(units) >= capacity) return -1;
    std::vector<uint16_t> encoded;
    for (int index = 0; index < units; ++index) {
        uint16_t high = normalized[index];
        if (high >= 0xd800 && high <= 0xdbff) {
            if (++index == units) return -1;
            uint16_t low = normalized[index];
            if (low < 0xdc00 || low > 0xdfff) return -1;
            uint32_t cp = 0x10000 + ((high - 0xd800u) << 10) + (low - 0xdc00u);
            if (!scalarAllowed(cp)) return -1;
            encoded.push_back(high);
            encoded.push_back(low);
        } else {
            if (!scalarAllowed(high) || !HG_UnicodeGame[high]) return -1;
            encoded.push_back(HG_UnicodeGame[high]);
        }
    }
    std::copy(encoded.begin(), encoded.end(), out);
    out[encoded.size()] = 0xffff;
    return units;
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
    return HG_HostUtf16ToUtf8(unicode.data(), unicode.size(), out, capacity);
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
    std::array<uint8_t, 256> pixels{};
    if (!HG_HostRasterGlyph(cp, h, std::max(2u, w), pixels.data())) return result;
    for (unsigned y = 0; y < h; ++y) {
        for (unsigned x = 0; x < w; ++x) {
            unsigned color = pixels[y * 16 + x] >= 96 ? 1 : 0;
            if (!color && x && y && pixels[(y - 1) * 16 + x - 1] >= 96) color = 2;
            const unsigned tile = (y / 8) * 2 + x / 8;
            const unsigned offset = tile * 16 + (y % 8) * 2;
            const unsigned row = (result.tiles[offset] | (result.tiles[offset + 1] << 8))
                               | (color << (14 - 2 * (x % 8)));
            result.tiles[offset] = static_cast<uint8_t>(row);
            result.tiles[offset + 1] = static_cast<uint8_t>(row >> 8);
        }
    }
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
