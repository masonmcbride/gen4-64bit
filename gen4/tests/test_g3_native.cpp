/* SPDX-License-Identifier: MIT */
/* DS raster rules exercised through native GPU rendering and readback. */
#include <nitro.h>
#include <ntr_host.h>
#include <simulator/g3_native_math.h>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>
#ifdef _WIN32
#include "graphics_memory.h"
#else
#include <simulator/g3_handler.h>
#include <simulator/sim.h>
#endif

namespace {
void check_model_matrices() {
    // The starter turntable reuses stack matrices. Each constructor must
    // define the complete transform, including the translation row.
    MtxFx43 matrix;
    constexpr fx32 one = FX32_ONE;
    const fx32 scale[] = {one,0,0, 0,2*one,0, 0,0,3*one, 0,0,0};
    const fx32 rot_x[] = {one,0,0, 0,0,one, 0,-one,0, 0,0,0};
    const fx32 rot_y[] = {0,0,-one, 0,one,0, one,0,0, 0,0,0};
    const fx32 rot_z[] = {0,one,0, -one,0,0, 0,0,one, 0,0,0};
    std::memset(&matrix, 0x5a, sizeof(matrix));
    MTX_Scale43(&matrix, one, 2*one, 3*one);
    assert(!std::memcmp(matrix.a, scale, sizeof(scale)));
    std::memset(&matrix, 0x5a, sizeof(matrix));
    MTX_RotX43(&matrix, one, 0);
    assert(!std::memcmp(matrix.a, rot_x, sizeof(rot_x)));
    std::memset(&matrix, 0x5a, sizeof(matrix));
    MTX_RotY43(&matrix, one, 0);
    assert(!std::memcmp(matrix.a, rot_y, sizeof(rot_y)));
    std::memset(&matrix, 0x5a, sizeof(matrix));
    MTX_RotZ43(&matrix, one, 0);
    assert(!std::memcmp(matrix.a, rot_z, sizeof(rot_z)));
}

void set_edges(const GXRgb *colors) {
#ifdef _WIN32
    // This renderer test drives the four packed registers directly. The
    // Windows game build checks the full SDK's register-write integration.
    s_reg_G3X_EDGE_COLOR_0=colors[0]|(uint32_t(colors[1])<<16);
    s_reg_G3X_EDGE_COLOR_1=colors[2]|(uint32_t(colors[3])<<16);
    s_reg_G3X_EDGE_COLOR_2=colors[4]|(uint32_t(colors[5])<<16);
    s_reg_G3X_EDGE_COLOR_3=colors[6]|(uint32_t(colors[7])<<16);
#else
    G3X_SetEdgeColorTable(colors);
#endif
}
uint8_t pixels[256*192*4];
void read_frame() { assert(HG_G3Readback(pixels, 256*4)); }
const uint8_t *center(){return pixels+(96*256+128)*4;}
struct Scene {
    std::vector<G3NativeVertex> vertices;
    std::vector<HG_G3Draw> draws;
    HG_G3Registers regs={};
    Scene() {
        regs.clear_color=31u<<16;regs.clear_depth=32767;
        s_reg_G3X_DISP3DCNT=0;
    }
    void triangle(int z,u16 color,unsigned alpha=31,unsigned id=0,
                  unsigned flags=0,unsigned texture=0,unsigned control=8,int w=16384) {
        HG_G3Draw d={(u32)vertices.size(),3,(alpha<<16)|(id<<24)|flags,
                     texture,0,0xbfff0000,control,0};
        const int xy[3][2]={{-3,-3},{3,-3},{0,3}};
        for(auto &p:xy) {
            G3NativeVertex v={};v.position[0]=p[0]*w/4;v.position[1]=p[1]*w/4;
            v.position[2]=z;v.position[3]=w;
            for(unsigned c=0;c<3;++c)v.color[c]=(color>>(c*5))&31;
            v.color[3]=alpha;vertices.push_back(v);
        }
        draws.push_back(d);
    }
    void render() {
        assert(HG_G3Submit(vertices.data(),vertices.size(),draws.data(),draws.size(),
                           s_HW_LCDC_VRAM,sizeof s_HW_LCDC_VRAM,&regs));
        read_frame();
    }
};
#ifndef _WIN32
static unsigned vblank_count;
static void vblank_callback(){++vblank_count;}
static void init()
{
    G3Native_Reset();G3_MtxMode(GX_MTXMODE_PROJECTION);G3_Identity();
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);G3_Identity();
    G3_MtxMode(GX_MTXMODE_TEXTURE);G3_Identity();
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);
    s_reg_G3X_DISP3DCNT=0;s_reg_G3X_ALPHA_TEST_REF=0;s_reg_G3X_FOG_OFFSET=0;
    s_reg_G3X_CLEAR_DEPTH=32767;s_reg_G3X_CLEAR_COLOR=31u<<16;
}
static void triangle()
{
    G3_Begin(GX_BEGIN_TRIANGLES);
    G3_Vtx(-3072,-3072,0);G3_Vtx(3072,-3072,0);G3_Vtx(0,3072,0);
    G3_End();
}
static void frame()
{
    uint64_t before=HG_G3SubmittedFrames();
    G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);
    assert(HG_G3SubmittedFrames()==before); // handlers do not submit
    G3Native_RenderFrame();assert(HG_G3SubmittedFrames()==before+1);
    read_frame();
}
static void command_checks()
{
    // CPU send has a fixed destination, unlike CPU copy.
    u32 sendWords[3]={11,22,33},ports[5]={91,92,93,94,95};
    MIi_CpuSend32(sendWords,ports+1,sizeof sendWords);
    assert(ports[0]==91&&ports[1]==33&&ports[2]==93&&ports[3]==94&&ports[4]==95);
    // Packed opcodes and matrix parameters retain state across transfer chunks.
    init();s_reg_GX_DISPCNT=0x10108;s_reg_GX_MASTER_BRIGHT=0;
    G3Native_FifoWrite(0x1c10); // MTX_MODE then TRANSLATE
    u32 mode=GX_MTXMODE_POSITION_VECTOR,translation[3]={4096,8192,12288};
    MIi_CpuSend32(&mode,&reg_G3X_GXFIFO,4);
    MIi_CpuSend32(translation,&reg_G3X_GXFIFO,4);
    MIi_CpuSend32(translation+1,&reg_G3X_GXFIFO,8);
    G3_PositionTest(0,0,0);
    assert(s_reg_G3X_POS_RESULT_X==4096&&s_reg_G3X_POS_RESULT_Y==8192&&s_reg_G3X_POS_RESULT_Z==12288);
    assert(s_reg_GX_DISPCNT==0x10108&&s_reg_GX_MASTER_BRIGHT==0);
    G3Native_FifoWrite(0x10);G3X_ClearFifo(); // flush pending parameters with original zero writes
    G3Native_FifoWrite(0x15);
    assert(s_reg_GX_DISPCNT==0x10108);
    init();
    G3_Scale(8192,12288,16384);
    MtxFx33 direction;assert(G3X_GetVectorMtx(&direction)==0);
    assert(direction._00==4096&&direction._11==4096&&direction._22==4096);
    G3_PushMtx();G3_Translate(4096,8192,12288);G3_PopMtx(1);
    G3_PositionTest(4096,4096,4096);
    assert((int32_t)s_reg_G3X_POS_RESULT_X==8192);
    assert((int32_t)s_reg_G3X_POS_RESULT_Y==12288);
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);G3_Identity();
    G3_PolygonAttr(GX_LIGHTMASK_NONE,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
    G3_Color(GX_RGB(31,0,0));triangle();frame();
    assert(center()[0]>=245&&center()[1]==0&&center()[2]==0);
    // Reuse all three in-flight resource slots without any readback.
    uint64_t before=HG_G3SubmittedFrames();
    for(unsigned i=0;i<8;++i){triangle();G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);G3Native_RenderFrame();}
    assert(HG_G3SubmittedFrames()==before+8);read_frame();assert(center()[0]>=245);

    // HG_DEPTH_REGRESSION: near polygons must occlude farther
    // polygons independently of submission order.
    for (unsigned order = 0; order < 2; ++order) {
        init();
        G3_PolygonAttr(0, GX_POLYGONMODE_MODULATE,
                       GX_CULL_NONE, 0, 31, 0);
        for (unsigned i = 0; i < 2; ++i) {
            bool near = ((i ^ order) == 0);
            s16 z = near ? -1024 : 1024;
            G3_Color(near ? GX_RGB(31,0,0) : GX_RGB(0,31,0));
            G3_Begin(GX_BEGIN_TRIANGLES);
            G3_Vtx(-3072,-3072,z);
            G3_Vtx(3072,-3072,z);
            G3_Vtx(0,3072,z);
            G3_End();
        }
        frame();
        assert(center()[0]>=245 && center()[1]==0);
    }

    // Clipping at an exact screen boundary must not cull a visible surface.
    init();G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_BACK,0,31,0);
    G3_Color(GX_RGB(31,0,0));G3_Begin(GX_BEGIN_TRIANGLES);
    G3_Vtx(-8192,0,0);G3_Vtx(-4096,0,0);G3_Vtx(0,4096,0);G3_End();frame();
    unsigned clipped_pixels=0;
    for(unsigned i=0;i<256*192;++i)clipped_pixels+=pixels[i*4]>245;
    assert(clipped_pixels>100);
    // A collinear leading edge does not determine a convex quad's surface.
    init();G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_BACK,0,31,0);
    G3_Color(GX_RGB(31,0,0));G3_Begin(GX_BEGIN_QUADS);
    G3_Vtx(-3072,-2048,0);G3_Vtx(0,-2048,0);G3_Vtx(3072,-2048,0);G3_Vtx(0,3072,0);
    G3_End();frame();assert(center()[0]>245);

    // Explicit stream-index tie-breaking preserves translucent draw order
    // without stable_sort's per-frame temporary allocation.
    for(unsigned order=0;order<2;++order) {
        init();s_reg_G3X_DISP3DCNT=8;s_reg_G3X_CLEAR_COLOR=0;
        for(unsigned i=0;i<2;++i) {
            bool red=(i^order)==0;
            G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,i,16,0);
            G3_Color(red?GX_RGB(31,0,0):GX_RGB(0,0,31));triangle();
        }
        frame();assert((center()[2]>center()[0])==(order==0));
    }

    // Equal-depth polygons with identical geometry.
    init();
    G3_PolygonAttr(0, GX_POLYGONMODE_MODULATE,
                   GX_CULL_NONE, 0, 31, 0);
    G3_Color(GX_RGB(31,0,0));
    triangle();
    G3_PolygonAttr(0, GX_POLYGONMODE_MODULATE,
                   GX_CULL_NONE, 0, 31, 1<<14);
    G3_Color(GX_RGB(0,31,0));
    triangle();
    frame();
    assert(center()[0]==0 && center()[1]>=245);

    // Packed commands: POP takes one WORD, XY one WORD, VTX16 two WORDS.
    const u32 commands[]={
        0x15101211, 0, GX_MTXMODE_POSITION_VECTOR,
        0x204029, 0x001f00c0, GX_BEGIN_TRIANGLES, GX_RGB(0,31,0),
        0x232523, (u32)(u16)-3072|((u32)(u16)-3072<<16),0,
                     (u32)(u16)3072|((u32)(u16)-3072<<16),
                     (u32)(u16)0|((u32)(u16)3072<<16),0,
        0x41};
    assert(G3Native_CommandList(commands,sizeof(commands)));
    frame();assert(center()[0]==0&&center()[1]>=245);
    assert(!G3Native_CommandList(commands,sizeof(commands)-1));
    const u32 invalid[]={0x15ff};
    G3_Translate(4096,0,0);assert(!G3Native_CommandList(invalid,sizeof(invalid)));
    G3_PositionTest(0,0,0);assert(s_reg_G3X_POS_RESULT_X==4096); // no partial IDENTITY
    // Direct texture data in VRAM-A and banked palette in VRAM-E.
    init();s_reg_G3X_DISP3DCNT=1;s_reg_GX_VRAMCNT_A=0x83;s_reg_GX_VRAMCNT_E=0x83;
    std::memset(s_HW_LCDC_VRAM,1,64);
    const u16 blue=GX_RGB(0,0,31);std::memcpy(s_HW_LCDC_VRAM+0x80002,&blue,2);
    G3_TexImageParam(GX_TEXFMT_PLTT256,GX_TEXGEN_NONE,GX_TEXSIZE_S8,GX_TEXSIZE_T8,GX_TEXREPEAT_NONE,GX_TEXFLIP_NONE,GX_TEXPLTTCOLOR0_USE,0);
    G3_Color(GX_RGB(31,31,31));G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
    G3_TexCoord(0,0);triangle();frame();assert(center()[2]>=245&&center()[0]==0);
    // All seven DS texture encodings, including compressed blocks and banked descriptors.
    for(unsigned format=1;format<=7;++format) {
        init();s_reg_G3X_DISP3DCNT=1;
        s_reg_GX_VRAMCNT_A=0x83;s_reg_GX_VRAMCNT_B=0x8b;s_reg_GX_VRAMCNT_E=0x83;
        std::memset(s_HW_LCDC_VRAM,0,sizeof(s_HW_LCDC_VRAM));
        const unsigned patterns[]={0,0xe1,0x55,0x11,1,0x55,0xf9,0};
        std::memset(s_HW_LCDC_VRAM,patterns[format],64);
        std::memcpy(s_HW_LCDC_VRAM+0x80002,&blue,2);
        if(format==7) { u16 direct=blue|0x8000;for(unsigned i=0;i<64;++i)std::memcpy(s_HW_LCDC_VRAM+i*2,&direct,2); }
        G3_TexImageParam((GXTexFmt)format,GX_TEXGEN_NONE,GX_TEXSIZE_S8,GX_TEXSIZE_T8,GX_TEXREPEAT_NONE,GX_TEXFLIP_NONE,GX_TEXPLTTCOLOR0_USE,0);
        G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);G3_Color(GX_RGB(31,31,31));
        G3_TexCoord(0,0);triangle();frame();assert(center()[2]>=245&&center()[0]==0&&center()[3]>=245);
    }
    // Fog and alpha-test consume the original SDK's contiguous MMIO tables.
    init();u32 fog[8];for(auto &word:fog)word=0x7f7f7f7f;G3X_SetFogTable(fog);
    s_reg_G3X_FOG_COLOR=GX_RGB(0,0,31)|(31u<<16);s_reg_G3X_DISP3DCNT=0x80;
    G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,1<<15);G3_Color(GX_RGB(31,0,0));
    triangle();frame();assert(center()[2]>=245&&center()[0]==0);
    init();s_reg_G3X_DISP3DCNT=4;s_reg_G3X_ALPHA_TEST_REF=31;
    G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);G3_Color(GX_RGB(31,0,0));
    triangle();frame();assert(center()[0]==0);
    // Original command-processor assembly for quads and both strip modes.
    for(unsigned primitive=1;primitive<=3;++primitive) {
        init();G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);G3_Color(GX_RGB(31,0,0));
        G3_Begin((GXBegin)primitive);
        G3_Vtx(-3072,-3072,0);G3_Vtx(3072,-3072,0);
        if(primitive==GX_BEGIN_QUADS){G3_Vtx(3072,3072,0);G3_Vtx(-3072,3072,0);}
        else {G3_Vtx(-3072,3072,0);G3_Vtx(3072,3072,0);}
        G3_End();frame();assert(center()[0]>=245);
        assert(s_reg_G3X_LISTRAM_COUNT==(primitive==GX_BEGIN_TRIANGLE_STRIP?2:1));
        assert(s_reg_G3X_VTXRAM_COUNT==4);
    }
    init();G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,0,0);G3_Color(GX_RGB(31,0,0));
    G3_Begin(GX_BEGIN_QUADS);G3_Vtx(-3072,-3072,0);G3_Vtx(3072,-3072,0);G3_Vtx(3072,3072,0);G3_Vtx(-3072,3072,0);G3_End();
    frame();assert(center()[0]==0); // no triangulation diagonal in a wireframe quad
    unsigned outline=0;for(unsigned i=0;i<256*192;++i)if(pixels[i*4])++outline;assert(outline>100);
    // SWAP seals one polygon bank. Later commands belong to the following frame.
    init();G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
    G3_Color(GX_RGB(31,0,0));triangle();G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);
    G3_Color(GX_RGB(0,31,0));triangle();G3Native_RenderFrame();read_frame();
    assert(center()[0]>=245&&center()[1]==0);frame();assert(center()[1]>=245&&center()[0]==0);
    // Signed ten-bit normal/light vectors and original immediate dispatch.
    init();G3_PolygonAttr(GX_LIGHTMASK_0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);
    G3_Begin(GX_BEGIN_TRIANGLES);
    G3_LightVector(GX_LIGHTID_0,0,0,-4096);G3_LightColor(GX_LIGHTID_0,GX_RGB(31,31,31));
    G3_MaterialColorDiffAmb(GX_RGB(31,0,0),0,FALSE);G3_MaterialColorSpecEmi(0,0,FALSE);
    G3_Normal(0,0,4088);assert(s_g3CurColor[0]==29&&s_g3CurColor[1]==0);G3_End();
    // Native VBlank calls the real registered SDK interrupt and updates state.
    OS_SetIrqFunction(OS_IE_V_BLANK,vblank_callback);
    OS_EnableIrqMask(OS_IE_V_BLANK);
    OS_EnableIrq();
    s_reg_GX_DISPSTAT|=8;
    u32 old_count=*(u32 *)HW_VBLANK_COUNT_BUF;
    SIM_PreRenderVBlank();assert(s_reg_GX_VCOUNT==192);
    SIM_Render(nullptr);SIM_PostRenderVBlank();
    assert(vblank_count==1&&s_reg_GX_VCOUNT==0);
    assert(*(u32 *)HW_VBLANK_COUNT_BUF==old_count+1);
    puts("original immediate + packed GX commands executed on Metal; matrix state, textured triangle, frame batching passed");
}
#endif
}

int main(int argc, char **argv) {
#ifndef _WIN32
    if (argc == 1) {
        command_checks();
        return 0;
    }
    if (argc != 2 || std::strcmp(argv[1], "raster")) return 2;
#else
    if (argc != 1) return 2;
#endif
    check_model_matrices();
    // Intersecting surfaces can exchange depth ownership inside a polygon.
    // Those interior pixels are not polygon edges and must not gain outlines.
    {
        Scene s;s_reg_G3X_DISP3DCNT=32;
        GXRgb edges[8];for(auto &edge:edges)edge=GX_RGB(0,0,31);set_edges(edges);
        s.triangle(0,GX_RGB(31,0,0),31,8);
        s.vertices[0].position[2]=-4096;s.vertices[1].position[2]=4096;
        s.triangle(0,GX_RGB(0,31,0),31,16);s.render();
        for(unsigned y=80;y<128;++y)for(unsigned x=96;x<160;++x)
            if(pixels[(y*256+x)*4+2]) {
                std::fprintf(stderr,"False interior outline at %u,%u\n",x,y);return 1;
            }
    }
    // A constant DS depth is exact even when homogeneous W changes. A
    // normalized clip-Z round trip must not move it across a strict tie.
    for(int w:{16384,65536,2835133,2535136,2491840,2708320,2426735,8000001,16000003})
    for(int quotient:{0,8192,12948,16380,-8192}) {
        int magnitude=std::abs(quotient);
        int z=int((int64_t(magnitude)*w+16383)/16384)*(quotient<0?-1:1);
        int depth=int((int64_t(z)*16384/w+16383)*512);
        Scene s;s.regs.clear_depth=unsigned(depth)>>9;
        s.regs.clear_color=GX_RGB(0,0,31)|(31u<<16);
        s.triangle(z,GX_RGB(31,0,0),31,1,0,0,0,w);s.render();
        for(unsigned x:{120u,128u,136u}) {
            const uint8_t *p=pixels+(112*256+x)*4;
            if(p[0]!=0 || p[1]!=0 || p[2]!=255) {
                std::fprintf(stderr,"Constant depth tie changed: W=%d quotient=%d depth=%d x=%u RGB=%u,%u,%u\n",w,quotient,depth,x,p[0],p[1],p[2]);
                return 1;
            }
        }
    }
    // A short terrain edge meets a longer projected edge at a T-junction.
    // These coordinates reproduce a real field seam: rounding each endpoint
    // independently exposed a column of clear pixels at x=136, y=156..168.
    // Match hardware triangle coverage without discarding subpixel geometry.
    for(bool edges:{false,true}) {
        Scene s;s.regs.clear_color=GX_RGB(0,0,31)|(31u<<16);
        s_reg_G3X_DISP3DCNT=edges?32:0;
        const int positions[12][3]={
            {-173024,-1559518,2535136},{-173024,-1905888,2491840},{173024,-1905888,2491840},
            {-173024,-1559518,2535136},{173024,-1905888,2491840},{173024,-1559518,2535136},
            {173024,-2426735,2426735},{519072,-2426735,2426735},{519072,-174038,2708320},
            {173024,-2426735,2426735},{519072,-174038,2708320},{173024,-174038,2708320}
        };
        for(unsigned i=0;i<12;++i) {
            G3NativeVertex v={};v.position[0]=positions[i][0];v.position[1]=positions[i][1];v.position[3]=positions[i][2];
            v.color[i<6?0:1]=31;v.color[3]=31;s.vertices.push_back(v);
        }
        for(unsigned i=0;i<2;++i)s.draws.push_back({i*6,6,(31u<<16)|(8u<<24),0,0,0xbfff0000,0,0});
        s.render();
        // Keep clear of this deliberately cropped fixture's outer boundary,
        // which legitimately receives an outline when edge marking is on.
        for(unsigned y=157;y<=167;++y) {
            const uint8_t *p=pixels+(y*256+136)*4;
            assert(p[0]==255 && p[1]==0 && p[2]==0);
        }
    }
    // The bitmap rear plane comes from texture slots 2/3 and wraps at 256.
    {
        Scene s;s_reg_G3X_DISP3DCNT=1<<14;G3X_SetClearImageOffset(255,250);
        s.regs.banks[2]=0x93;s.regs.banks[3]=0x9b;
        for(unsigned y=0;y<256;++y)for(unsigned x=0;x<256;++x) {
            u16 color=GX_RGB(x&31,y&31,31)|(((x^y)&1)?0x8000:0),depth=32767;
            std::memcpy(s_HW_LCDC_VRAM+0x40000+(y*256+x)*2,&color,2);
            std::memcpy(s_HW_LCDC_VRAM+0x60000+(y*256+x)*2,&depth,2);
        }
        s.render();
        for(unsigned y: {0u,7u,191u})for(unsigned x: {0u,1u,255u}) {
            unsigned sx=(x+255)&255,sy=(y+250)&255;
            const uint8_t *pixel=pixels+(y*256+x)*4;
            unsigned r=(sx&31)?(sx&31)*2+1:0,g=(sy&31)?(sy&31)*2+1:0;
            assert(std::abs(int(pixel[0])-int((r*255+31)/63))<=1);
            assert(std::abs(int(pixel[1])-int((g*255+31)/63))<=1);
            assert(pixel[2]==255 && pixel[3]==(((sx^sy)&1)?255:0));
        }
        G3X_SetClearImageOffset(0,0);
    }
    // Per-pixel rear depth must occlude geometry independently of its color.
    {
        Scene s;s_reg_G3X_DISP3DCNT=1<<14;s.regs.banks[2]=0x93;s.regs.banks[3]=0x9b;
        for(unsigned y=0;y<256;++y)for(unsigned x=0;x<256;++x) {
            u16 color=GX_RGB(0,0,31)|0x8000,depth=x<128?0:32767;
            std::memcpy(s_HW_LCDC_VRAM+0x40000+(y*256+x)*2,&color,2);
            std::memcpy(s_HW_LCDC_VRAM+0x60000+(y*256+x)*2,&depth,2);
        }
        s.triangle(0,GX_RGB(31,0,0));s.render();
        assert(pixels[(96*256+96)*4+2]==255);
        assert(pixels[(96*256+160)*4]==255);
    }
    // W-buffer depth comes from reciprocal interpolation, not linear Z.
    for(unsigned order=0;order<2;++order) {
        Scene s;
        for(unsigned i=0;i<2;++i) {
            bool near=(i^order)==0;
            s.triangle(0,near?GX_RGB(31,0,0):GX_RGB(0,31,0),31,i,0,0,8,near?4096:8192);
            s.draws.back().wbuffer=1;
        }
        s.render();assert(center()[0]==255 && center()[1]==0);
    }
    {
        Scene s;s.triangle(0,GX_RGB(31,0,0),31,1,0,0,8,4096);s.draws.back().wbuffer=1;
        // Preserve screen-space positions while increasing one vertex's W.
        s.vertices[1].position[0]*=4;s.vertices[1].position[1]*=4;s.vertices[1].position[3]*=4;
        s.triangle(0,GX_RGB(0,31,0),31,2,0,0,8,6000);s.draws.back().wbuffer=1;
        s.render();assert(center()[0]==255 && center()[1]==0);
    }
    // Depth-equal has a +/-0x200 tolerance in the DS 24-bit depth buffer.
    for(int delta: {1,2,-1,-2}) {
        Scene s;s.triangle(0,GX_RGB(31,0,0));
        s.triangle(delta,GX_RGB(0,31,0),31,0,1<<14);s.render();
        assert((center()[1]>245)==(std::abs(delta)==1));
        assert((center()[0]>245)==(std::abs(delta)==2));
    }
    // Rear-plane depths below 0x7fff do not get the extra 0x1ff bias.
    for(unsigned clear: {0u,1u}) {
        Scene s;s.regs.clear_depth=clear;s.triangle(-16384,GX_RGB(31,0,0));s.render();
        assert((center()[0]>245)==(clear==1));
    }
    // Compressed texture descriptors for slots 0 and 2 BOTH live in slot 1.
    // Exercise both ends of each bank, four compression modes, all texel codes.
    const unsigned rgb[4][4][3]={
        {{31,0,0},{0,0,31},{0,31,0},{0,0,0}},
        {{31,0,0},{0,0,31},{15,0,15},{0,0,0}},
        {{31,0,0},{0,0,31},{0,31,0},{31,31,31}},
        {{31,0,0},{0,0,31},{19,0,11},{11,0,19}}
    };
    for(unsigned slot: {0u,2u})for(unsigned offset: {0x20u,0x1fff0u})
    for(unsigned mode=0;mode<4;++mode)for(unsigned code=0;code<4;++code) {
        Scene s;s.regs.banks[0]=0x83;s.regs.banks[1]=0x8b;
        s.regs.banks[2]=0x93;s.regs.banks[3]=0x9b;s.regs.banks[4]=0x83;
        std::memset(s_HW_LCDC_VRAM,0,sizeof s_HW_LCDC_VRAM);
        unsigned base=slot*0x20000+offset;
        std::memset(s_HW_LCDC_VRAM+base,code*0x55,16);
        unsigned descriptor=0x20000+slot*0x8000+offset/2;
        for(unsigned i=0;i<4;++i) {
            u16 value=(mode<<14)|8;
            std::memcpy(s_HW_LCDC_VRAM+descriptor+i*2,&value,2);
        }
        const u16 palette[]={GX_RGB(31,0,0),GX_RGB(0,0,31),GX_RGB(0,31,0),GX_RGB(31,31,31)};
        std::memcpy(s_HW_LCDC_VRAM+0x80020,palette,sizeof palette);
        // The former wrong slot-3 descriptor reads palette index zero (black).
        s.triangle(0,GX_RGB(31,31,31),31,0,0,(5u<<26)|(base/8),1);
        s.render();
        for(unsigned c=0;c<3;++c) {
            unsigned v=rgb[mode][code][c],six=v?v*2+1:0;
            unsigned expected=(six*255+31)/63;
            assert(std::abs(int(center()[c])-int(expected))<=1);
        }
    }
    // Texture alpha controls depth writes even when polygon alpha is 31.
    for(unsigned ta: {0u,3u,7u}) {
        Scene s;s.regs.banks[0]=0x83;s.regs.banks[4]=0x83;
        std::memset(s_HW_LCDC_VRAM,0,sizeof s_HW_LCDC_VRAM);
        std::memset(s_HW_LCDC_VRAM,(ta<<5)|1,64);
        u16 white=GX_RGB(31,31,31);std::memcpy(s_HW_LCDC_VRAM+0x80002,&white,2);
        s.triangle(0,GX_RGB(31,0,0),31,1);
        s.triangle(-4096,GX_RGB(0,31,0),31,2,0,1u<<26,9);
        s.triangle(-2048,GX_RGB(0,0,31),31,3);s.render();
        assert(center()[ta==7?1:2]>245);
    }
    // Repeated translucent polygon IDs must not blend the same pixel twice.
    for(unsigned id: {7u,8u}) {
        Scene s;s.regs.clear_color|=7u<<24;
        s.triangle(-2048,GX_RGB(31,0,0),16,7);
        s.triangle(-4096,GX_RGB(0,0,31),16,id);s.render();
        assert(center()[0]>0);
        assert((center()[2]>0)==(id==8));
        assert(center()[3]==255); // DS blend keeps max(source,destination) alpha.
    }
    // Shadow mask: depth failure marks, ID zero never draws a black polygon;
    // shadows shade different-ID receivers only where a mask exists.
    for(unsigned receiver: {1u,2u})for(bool mask: {false,true}) {
        Scene s;s.triangle(0,GX_RGB(31,0,0),31,receiver);
        if(mask)s.triangle(4096,0,31,0,3<<4);
        s.triangle(-2048,0,16,2,3<<4);s.render();
        if(mask && receiver==1)assert(center()[0]>100 && center()[0]<130);
        else assert(center()[0]>245);
    }
    // Edge marking consumes the SDK's original edge table; interiors stay white.
    {
        Scene s;s_reg_G3X_DISP3DCNT=32;
        GXRgb edge[8];for(auto &c:edge)c=GX_RGB(0,0,31);
        set_edges(edge);
        s.triangle(0,GX_RGB(31,31,31),31,8);s.render();
        assert(center()[0]>245 && center()[1]>245);
        unsigned blue=0;
        for(unsigned i=0;i<256*192;++i)
            blue+=pixels[i*4]==0 && pixels[i*4+1]==0 && pixels[i*4+2]>245;
        assert(blue>100);
    }
    // An unfogged translucent foreground clears the underlying fog flag.
    {
        Scene s;s_reg_G3X_DISP3DCNT=128;
        for(auto &f:s.regs.fog)f=127;
        s.regs.fog_color=GX_RGB(0,0,31)|(31u<<16);
        s.triangle(0,GX_RGB(31,0,0),31,1,1<<15);
        s.triangle(-2048,GX_RGB(0,31,0),16,2);s.render();
        assert(center()[0]>0 && center()[1]>0 && center()[2]==0);
    }
#ifdef _WIN32
    // The game path sends shared GX arenas into G3, then uses G3 as BG0 in G2.
    {
        Scene s;
        s.triangle(0,GX_RGB(31,0,0));
        size_t vertexBytes=s.vertices.size()*sizeof(G3NativeVertex);
        size_t drawBytes=s.draws.size()*sizeof(HG_G3Draw);
        auto *vertices=static_cast<G3NativeVertex *>(HG_GraphicsAllocateArena(vertexBytes,HG_VERTEX_ARENA));
        auto *draws=static_cast<HG_G3Draw *>(HG_GraphicsAllocateArena(drawBytes,HG_DRAW_ARENA));
        auto *registers=HG_G3BeginSharedRegisters();
        assert(vertices && draws && registers);
        assert(!HG_G3Submit(nullptr,1,nullptr,0,s_HW_LCDC_VRAM,sizeof s_HW_LCDC_VRAM,&s.regs));
        assert(HG_GraphicsFinishReads());
        std::memcpy(vertices,s.vertices.data(),vertexBytes);
        std::memcpy(draws,s.draws.data(),drawBytes);
        *registers=s.regs;
        assert(HG_G3SubmitShared(vertices,s.vertices.size(),draws,s.draws.size(),
                                s_HW_LCDC_VRAM,sizeof s_HW_LCDC_VRAM,registers));
        assert(HG_GraphicsWaitArena(vertices) && HG_GraphicsFinishReads());
        static uint8_t empty[256*384*4];
        const uint8_t *layers[18];
        for(auto &layer:layers)layer=empty;
        auto *lines=HG_G2BeginFrame(layers);
        assert(lines);
        for(unsigned y=0;y<192;++y) {
            lines[y]={};
            lines[y].power=1<<15;
            lines[y].engine[0].display=(1<<16)|(1<<8)|8;
        }
        const uint8_t *rgba=HG_G2EndFrame(0);
        assert(rgba);
        const uint8_t *pixel=rgba+(96*256+128)*4;
        assert(pixel[0]==255 && pixel[1]==0 && pixel[2]==0 && pixel[3]==255);
        puts("Vulkan shared GX submission and G2 composition passed");
    }
#endif
    puts("DS raster: depth tolerance, clear depth, compressed banks, texel depth, polygon IDs, shadows, edges and final fog passed");
}
