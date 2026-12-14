/* Compare the batched GPU compositor against the pinned CPU implementation. */
#include <nitro.h>
#include <ntr_host.h>
#include <simulator/g3_handler.h>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>
#include <chrono>
#include <algorithm>
extern const u8 *G2Native_ComposeFrame();
extern const u8 *HG_G2ComposeReference();
static unsigned line;
static void hblank() {
    if(line==95)s_reg_G2_WIN0H=128;
    ++line;
}
static uint32_t seed=0x49abc012;
static uint32_t random32(){seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed;}
int main() {
    for(unsigned i=0;i<0x20000;++i){s_HW_BG_VRAM[i]=random32();s_HW_DB_BG_VRAM[i]=random32();}
    for(unsigned i=0;i<512;++i){s_HW_BG_PLTT[i]=random32();s_HW_DB_BG_PLTT[i]=random32();}
    std::vector<double> cpu_ms,gpu_ms;
    for(unsigned trial=0;trial<64;++trial) {
        s_reg_GX_POWCNT=(trial&1)?1<<15:0;
        s_reg_GX_DISPCNT=s_reg_GXS_DB_DISPCNT=(1<<16)|((trial%15+1)<<8);
        s_reg_G2_BG0CNT=4|((trial&3)<<0);s_reg_G2_BG1CNT=4|((trial+1)&3);
        s_reg_G2_BG2CNT=4|((trial+2)&3);s_reg_G2_BG3CNT=4|((trial+3)&3);
        s_reg_G2S_DB_BG0CNT=4|((trial+3)&3);s_reg_G2S_DB_BG1CNT=4|((trial+2)&3);
        s_reg_G2S_DB_BG2CNT=4|((trial+1)&3);s_reg_G2S_DB_BG3CNT=4|(trial&3);
        s_reg_G2_BLDCNT=s_reg_G2S_DB_BLDCNT=0x3f3f|((trial&3)<<6);
        s_reg_G2_BLDALPHA=s_reg_G2S_DB_BLDALPHA=(trial%17)|((16-trial%17)<<8);
        s_reg_G2_BLDY=s_reg_G2S_DB_BLDY=trial%17;
        s_reg_GX_MASTER_BRIGHT=s_reg_GXS_DB_MASTER_BRIGHT=((trial%3)<<14)|(trial%17);
        s_reg_G2_WIN0H=s_reg_G2S_DB_WIN0H=(trial&1)?0x20e0:0xe020;
        s_reg_G2_WIN0V=s_reg_G2S_DB_WIN0V=0x10a0;
        s_reg_G2_WIN1H=s_reg_G2S_DB_WIN1H=0x60b0;
        s_reg_G2_WIN1V=s_reg_G2S_DB_WIN1V=0x5080;
        s_reg_G2_WININ=s_reg_G2S_DB_WININ=random32()&0x3f3f;
        s_reg_G2_WINOUT=s_reg_G2S_DB_WINOUT=random32()&0x3f3f;
        if(trial&4){s_reg_GX_DISPCNT|=0x6000;s_reg_GXS_DB_DISPCNT|=0x6000;}
        if(trial&8){s_reg_G2_BG0CNT|=128;s_reg_G2S_DB_BG0CNT|=128;}
        if(trial==63)s_reg_GX_DISPCNT|=128; // Forced blank remains brightness-sensitive.
        auto start=std::chrono::steady_clock::now();
        const u8 *cpu=HG_G2ComposeReference();
        auto middle=std::chrono::steady_clock::now();
        std::vector<u8> expected(cpu,cpu+256*384*4);
        const u8 *gpu=G2Native_ComposeFrame();
        auto end=std::chrono::steady_clock::now();
        if(trial>=4){cpu_ms.push_back(std::chrono::duration<double,std::milli>(middle-start).count());gpu_ms.push_back(std::chrono::duration<double,std::milli>(end-middle).count());}
        for(unsigned i=0;i<expected.size();++i)if(expected[i]!=gpu[i]) {
            fprintf(stderr,"GPU/CPU compositor mismatch: trial %u pixel %u component %u expected %u got %u\n",trial,i/4,i%4,expected[i],gpu[i]);
            return 1;
        }
    }
    // HBlank changes take effect on the next row, not at GPU execution time.
    s_reg_GX_POWCNT=1<<15;s_reg_GX_MASTER_BRIGHT=s_reg_GXS_DB_MASTER_BRIGHT=0;
    s_reg_GX_DISPCNT=(1<<16)|(1<<8)|(1<<13);s_reg_GXS_DB_DISPCNT=(1<<16)|(1<<8);
    s_reg_G2_WININ=0x3f;s_reg_G2_WINOUT=0;s_reg_G2_WIN0V=192;
    s_reg_G2_BLDCNT=0;s_reg_G2_WIN0H=256;s_reg_G2_BG0CNT=4;
    line=0;OS_SetIrqFunction(OS_IE_H_BLANK,hblank);OS_EnableIrqMask(OS_IE_H_BLANK);s_reg_GX_DISPSTAT|=16;
    const u8 *cpu=HG_G2ComposeReference();std::vector<u8> expected(cpu,cpu+256*384*4);assert(line==192);
    line=0;s_reg_G2_WIN0H=256;
    const u8 *gpu=G2Native_ComposeFrame();assert(line==192);
    assert(!std::memcmp(expected.data(),gpu,expected.size()));
    // Original SDK sprite decoding plus normal, semitransparent, and direct
    // bitmap OBJ color effects. Compare full images, then check known colors.
    OS_DisableIrqMask(OS_IE_H_BLANK);s_reg_GX_DISPSTAT=0;
    s_reg_GX_POWCNT=1<<15;s_reg_GX_MASTER_BRIGHT=0;
    s_reg_G2_WININ=s_reg_G2_WINOUT=0x3f;s_reg_G2_BG0CNT=4;
    s_reg_G2_BG0OFS=0;s_reg_G2_BLDALPHA=8|(8<<8);s_reg_G2_BLDY=8;
    std::memset(s_HW_BG_VRAM,0,0x8000);std::memset(s_HW_BG_VRAM+0x4000,0x11,32);
    ((u16 *)s_HW_BG_PLTT)[0]=GX_RGB(0,0,31);((u16 *)s_HW_BG_PLTT)[1]=GX_RGB(31,0,0);
    ((u16 *)s_HW_OBJ_PLTT)[1]=GX_RGB(0,31,0);
    for(unsigned spriteMode: {0u,1u,3u})for(unsigned effect=0;effect<4;++effect) {
        auto *oam=reinterpret_cast<u16 *>(s_HW_OAM);
        for(unsigned i=0;i<128;++i){oam[i*4]=1<<9;oam[i*4+1]=0;oam[i*4+2]=0;}
        oam[0]=48|(spriteMode<<10);oam[1]=48|(2<<14);oam[2]=spriteMode==3?7<<12:0;
        if(spriteMode==3) {
            auto *tex=reinterpret_cast<u16 *>(s_HW_OBJ_VRAM);
            for(unsigned i=0;i<32*128;++i)tex[i]=GX_RGB(0,31,0)|0x8000;
        } else std::memset(s_HW_OBJ_VRAM,0x11,2048);
        s_reg_GX_DISPCNT=(1<<16)|(1<<8)|(1<<12)|16;
        s_reg_G2_BLDCNT=0x110|(effect<<6);
        const u8 *ref=HG_G2ComposeReference();std::vector<u8> image(ref,ref+256*384*4);
        const u8 *actual=G2Native_ComposeFrame();assert(!std::memcmp(image.data(),actual,image.size()));
        const u8 *pixel=actual+(56*256+56)*4;
        if(spriteMode!=0 || effect==1)assert(pixel[0]==127 && pixel[1]==127 && pixel[2]==0);
        else if(effect==2)assert(pixel[0]==127 && pixel[1]==255 && pixel[2]==127);
        else if(effect==3)assert(pixel[0]==0 && pixel[1]==127 && pixel[2]==0);
        else assert(pixel[0]==0 && pixel[1]==255 && pixel[2]==0);
    }
    // OBJ windows expose layers only inside the decoded sprite mask.
    auto *oam=reinterpret_cast<u16 *>(s_HW_OAM);oam[0]=48|(2<<10);oam[2]=0;
    std::memset(s_HW_OBJ_VRAM,0x11,2048);
    s_reg_GX_DISPCNT|=1<<15;s_reg_G2_WINOUT=0x3f00;s_reg_G2_BLDCNT=0;
    {
        const u8 *ref=HG_G2ComposeReference();std::vector<u8> image(ref,ref+256*384*4);
        const u8 *actual=G2Native_ComposeFrame();assert(!std::memcmp(image.data(),actual,image.size()));
        assert(actual[(56*256+56)*4]==255 && actual[(16*256+16)*4+2]==255);
    }
    // The second half of BG0's 512-pixel scroll domain is transparent.
    OS_DisableIrqMask(OS_IE_H_BLANK);s_reg_GX_DISPSTAT=0;
    G3Native_Reset();G3_MtxMode(GX_MTXMODE_PROJECTION);G3_Identity();
    G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);G3_Identity();
    s_reg_G3X_CLEAR_COLOR=0;s_reg_G3X_CLEAR_DEPTH=32767;s_reg_G3X_DISP3DCNT=0;
    G3_PolygonAttr(0,GX_POLYGONMODE_MODULATE,GX_CULL_NONE,0,31,0);G3_Color(GX_RGB(31,0,0));
    G3_Begin(GX_BEGIN_QUADS);G3_Vtx(-4096,-4096,0);G3_Vtx(4096,-4096,0);
    G3_Vtx(4096,4096,0);G3_Vtx(-4096,4096,0);G3_End();
    G3_SwapBuffers(GX_SORTMODE_MANUAL,GX_BUFFERMODE_Z);G3Native_RenderFrame();
    std::memset(s_HW_BG_VRAM,0,0x8000);std::memset(s_HW_BG_VRAM+0x4000,0x11,32);
    ((u16 *)s_HW_BG_PLTT)[1]=GX_RGB(0,0,31);
    s_reg_GX_DISPCNT=(1<<16)|(1<<8)|(1<<9)|8;
    s_reg_G2_BG0CNT=0;s_reg_G2_BG1CNT=5;s_reg_G2_BLDCNT=0;s_reg_G2_BG1OFS=0;
    for(unsigned scroll: {0u,32u,256u,480u,511u}) {
        s_reg_G2_BG0OFS=scroll;
        const u8 *ref=HG_G2ComposeReference();std::vector<u8> image(ref,ref+256*384*4);
        const u8 *actual=G2Native_ComposeFrame();assert(!std::memcmp(image.data(),actual,image.size()));
        for(unsigned x: {0u,31u,32u,223u,224u,255u}) {
            const u8 *pixel=actual+(96*256+x)*4;
            bool red=((x+scroll)&511)<256;
            assert(pixel[0]==(red?255:0) && pixel[2]==(red?0:255));
        }
    }

    // SPL-style translucent polygons over a contrasting 2D layer.
    {
        s_reg_GX_POWCNT=1<<15;
        s_reg_GX_DISPCNT=(1<<16)|(1<<8)|(1<<9)|8;
        s_reg_G2_BG0CNT=0;
        s_reg_G2_BG1CNT=5;
        s_reg_G2_BG0OFS=0;
        s_reg_G2_BG1OFS=0;
        s_reg_G2_BLDCNT=1<<9;
        s_reg_GX_MASTER_BRIGHT=0;

        unsigned failures=0;

        for(unsigned format: {0u,1u,6u})
        for(unsigned ta=0;ta<(format==1?8u:format==6?32u:1u);++ta)
        for(unsigned a: {1u,8u,16u,24u,31u}) {
            G3Native_Reset();

            G3_MtxMode(GX_MTXMODE_PROJECTION);
            G3_Identity();
            G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);
            G3_Identity();

            s_reg_G3X_CLEAR_COLOR=0;
            s_reg_G3X_CLEAR_DEPTH=32767;
            s_reg_G3X_DISP3DCNT=format?9:8;

            if(format) {
                s_reg_GX_VRAMCNT_A=0x83;
                s_reg_GX_VRAMCNT_E=0x83;

                unsigned texel=format==1
                    ? ((ta<<5)|1)
                    : ((ta<<3)|1);

                std::memset(s_HW_LCDC_VRAM,texel,64);

                u16 red=GX_RGB(31,0,0);
                std::memcpy(s_HW_LCDC_VRAM+0x80002,&red,2);

                G3_TexImageParam(
                    (GXTexFmt)format,
                    (GXTexGen)0,
                    (GXTexSizeS)0,
                    (GXTexSizeT)0,
                    (GXTexRepeat)0,
                    (GXTexFlip)0,
                    (GXTexPlttColor0)0,
                    0);

                G3_TexPlttBase(0,(GXTexFmt)format);
            }

            G3_Direct1(G3OP_POLYGON_ATTR,
                       (7u<<24)|(a<<16)|0xc0);

            G3_Direct1(G3OP_COLOR,
                format?GX_RGB(31,31,31):GX_RGB(31,0,0));

            G3_Begin(GX_BEGIN_QUADS);
            G3_Vtx(-4096,-4096,0);
            G3_Vtx(4096,-4096,0);
            G3_Vtx(4096,4096,0);
            G3_Vtx(-4096,4096,0);
            G3_End();

            G3_SwapBuffers(GX_SORTMODE_MANUAL,
                           GX_BUFFERMODE_Z);
            G3Native_RenderFrame();

            unsigned offset=(96*256+128)*4;

            const u8 *ref=HG_G2ComposeReference()+offset;
            unsigned cr=ref[0],cg=ref[1],cb=ref[2];

            const u8 *gpu=G2Native_ComposeFrame()+offset;

            unsigned texAlpha=format==1
                ? ((ta<<2)|(ta>>1))
                : format==6?ta:31;

            unsigned effective=((texAlpha+1)*(a+1)-1)/32;

            unsigned er=effective?255*(effective+1)/32:0;
            unsigned eb=effective?255*(31-effective)/32:255;

            printf("SPL_TEXTURE_ALPHA fmt=%u tex=%u effective=%u ",
                   format,ta,effective);

            printf(
                "SPL_ALPHA=%u "
                "EXPECTED=(%u,0,%u) "
                "CPU=(%u,%u,%u) "
                "GPU=(%u,%u,%u)\n",
                a,er,eb,cr,cg,cb,
                gpu[0],gpu[1],gpu[2]);

            auto near=[](int x,int y) {
                return x-y>=-1 && x-y<=1;
            };

            if(!near(gpu[0],er) ||
               gpu[1]!=0 ||
               !near(gpu[2],eb))
                ++failures;
        }

        if(failures) {
            fprintf(stderr,
                    "SPL transparency: %u failures\n",
                    failures);
            return 1;
        }
    }


    // Exercise the original SPL drawing command sequence:
    // texture matrix scaling, TEXCOORD, VTX_10 and spatial alpha.
    {
        G3Native_Reset();

        s_reg_GX_POWCNT=1<<15;
        s_reg_GX_DISPCNT=(1<<16)|(1<<8)|(1<<9)|8;
        s_reg_G2_BG0CNT=0;
        s_reg_G2_BG1CNT=5;
        s_reg_G2_BG0OFS=0;
        s_reg_G2_BG1OFS=0;
        s_reg_G2_BLDCNT=1<<9;
        s_reg_GX_MASTER_BRIGHT=0;

        s_reg_G3X_CLEAR_COLOR=0;
        s_reg_G3X_CLEAR_DEPTH=32767;
        s_reg_G3X_DISP3DCNT=9;

        s_reg_GX_VRAMCNT_A=0x83;
        s_reg_GX_VRAMCNT_E=0x83;

        const unsigned alphas[]={0,8,16,31};

        for(unsigned y=0;y<8;++y)
            for(unsigned x=0;x<8;++x) {
                unsigned a=alphas[(y/4)*2+x/4];
                s_HW_LCDC_VRAM[y*8+x]=(a<<3)|1;
            }

        u16 red=GX_RGB(31,0,0);
        std::memcpy(s_HW_LCDC_VRAM+0x80002,&red,2);

        G3_MtxMode(GX_MTXMODE_PROJECTION);
        G3_Identity();

        G3_MtxMode(GX_MTXMODE_POSITION_VECTOR);
        G3_Identity();

        G3_TexImageParam(
            (GXTexFmt)6,
            GX_TEXGEN_TEXCOORD,
            (GXTexSizeS)0,
            (GXTexSizeT)0,
            (GXTexRepeat)0,
            (GXTexFlip)0,
            (GXTexPlttColor0)0,
            0);

        G3_TexPlttBase(0,(GXTexFmt)6);

        // Same texture-matrix setup as spl_set_tex().
        G3_MtxMode(GX_MTXMODE_TEXTURE);
        G3_Identity();
        G3_Direct3(G3OP_MTX_SCALE,8*4096,8*4096,0);
        G3_MtxMode(GX_MTXMODE_POSITION);

        G3_Direct1(G3OP_POLYGON_ATTR,
                   (7u<<24)|(31u<<16)|0xc0);

        G3_Direct1(G3OP_COLOR,GX_RGB(31,31,31));

        auto vertex=[](int x,int y,unsigned s,unsigned t) {
            G3_Direct1(G3OP_TEXCOORD,s|(t<<16));

            unsigned packed=
                ((unsigned)x&1023) |
                (((unsigned)y&1023)<<10);

            G3_Direct1(G3OP_VTX_10,packed);
        };

        G3_Direct1(G3OP_BEGIN,GX_BEGIN_QUADS);

        vertex(-64, 64, 0, 0);
        vertex( 64, 64,16, 0);
        vertex( 64,-64,16,16);
        vertex(-64,-64, 0,16);

        G3_Direct0(G3OP_END);

        G3_SwapBuffers(GX_SORTMODE_MANUAL,
                       GX_BUFFERMODE_Z);
        G3Native_RenderFrame();

        const u8 *gpu=G2Native_ComposeFrame();
        unsigned failures=0;

        for(unsigned y=0;y<2;++y)
            for(unsigned x=0;x<2;++x) {
                unsigned a=alphas[y*2+x];

                unsigned px=64+x*128;
                unsigned py=48+y*96;

                const u8 *pixel=gpu+(py*256+px)*4;

                unsigned er=a?255*(a+1)/32:0;
                unsigned eb=a?255*(31-a)/32:255;

                printf(
                    "SPL_SPATIAL (%u,%u) alpha=%u "
                    "expected=(%u,0,%u) actual=(%u,%u,%u)\n",
                    px,py,a,er,eb,
                    pixel[0],pixel[1],pixel[2]);

                if(pixel[0]!=er ||
                   pixel[1]!=0 ||
                   pixel[2]!=eb)
                    ++failures;
            }

        if(failures) {
            fprintf(stderr,
                    "SPL spatial alpha: %u failures\n",
                    failures);
            return 1;
        }
    }

    std::sort(cpu_ms.begin(),cpu_ms.end());std::sort(gpu_ms.begin(),gpu_ms.end());
    printf("Offscreen median including tile decode: CPU %.3f ms, Metal %.3f ms (60 cases; no performance assertion)\n",cpu_ms[cpu_ms.size()/2],gpu_ms[gpu_ms.size()/2]);
    puts("Metal two-screen composition matches original CPU bytes: 64 register combinations, HBlank, OBJ effects/windows, and 3D scroll");
}
