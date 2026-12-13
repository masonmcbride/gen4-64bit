/* Rendering must not mix neighboring pixels or introduce filtered alpha. */
#include <nitro.h>
#include <ntr_host.h>
#include "../hardware_drivers/metal/graphics_memory.h"
#include <cassert>
#include <cstdio>

static uint8_t pixels[256*192*4];
static void render(unsigned control,bool transparent=false) {
    G3NativeVertex vertices[3]={};
    const int xy[3][2]={{-3072,-3072},{3072,-3072},{0,3072}};
    for(unsigned i=0;i<3;++i) {
        vertices[i].position[0]=xy[i][0];vertices[i].position[1]=xy[i][1];vertices[i].position[3]=4096;
        for(auto &c:vertices[i].color)c=31;
    }
    HG_G3Draw draw={0,3,(31u<<16)|(8u<<24),0,0,0xbfff0000,0,0};
    HG_G3Registers regs={};regs.clear_color=transparent?0:GX_RGB(0,0,31)|(31u<<16);regs.clear_depth=32767;
    s_reg_G3X_DISP3DCNT=control;
    assert(HG_G3Submit(vertices,3,&draw,1,s_HW_LCDC_VRAM,sizeof s_HW_LCDC_VRAM,&regs));
    assert(HG_G3Readback(pixels,1024));
}
int main() {
    render(0);
    for(unsigned i=0;i<sizeof pixels;i+=4)assert(pixels[i]==0 || pixels[i]==255);
    for(unsigned i=0;i<6;++i)render(16);
    auto before=HG_GraphicsGetMemoryStats();
    for(unsigned i=0;i<8;++i)render(16);
    auto after=HG_GraphicsGetMemoryStats();
    assert(before.buffers==after.buffers && before.textures==after.textures && before.shared_views==after.shared_views);
    unsigned mixed=0;
    for(unsigned i=0;i<sizeof pixels;i+=4)if(pixels[i] && pixels[i]<255) {
        ++mixed;assert(pixels[i]==pixels[i+1] && pixels[i+2]==255 && pixels[i+3]==255);
    }
    assert(mixed==0);
    render(16,true);unsigned covered=0;
    for(unsigned i=0;i<sizeof pixels;i+=4)if(pixels[i+3] && pixels[i+3]<255) {
        ++covered;assert(pixels[i]==255 && pixels[i+1]==255 && pixels[i+2]==255);
    }
    assert(covered==0);
    std::puts("PASS point sampling: no color averaging, no filtered alpha, persistent resources");
}
