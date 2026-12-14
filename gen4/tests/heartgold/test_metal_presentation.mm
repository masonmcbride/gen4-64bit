/* Offscreen test of the exact compute-to-display pass; no game/window needed. */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "../../common/graphics/metal/g2_metal.h"
#include "../../common/graphics/metal/graphics_memory.h"
#include <cassert>
#include <cstdio>
#include <vector>
#include <cstring>
#include <chrono>
#include <utility>
#include <algorithm>
#include <cstdlib>
#include "../../common/graphics/metal/resolution.h"
alignas(16384) static uint8_t storage[18][256*384*4];
alignas(16384) static uint8_t sceneVRAM[0xa4000];
extern "C" { extern volatile uint16_t s_reg_G3X_DISP3DCNT; }
int main(int argc,char **argv) {
    unsigned parsed=0;
    for(unsigned i=1;i<=16;++i){char v[8];std::snprintf(v,sizeof v,"%u",i);assert(HG_Resolution::parse(v,parsed)&&parsed==i);}
    for(const char *v:{"0","17","-1","1x","","999999999999999999"})assert(!HG_Resolution::parse(v,parsed));
    bool native=argc==2 && !std::strcmp(argv[1],"native");
    @autoreleasepool {
        const uint8_t *layers[18];for(unsigned i=0;i<18;++i)layers[i]=storage[i];
        for(unsigned i=0;i<256*384;++i) {
            storage[0][i*4]=255;storage[0][i*4+3]=255;
            storage[4][i*4+2]=255;storage[4][i*4+3]=255;
        }
        id<MTLDevice> device=MTLCreateSystemDefaultDevice();assert(device);
        auto *desc=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:800 height:900 mipmapped:NO];
        desc.storageMode=MTLStorageModeShared;desc.usage=MTLTextureUsageRenderTarget;
        id<MTLTexture> target=[device newTextureWithDescriptor:desc];assert(target);
        HG_G2Scanline *lines=HG_G2BeginFrame(layers);assert(lines);
        for(unsigned y=0;y<192;++y) {
            lines[y]={};lines[y].power=1<<15;
            for(auto &e:lines[y].engine)e.display=(1<<16)|(1<<8);
        }
        assert(!HG_G2BeginFrame(layers)); // One explicit CPU producer owns a frame.
        const uint8_t *pixels=HG_G2EndFrameToTexture(target);assert(pixels);
        auto before=HG_GraphicsGetMemoryStats();
        for(unsigned i=0;i<32;++i) {
            assert(HG_G2BeginFrame(layers)==lines);
            assert(HG_G2EndFrameToTexture(target)==pixels);
            assert(HG_GraphicsGetMemoryStats().scene_gpu_ms==0);
        }
        auto after=HG_GraphicsGetMemoryStats();
        assert(before.buffers==after.buffers && before.textures==after.textures && before.shared_views==after.shared_views);
        assert(!after.output_copy_bytes && !after.scanline_copy_bytes);
        std::vector<uint8_t> image(800*900*4);
        [target getBytes:image.data() bytesPerRow:800*4 fromRegion:MTLRegionMake2D(0,0,800,900) mipmapLevel:0];
        auto at=[&](unsigned x,unsigned y){return image.data()+(y*800+x)*4;};
        assert(at(400,225)[2]==255 && at(400,225)[0]==0); // BGRA top red.
        assert(at(400,675)[0]==255 && at(400,675)[2]==0); // BGRA bottom blue.
        assert(at(0,450)[0]==0 && at(0,450)[1]==0 && at(0,450)[2]==0 && at(0,450)[3]==255);
        assert(!HG_G2EndFrame(0));
        // Actual shared geometry must retain detail within each original DS
        // pixel, while displaying only original point-sampled colors.
        auto *vertices=static_cast<G3NativeVertex *>(HG_GraphicsAllocateArena(3*sizeof(G3NativeVertex),HG_VERTEX_ARENA));
        auto *draw=static_cast<HG_G3Draw *>(HG_GraphicsAllocateArena(sizeof(HG_G3Draw),HG_DRAW_ARENA));
        assert(vertices&&draw);std::memset(vertices,0,3*sizeof(*vertices));
        const int xy[3][2]={{-3072,-3072},{3072,-3072},{0,3072}};
        for(unsigned i=0;i<3;++i) {
            vertices[i].position[0]=xy[i][0];vertices[i].position[1]=xy[i][1];vertices[i].position[3]=4096;
            for(auto &c:vertices[i].color)c=31;
        }
        *draw={0,3,(31u<<16)|(8u<<24),0,0,0xbfff0000,0,0};
        auto *registers=HG_G3BeginSharedRegisters();assert(registers);*registers={};
        registers->clear_color=(31u<<10)|(31u<<16);registers->clear_depth=32767;
        s_reg_G3X_DISP3DCNT=16; // The original AA-enable bit adds no filtering.
        assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));
        // A native-pixel checkerboard in the lower-screen UI must stay exact.
        for(unsigned y=0;y<192;++y)for(unsigned x=0;x<256;++x) {
            size_t i=((191-y)*256+x)*4;
            storage[4][i]=(x&1)?255:0;storage[4][i+1]=(x&1)?0:255;storage[4][i+2]=0;
        }
        desc.width=1024;desc.height=1536;target=[device newTextureWithDescriptor:desc];assert(target);
        assert(HG_G2BeginFrame(layers));
        for(unsigned y=0;y<192;++y)lines[y].engine[0].display|=8;
        assert(HG_G2EndFrameToTexture(target));
        double gpuTotal=0,cpuTotal=0,sceneTotal=0,compositionTotal=0;
        for(unsigned frame=0;frame<20;++frame) {
            const auto start=std::chrono::steady_clock::now();
            assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));
            assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(target));
            cpuTotal+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count();
            auto timing=HG_GraphicsGetMemoryStats();
            gpuTotal+=timing.gpu_frame_ms;sceneTotal+=timing.scene_gpu_ms;compositionTotal+=timing.composition_gpu_ms;

        }
        std::printf("PROFILE scene=%.3fms composition/presentation=%.3fms\n",sceneTotal/20,compositionTotal/20);
        auto metrics=HG_GraphicsGetMemoryStats();

        std::printf("BENCH 20 frames: GPU=%.3fms CPU-submit-compose-wait=%.3fms\n",gpuTotal/20,cpuTotal/20);

        assert(metrics.raster_width==256*metrics.render_scale && metrics.raster_height==192*metrics.render_scale);
        std::printf("METRICS scale=%u raster=%ux%u GPU=%.3fms CPU-EndFrame=%.3fms allocated=%llu bytes\n",metrics.render_scale,metrics.raster_width,metrics.raster_height,metrics.gpu_frame_ms,metrics.cpu_frame_ms,(unsigned long long)metrics.allocated_bytes);
        if(!native && [device supportsFamily:MTLGPUFamilyApple1])assert(metrics.memoryless_frames>=21);
        image.resize(1024*1536*4);

        [target getBytes:image.data() bytesPerRow:1024*4 fromRegion:MTLRegionMake2D(0,0,1024,1536) mipmapLevel:0];
        uint64_t hash=14695981039346656037ull;
        for(uint8_t c:image){hash^=c;hash*=1099511628211ull;}
        std::printf("PRESENTATION-FNV64 %016llx\n",(unsigned long long)hash);
        unsigned detailed=0;

        for(unsigned y=0;y<768;y+=4)for(unsigned x=0;x<1024;x+=4) {
            bool white=false,blue=false;
            for(unsigned yy=0;yy<4;++yy)for(unsigned xx=0;xx<4;++xx) {
                const uint8_t *p=image.data()+((y+yy)*1024+x+xx)*4;
                assert((p[2]==0||p[2]==255) && p[1]==p[2] && p[0]==255 && p[3]==255);
                white|=p[2]==255;blue|=p[2]==0;
            }
            detailed+=white&&blue;
        }
        assert(native?detailed==0:detailed>100);
        for(unsigned x=0;x<1024;++x) {
            const uint8_t *p=image.data()+(800*1024+x)*4;
            assert(p[2]==(((x/4)&1)?255:0) && p[1]==(((x/4)&1)?0:255) && p[0]==0);
        }
        // Differential oracle: the optimized fragment compositor must match
        // a full internal-resolution compute composite followed by sampling.
        auto queue=[device newCommandQueue];assert(queue);
        auto compare=[&](unsigned width,unsigned height) {
            desc.width=width;desc.height=height;
            auto destination=[device newTextureWithDescriptor:desc];assert(destination);
            assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(destination));
            std::vector<uint8_t> direct(width*height*4),reference(direct.size());
            [destination getBytes:direct.data() bytesPerRow:width*4 fromRegion:MTLRegionMake2D(0,0,width,height) mipmapLevel:0];
            auto command=[queue commandBuffer];
            assert(HG_G2EncodeReferencePresentation(command,destination));
            [command commit];[command waitUntilCompleted];assert(command.status==MTLCommandBufferStatusCompleted);
            [destination getBytes:reference.data() bytesPerRow:width*4 fromRegion:MTLRegionMake2D(0,0,width,height) mipmapLevel:0];
            if(direct!=reference) {
                size_t mismatches=0;for(size_t i=0;i<direct.size();++i)mismatches+=direct[i]!=reference[i];
                std::fprintf(stderr,"Direct compositor mismatch %ux%u: %zu components\n",width,height,mismatches);std::abort();
            }
        };
        for(auto size:{std::pair<unsigned,unsigned>{1024,1536},{777,999},{1920,2160},{256,384}})compare(size.first,size.second);
        // Bypassing identity resolve must match an executed resolve with fog
        // enabled but no fog-eligible polygons or rear-plane pixels.
        std::vector<uint8_t> noEffects(image.size()),withResolve(image.size());
        desc.width=1024;desc.height=1536;
        auto bypassTarget=[device newTextureWithDescriptor:desc];assert(bypassTarget);
        assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
        [bypassTarget getBytes:noEffects.data() bytesPerRow:1024*4 fromRegion:MTLRegionMake2D(0,0,1024,1536) mipmapLevel:0];
        s_reg_G3X_DISP3DCNT=16|128;
        assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));
        assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
        [bypassTarget getBytes:withResolve.data() bytesPerRow:1024*4 fromRegion:MTLRegionMake2D(0,0,1024,1536) mipmapLevel:0];
        assert(noEffects==withResolve);
        // Exercise real fog/edge effects as well as routing, windows, scroll,
        // brightness and blending. Every line deliberately differs.
        s_reg_G3X_DISP3DCNT=16|32|128;
        draw->polygon|=1<<15;
        registers->clear_color|=1<<15;registers->fog_color=31|(31u<<16);
        for(unsigned i=0;i<32;++i)registers->fog[i]=(i*7)&127;
        assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));

        assert(HG_G2BeginFrame(layers)==lines);
        for(unsigned row=0;row<192;++row) {
            lines[row].power=(row&1)?0:1<<15;
            for(auto &e:lines[row].engine) {
                e.display|=0x2000;e.win0h=(25<<8)|200;e.win0v=(10<<8)|180;e.winin=63;e.winout=31;
                e.scroll=row;e.backdrop=31<<5;e.blend=(1<<13)|1|((row%4)<<6);e.alpha=8|(8<<8);e.fade=row%17;
                e.brightness=(row%3)<<14|(row%17);
            }
        }
        assert(HG_G2EndFrameToTexture(bypassTarget));
        compare(777,999);
        // Warm the cache across all native register slots, then time actual
        // fog+edge processing. The no-effect benchmark legitimately dispatches
        // no resolve at all, even when the selected runtime is tinygrad.
        for(unsigned frame=0;frame<3;++frame) {
            assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));
            assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
        }
        const auto effectBefore=HG_GraphicsGetMemoryStats();
        double effectGPU=0,effectCPU=0;
        for(unsigned frame=0;frame<20;++frame) {
            auto start=std::chrono::steady_clock::now();
            assert(HG_G3SubmitShared(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,registers));
            assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
            effectCPU+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count();
            effectGPU+=HG_GraphicsGetMemoryStats().gpu_frame_ms;
        }
        auto effectAfter=HG_GraphicsGetMemoryStats();
        assert(effectAfter.gpu_frame_ms+0.001>=std::max(effectAfter.scene_gpu_ms,effectAfter.composition_gpu_ms));
        assert(effectBefore.buffers==effectAfter.buffers && effectBefore.textures==effectAfter.textures);
        bool tinygrad=std::getenv("HEARTGOLD_GRAPHICS_BACKEND") && !std::strcmp(std::getenv("HEARTGOLD_GRAPHICS_BACKEND"),"tinygrad");
        if(!native && tinygrad)assert(effectAfter.tinygrad_dispatches>=effectBefore.tinygrad_dispatches+20);
        if(!tinygrad)assert(effectAfter.tinygrad_dispatches==0);
        std::printf("EFFECTS BENCH backend=%s scale=%u GPU=%.3fms CPU=%.3fms allocated=%llu bytes tinygrad-dispatches=%llu memoryless-frames=%llu\n",
            tinygrad?"tinygrad":"metal",metrics.render_scale,effectGPU/20,effectCPU/20,
            (unsigned long long)effectAfter.allocated_bytes,(unsigned long long)effectAfter.tinygrad_dispatches,
            (unsigned long long)effectAfter.memoryless_frames);
        std::puts("PASS direct compositor: byte-exact against materialized reference at four destinations, routing/windows/blending, identity resolve bypass");
        std::vector<uint8_t> nativeReadback(256*192*4),reference(nativeReadback.size());
        assert(HG_G3Readback(nativeReadback.data(),1024));
        HG_G3Registers copy=*registers;
        assert(HG_G3Submit(vertices,3,draw,1,sceneVRAM,sizeof sceneVRAM,&copy));
        assert(HG_G3Readback(reference.data(),1024));
        assert(nativeReadback==reference); // Capture/readback is scale independent.
        std::printf("PASS display detail: %u native-pixel blocks contain finer geometry, with zero averaged colors and exact UI texels\n",detailed);
        puts("PASS persistent shared compute output -> presentation texture: orientation, nearest scaling, letterboxing, no reallocation/copies");
    }
}
