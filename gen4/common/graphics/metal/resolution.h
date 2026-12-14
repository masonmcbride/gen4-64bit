/* SPDX-License-Identifier: MIT */
#ifndef HG_RESOLUTION_H
#define HG_RESOLUTION_H
#include <stdint.h>
#include <stddef.h>
/* DS addresses/registers always use logical pixels. Presentation dimensions
 * belong to the drawable and never change these or the raster scale. */
struct HG_Resolution {
    static constexpr unsigned width=256, height=192, displays=2;
    unsigned scale=4;
    unsigned rasterWidth() const { return width*scale; }
    unsigned rasterHeight() const { return height*scale; }
    size_t displayBytes() const { return size_t(rasterWidth())*rasterHeight()*displays*4; }
    static bool parse(const char *value,unsigned &result) {
        if(!value){result=4;return true;}
        unsigned n=0;
        if(!*value)return false;
        for(const char *p=value;*p;++p) {
            if(*p<'0'||*p>'9')return false;
            n=n*10+unsigned(*p-'0');if(n>16)return false;
        }
        if(n<1)return false;
        result=n;return true;
    }
};
#endif
