/* Real Metal rays: shadow visibility, offscreen bounce, night colors, cutouts,
 * and hardware-visible native readback. No application window or save access. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <AppKit/AppKit.h>
#include "../../common/graphics/metal/lighting_capture.h"
#include "../../common/graphics/metal/graphics_memory.h"
#include "../../common/graphics/metal/g2_metal.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <vector>

alignas(16384) static uint8_t layersStorage[18][256*384*4],vram[0xa4000];
extern "C" { extern volatile uint16_t s_reg_G3X_DISP3DCNT; }
struct Image { std::vector<uint8_t> bgra,native; };
int main(int argc,char **argv) {
    @autoreleasepool {
        assert(HG_LightingEnabled());
        auto device=MTLCreateSystemDefaultDevice();assert(device&&device.supportsRaytracingFromRender);
        auto *desc=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
            width:512 height:768 mipmapped:NO];
        desc.storageMode=MTLStorageModeShared;desc.usage=MTLTextureUsageRenderTarget;
        auto target=[device newTextureWithDescriptor:desc];assert(target);
        auto *vertices=(G3NativeVertex *)HG_GraphicsAllocateArena(12*sizeof(G3NativeVertex),HG_VERTEX_ARENA);
        auto *draws=(HG_G3Draw *)HG_GraphicsAllocateArena(2*sizeof(HG_G3Draw),HG_DRAW_ARENA);
        assert(vertices&&draws);
        const uint8_t *layers[18];for(unsigned i=0;i<18;++i)layers[i]=layersStorage[i];
        G3NativeMatrix projection={};for(unsigned i=0;i<4;++i)projection.m[i][i]=4096;
        const int32_t floor[4][4]={{-3891,-3891,-2458,4096},{3891,-3891,-2458,4096},
                                 {3891,3891,-2458,4096},{-3891,3891,-2458,4096}};
        const int32_t roof[4][4]={{410,-1229,-819,4096},{1638,-1229,-819,4096},
                                {1638,1229,-819,4096},{410,1229,-819,4096}};
        // Edge-on green wall: absent from the camera raster but present before
        // clipping/culling, so it can reflect light into the visible floor.
        const int32_t wall[4][4]={{-3277,-3277,-2458,4096},{-3277,3277,-2458,4096},
                                {-3277,3277,-410,4096},{-3277,-3277,-410,4096}};
        int32_t uv[4][2]={};
        const unsigned corners[6]={0,1,2,0,2,3};
        constexpr uint32_t polygon=(31u<<16)|0xc0|1;
        s_reg_G3X_DISP3DCNT=0;
        auto render=[&](bool tagged,bool greenWall,bool night,bool lightsOn,bool cutout=false,
                        uint32_t groundTexture=0,uint32_t groundPalette=0,bool groundLit=true) {
            assert(HG_GraphicsWaitArena(vertices));assert(HG_GraphicsWaitArena(draws));
            HG_LightingReset();
            G3NativeLighting lighting={};
            lighting.direction[0][0]=lighting.direction[0][2]=-362;
            for(unsigned c=0;c<3;++c) {
                lighting.color[0][c]=lightsOn?(night?(c==0?1:c==1?2:6):31):0;
                lighting.diffuse[c]=24;lighting.ambient[c]=4;
            }
            int32_t colors[4][3];
            for(auto &color:colors)for(unsigned c=0;c<3;++c)
                color[c]=lightsOn?(night?(c==0?1:c==1?2:5):24):0;
            unsigned ids[2];
            uint32_t groundPolygon=groundLit?polygon:polygon&~15u;
            ids[0]=HG_LightingCapture(&projection,&lighting,floor,uv,colors,4,groundPolygon,
                groundTexture,groundPalette,groundTexture?1:0);
            // Fully transparent A3I5 texels must neither rasterize nor block rays.
            uint32_t texture=cutout?(1u<<26):0;
            ids[1]=HG_LightingCapture(&projection,&lighting,roof,uv,colors,4,polygon,texture,0,cutout?1:0);
            if(greenWall) {
                lighting.diffuse[0]=lighting.diffuse[2]=0;
                assert(HG_LightingCapture(&projection,&lighting,wall,uv,colors,4,polygon,0,0,0)==3);
            }
            HG_LightingSwap();
            std::memset(vertices,0,12*sizeof(*vertices));
            for(unsigned q=0;q<2;++q)for(unsigned i=0;i<6;++i) {
                auto &v=vertices[q*6+i];unsigned corner=corners[i];
                std::memcpy(v.position,q?roof[corner]:floor[corner],16);
                std::memcpy(v.texcoord,uv[corner],8);
                for(unsigned c=0;c<3;++c)v.color[c]=colors[corner][c];v.color[3]=31;
                v.reserved[0]=7;v.reserved[1]=tagged?ids[q]:0;
            }
            draws[0]={0,6,groundPolygon,groundTexture,groundPalette,0xbfff0000,groundTexture?1u:0u,0};
            draws[1]={6,6,polygon|(1u<<24),texture,0,0xbfff0000,cutout?1u:0u,0};
            auto *registers=HG_G3BeginSharedRegisters();assert(registers);*registers={};
            registers->clear_depth=32767;registers->banks[0]=registers->banks[4]=0x83;
            assert(HG_G3SubmitShared(vertices,12,draws,2,vram,sizeof(vram),registers));
            auto *lines=HG_G2BeginFrame(layers);assert(lines);
            for(unsigned y=0;y<192;++y) {
                lines[y]={};lines[y].power=1<<15;
                lines[y].engine[0].display=(1<<16)|(1<<8)|8;
                lines[y].engine[1].display=1<<16;
            }
            assert(HG_G2EndFrameToTexture(target));
            Image image;image.bgra.resize(512*768*4);image.native.resize(256*192*4);
            [target getBytes:image.bgra.data() bytesPerRow:512*4 fromRegion:MTLRegionMake2D(0,0,512,768) mipmapLevel:0];
            assert(HG_G3Readback(image.native.data(),1024));
            return image;
        };
        auto original=render(false,false,false,true);
        auto shadows=render(true,false,false,true);
        assert(original.native==shadows.native);
        auto pixel=[](const Image &im,unsigned x,unsigned y,unsigned c){return im.bgra[(y*512+x)*4+c];};
        // Shadow projects left of the elevated roof; the distant floor stays lit.
        assert(pixel(shadows,218,192,1)+60<pixel(original,218,192,1));
        assert(pixel(shadows,89,192,1)==pixel(original,89,192,1));
        unsigned penumbra=0;
        for(unsigned x=165;x<275;++x) {
            unsigned value=pixel(shadows,x,192,1);
            if(value>pixel(shadows,218,192,1)+8 && value+8<pixel(original,x,192,1))++penumbra;
        }
        const char *angle=std::getenv("HEARTGOLD_SHADOW_ANGLE");
        bool hard=angle&&std::strtof(angle,nullptr)==0;
        assert(hard?penumbra==0:penumbra>=3);
        auto bounce=render(true,true,false,true);
        unsigned green=0,red=0;
        for(unsigned x=70;x<110;++x)for(unsigned y=140;y<240;++y) {
            green+=pixel(bounce,x,y,1);red+=pixel(bounce,x,y,2);
        }
        assert(green>red+4000); // Reflected green comes from actual offscreen geometry.
        auto cutout=render(true,false,false,true,true);
        assert(pixel(cutout,218,192,1)==pixel(original,218,192,1));
        auto night=render(true,true,true,true);
        assert(pixel(night,89,192,0)>pixel(night,89,192,2));
        assert(pixel(night,89,192,0)<pixel(bounce,89,192,0));
        auto dark=render(true,true,true,false);
        assert(pixel(dark,89,192,0)==0&&pixel(dark,89,192,1)==0&&pixel(dark,89,192,2)==0);
        // Decode the actual cartridge tree-ground texture. Shadow removal must
        // brighten its painted green ramp while retaining brown trunk pixels.
        std::ifstream input("upstream/pokeheartgold/files/a/0/4/4",std::ios::binary);assert(input);
        std::vector<uint8_t> archive((std::istreambuf_iterator<char>(input)),{});
        auto word16=[](const uint8_t *p){return unsigned(p[0])|(unsigned(p[1])<<8);};
        auto word32=[](const uint8_t *p){return unsigned(p[0])|(unsigned(p[1])<<8)|(unsigned(p[2])<<16)|(unsigned(p[3])<<24);};
        const uint8_t *resource=nullptr;
        for(size_t p=16;p+8<=archive.size();) {
            unsigned length=word32(archive.data()+p+4);assert(length>=8&&p+length<=archive.size());
            if(!std::memcmp(archive.data()+p,"GMIF",4))resource=archive.data()+p+8+word32(archive.data()+28);
            p+=length;
        }
        assert(resource&&!std::memcmp(resource,"BTX0",4));
        const uint8_t *tex=resource+word32(resource+16);
        auto record=[&](const uint8_t *dict,const char *name) -> const uint8_t * {
            const uint8_t *entry=dict+word16(dict+6),*names=entry+word16(entry+2);
            for(unsigned i=0;i<dict[1];++i)if(!std::strncmp((const char *)names+i*16,name,16))return entry+4+i*word16(entry);
            return nullptr;
        };
        auto *textureRecord=record(tex+60,"tree01_un");
        auto *paletteRecord=record(tex+word16(tex+52),"tree01_un");
        assert(textureRecord&&paletteRecord);
        uint32_t treeTexture=word32(textureRecord),treePalette=word16(paletteRecord)/2;
        assert(HG_GraphicsFinishReads());
        std::memcpy(vram,tex+word32(tex+20),word16(tex+12)*8);
        std::memcpy(vram+0x80000,tex+word32(tex+56),word16(tex+48)*8);
        const uint8_t *treePixels=vram+(treeTexture&65535)*8;
        auto selectTexel=[&](unsigned index) {
            for(unsigned i=0;i<32*32;++i)if(((treePixels[i/2]>>((i%2)*4))&15)==index) {
                for(auto &p:uv){p[0]=(i%32)*16;p[1]=(i/32)*16;}return;
            }
            assert(false);
        };
        selectTexel(3);
        auto baked=render(false,false,false,true,false,treeTexture,treePalette);
        auto cleaned=render(true,false,false,true,false,treeTexture,treePalette);
        assert(baked.native==cleaned.native);
        assert(pixel(cleaned,89,192,1)>pixel(baked,89,192,1)+20);
        auto unlitOriginal=render(false,false,false,true,false,treeTexture,treePalette,false);
        auto unlitEnhanced=render(true,false,false,true,false,treeTexture,treePalette,false);
        for(unsigned c=0;c<3;++c)assert(pixel(unlitOriginal,89,192,c)==pixel(unlitEnhanced,89,192,c));
        selectTexel(6);
        auto trunk=render(false,false,false,true,false,treeTexture,treePalette);
        auto retained=render(true,false,false,true,false,treeTexture,treePalette);
        for(unsigned c=0;c<3;++c)assert(pixel(trunk,89,192,c)==pixel(retained,89,192,c));
        // A different palette must not be modified just because it has green
        // or dark pixels. Even one changed signature entry disables the recipe.
        assert(HG_GraphicsFinishReads());vram[0x80000+treePalette*16+30]^=1;
        selectTexel(3);
        auto unrelated=render(false,false,false,true,false,treeTexture,treePalette);
        auto untouched=render(true,false,false,true,false,treeTexture,treePalette);
        for(unsigned c=0;c<3;++c)assert(pixel(unrelated,89,192,c)==pixel(untouched,89,192,c));
        if(argc==2) {
            auto *rep=[[NSBitmapImageRep alloc] initWithBitmapDataPlanes:nullptr pixelsWide:1024 pixelsHigh:384
                bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace
                bytesPerRow:1024*4 bitsPerPixel:32];
            for(unsigned y=0;y<384;++y)for(unsigned x=0;x<1024;++x) {
                const auto &im=x<512?original:bounce;auto *p=&im.bgra[(y*512+x%512)*4];
                auto *q=rep.bitmapData+(y*1024+x)*4;q[0]=p[2];q[1]=p[1];q[2]=p[0];q[3]=p[3];
            }
            assert([[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}]
                writeToFile:[NSString stringWithUTF8String:argv[1]] atomically:YES]);
        }
        std::printf("PASS %s shadows (%u penumbra pixels), diffuse bounce, cutouts, night/darkness, cartridge tree-shadow cleanup with retained trunk, unchanged native readback\n",hard?"hard":"soft",penumbra);
    }
}
