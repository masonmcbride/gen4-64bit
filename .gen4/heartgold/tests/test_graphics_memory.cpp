/* The actual GX producer uses fixed shared arenas, not per-frame uploads. */
#include <nitro.h>
#include <simulator/g3_handler.h>
#include "../hardware_drivers/metal/graphics_memory.h"
#include <cassert>
#include <cstdio>
#include <cstring>
extern const u8 *G2Native_ComposeFrame();
static unsigned hblanks;
static void rewrite_texture() {
    assert(!HG_GraphicsGetMemoryStats().texture_borrowed);
    u16 blue=GX_RGB(0,0,31);std::memcpy(s_HW_LCDC_VRAM+0x80002,&blue,2);++hblanks;
}
static void frame(unsigned n) {
    const u16 color=n&1?GX_RGB(0,0,31):GX_RGB(31,0,0);
    std::memcpy(s_HW_LCDC_VRAM+0x80002,&color,2);
    G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
    G3_Color(GX_RGB(31,31,31));G3_TexCoord(0,0);G3_Begin(GX_BEGIN_TRIANGLES);
    G3_Vtx(-3072,-3072,0);G3_Vtx(3072,-3072,0);G3_Vtx(0,3072,0);G3_End();
    G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);G3Native_RenderFrame();
}
static int cold_start(bool populated) {
    // The game starts through SDK initialization, without the test-only
    // G3Native_Reset helper. Exercise each first-frame shape in a fresh process.
    G3X_Init();
    G3_MtxMode(GX_MTXMODE_PROJECTION);G3_Identity();
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);G3_Identity();
    const auto submit=[&] {
        if(populated) {
            G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
            G3_Color(GX_RGB(31,0,0));G3_Begin(GX_BEGIN_TRIANGLES);
            G3_Vtx(-3072,-3072,0);G3_Vtx(3072,-3072,0);G3_Vtx(0,3072,0);G3_End();
        }
        G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);G3Native_RenderFrame();
    };
    submit();
    submit();
    auto before=HG_GraphicsGetMemoryStats();
    for(unsigned i=0;i<8;++i)submit();
    assert(HG_GraphicsFinishReads());
    auto after=HG_GraphicsGetMemoryStats();
    assert(after.arenas==4 && before.arenas==after.arenas);
    // Both double-buffered arenas have been visited after two frames.
    assert(before.buffers==after.buffers && before.textures==after.textures && before.shared_views==after.shared_views);
    assert(!after.vertex_copy_bytes && !after.draw_copy_bytes && !after.vram_copy_bytes);
    assert(after.shared_submissions==10);
    static u8 image[256*192*4];assert(HG_G3Readback(image,1024));
    const u8 *pixel=image+(96*256+128)*4;
    assert(pixel[0]==(populated?255:0) && pixel[1]==0 && pixel[2]==0);
    std::puts(populated?"PASS SDK cold startup with geometry":"PASS SDK cold startup with an empty frame");
    return 0;
}
int main(int argc,char **argv) {
    if(argc==2)return cold_start(std::strcmp(argv[1],"geometry")==0);
    G3Native_Reset();
    auto cpu=HG_GraphicsGetMemoryStats();
    assert(cpu.arenas==4 && cpu.buffers==0 && cpu.textures==0);
    G3_MtxMode(GX_MTXMODE_PROJECTION);G3_Identity();
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);G3_Identity();
    s_reg_G3X_CLEAR_COLOR=0;s_reg_G3X_CLEAR_DEPTH=32767;s_reg_G3X_DISP3DCNT=1;
    s_reg_GX_VRAMCNT_A=s_reg_GX_VRAMCNT_E=0x83;
    std::memset(s_HW_LCDC_VRAM,1,64);
    G3_TexImageParam(GX_TEXFMT_PLTT256,GX_TEXGEN_NONE,GX_TEXSIZE_S8,GX_TEXSIZE_T8,
        GX_TEXREPEAT_NONE,GX_TEXFLIP_NONE,GX_TEXPLTTCOLOR0_USE,0);
    s_reg_GX_POWCNT=1<<15;s_reg_GX_DISPCNT=(1<<16)|(1<<8)|8;
    s_reg_GXS_DB_DISPCNT=(1<<16)|(1<<8);s_reg_G2S_DB_BG0CNT=4;
    std::memset(s_HW_DB_BG_VRAM,0,0x8000);std::memset(s_HW_DB_BG_VRAM+0x4000,0x11,32);
    ((u16 *)s_HW_DB_BG_PLTT)[1]=GX_RGB(0,31,0);
    const u8 *address=nullptr;
    for(unsigned i=0;i<8;++i){frame(i);address=G2Native_ComposeFrame();}
    auto before=HG_GraphicsGetMemoryStats();
    for(unsigned i=0;i<64;++i) {
        frame(i);const u8 *pixels=G2Native_ComposeFrame();assert(pixels==address);
        const u8 *top=pixels+(96*256+128)*4,*bottom=pixels+(288*256+128)*4;
        assert(top[(i&1)?2:0]==255 && top[1]==0);
        assert(bottom[1]==255 && bottom[0]==0 && bottom[2]==0);
    }
    auto after=HG_GraphicsGetMemoryStats();
    assert(after.arenas==4 && before.arenas==after.arenas);
    assert(before.buffers==after.buffers && before.textures==after.textures && before.shared_views==after.shared_views);
    assert(after.shared_submissions==before.shared_submissions+64);
    assert(!after.vertex_copy_bytes && !after.draw_copy_bytes && !after.vram_copy_bytes);
    assert(!after.scanline_copy_bytes && !after.output_copy_bytes);
    // Read-only CPU decoding may overlap 3D, but an IRQ callback can rewrite
    // VRAM only after the GPU borrow has explicitly been relinquished.
    frame(0);assert(HG_GraphicsGetMemoryStats().texture_borrowed);
    OS_SetIrqFunction(OS_IE_H_BLANK,rewrite_texture);OS_EnableIrqMask(OS_IE_H_BLANK);s_reg_GX_DISPSTAT|=16;
    const u8 *fenced=G2Native_ComposeFrame();
    assert(hblanks==192 && fenced[(96*256+128)*4]==255);
    assert(!HG_GraphicsGetMemoryStats().texture_borrowed);
    OS_DisableIrqMask(OS_IE_H_BLANK);
    G3Native_Reset();assert(HG_GraphicsGetMemoryStats().arenas==4);
    printf("PASS 64 native GX frames: %llu buffers, %llu textures, %llu shared views, four persistent arenas, zero data uploads/readback copies\n",after.buffers,after.textures,after.shared_views);
}
