/* Offscreen Metal tests. Each case runs in a separate process. */
#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <algorithm>
#include <array>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <ntr_host.h>
#include <utility>
#include <vector>
#include "../../common/graphics/graphics_memory.h"
#include "../../common/graphics/metal/tinygrad_runtime.h"
#include "hg_ds_graphics_shader.h"

alignas(16384) static uint8_t storage[18][256*384*4], vram[0xa4000];
static const uint8_t *layers[18];
extern "C" { extern volatile uint16_t s_reg_G3X_DISP3DCNT; }

static id<MTLTexture> renderTarget(id<MTLDevice> device, unsigned width, unsigned height) {
    auto *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:width height:height mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageRenderTarget;
    auto texture = [device newTextureWithDescriptor:desc];
    assert(texture);
    return texture;
}

struct Registers { HG_G3Registers ds;uint32_t edges[8],control,image_offset; };
static_assert(sizeof(Registers)==344);
using Color=std::array<uint8_t,4>;
using Attribute=std::array<uint32_t,4>;
static uint32_t seed=0x319afe67;
static uint32_t random32(){seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed;}
static uint8_t packed(unsigned value,unsigned maximum){return (value*255+maximum/2)/maximum;}

static int resolveEdges(id<MTLDevice> device) {
    const char *backend=std::getenv("HEARTGOLD_GRAPHICS_BACKEND");
    bool useTinygrad=backend&&!std::strcmp(backend,"tinygrad");
    HG_TinygradRuntime tinygrad;
    if(useTinygrad)assert(tinygrad.initialize(shader,device.registryID));
    auto queue=[device newCommandQueue];NSError *error=nil;

    auto options=[MTLCompileOptions new];options.fastMathEnabled=NO;
    auto library=[device newLibraryWithSource:[NSString stringWithUTF8String:shader] options:options error:&error];
    if(!library){std::fprintf(stderr,"%s\n",error.description.UTF8String);return 1;}
    auto pipeline=[device newComputePipelineStateWithFunction:[library newFunctionWithName:@"g3_resolve"] error:&error];assert(pipeline);
    auto description=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:256 height:192 mipmapped:NO];
    description.storageMode=MTLStorageModeShared;description.usage=MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
    auto color=[device newTextureWithDescriptor:description],output=[device newTextureWithDescriptor:description];
    description.pixelFormat=MTLPixelFormatRG32Uint;
    auto attributes=[device newTextureWithDescriptor:description];assert(color&&output&&attributes);
    auto registers=[device newBufferWithLength:sizeof(Registers) options:MTLResourceStorageModeShared];assert(registers);
    std::vector<Color> source(256*192),sixbit(source.size()),pixels(source.size());
    std::vector<Attribute> meta(source.size());
    for(unsigned i=0;i<source.size();++i) {
        for(unsigned c=0;c<4;++c){unsigned maximum=c==3?31:63;sixbit[i][c]=random32()%(maximum+1);source[i][c]=packed(sixbit[i][c],maximum);}
        meta[i]={random32()&0xffffff,random32()&63,64,random32()&15};
    }
    MTLRegion region=MTLRegionMake2D(0,0,256,192);
    [color replaceRegion:region mipmapLevel:0 withBytes:source.data() bytesPerRow:256*sizeof(Color)];
    std::vector<std::array<uint32_t,2>> packedMeta(meta.size());
    for(size_t i=0;i<meta.size();++i) {
        const auto &a=meta[i];packedMeta[i]={a[0],a[1]|(a[2]<<6)|(a[3]<<13)};
    }
    [attributes replaceRegion:region mipmapLevel:0 withBytes:packedMeta.data() bytesPerRow:256*sizeof(packedMeta[0])];

    for(unsigned trial=0;trial<16;++trial) {
        Registers r={};r.control=((trial&1)?32:0)|((trial&2)?128:0)|((trial&4)?64:0)|((trial&8)?11<<8:0);
        r.ds.fog_color=random32();r.ds.fog_offset=(trial&8)?12000:0;
        for(auto &f:r.ds.fog)f=random32()&127;
        r.ds.clear_depth=(trial&2)?32767:0;r.ds.clear_color=63u<<24;
        for(auto &edge:r.edges)edge=random32()&32767;
        *static_cast<Registers *>(registers.contents)=r;
        auto command=[queue commandBuffer];
        if(useTinygrad){assert(tinygrad.encode(command,color,attributes,output,registers));}else{
        auto encoder=[command computeCommandEncoder];
        [encoder setComputePipelineState:pipeline];[encoder setBuffer:registers offset:0 atIndex:0];
        [encoder setTexture:color atIndex:0];[encoder setTexture:attributes atIndex:1];[encoder setTexture:output atIndex:2];
        [encoder dispatchThreads:MTLSizeMake(256,192,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];[encoder endEncoding];
        }
        [command commit];[command waitUntilCompleted];assert(command.status==MTLCommandBufferStatusCompleted);
        [output getBytes:pixels.data() bytesPerRow:256*sizeof(Color) fromRegion:region mipmapLevel:0];
        for(int y=0;y<192;++y)for(int x=0;x<256;++x) {
            unsigned i=y*256+x;Color expected=sixbit[i];
            if((r.control&32)&&(meta[i][3]&8)) {
                const int offsets[4][2]={{-1,0},{1,0},{0,-1},{0,1}};
                for(auto &offset:offsets) {
                    int xx=x+offset[0],yy=y+offset[1];
                    Attribute neighbor={r.ds.clear_depth==32767?0xffffffu:0u,63,64,0};
                    if(xx>=0&&xx<256&&yy>=0&&yy<192)neighbor=meta[yy*256+xx];
                    if(meta[i][1]!=neighbor[1] && meta[i][0]<neighbor[0]) {
                        uint32_t edge=r.edges[meta[i][1]>>3];
                        for(unsigned c=0;c<3;++c){unsigned v=(edge>>(5*c))&31;expected[c]=v?v*2+1:0;}
                        break;
                    }
                }
            }
            if((r.control&128)&&(meta[i][3]&1)) {
                // Independent integer interpolation: power-of-two fog
                // steps make the shader's float fraction exactly binary.
                unsigned step=0x400u>>((r.control>>8)&15),index=0,remainder=0;
                if(step) {
                    int relative=int(meta[i][0]>>9)-int(r.ds.fog_offset&32767)-int(step);
                    unsigned distance=unsigned(std::max(0,std::min(int(31*step),relative)));
                    index=distance/step;remainder=distance%step;
                } else index=(meta[i][0]>>9)>(r.ds.fog_offset&32767)?31:0;
                unsigned f0=r.ds.fog[index]&127,f1=r.ds.fog[std::min(31u,index+1)]&127;
                f0+=f0==127;f1+=f1==127;
                unsigned density=step?(f0*(step-remainder)+f1*remainder)/step:f0;
                for(unsigned c=0;c<4;++c) {
                    if(c<3&&(r.control&64))continue;
                    unsigned fog=(r.ds.fog_color>>(c==3?16:c*5))&31;
                    if(c<3)fog=fog?fog*2+1:0;
                    expected[c]=(unsigned(expected[c])*(128-density)+fog*density)/128;
                }
            }
            for(unsigned c=0;c<4;++c)if(pixels[i][c]!=packed(expected[c],c==3?31:63)) {

                std::fprintf(stderr,"Tiled resolve mismatch: trial=%u x=%d y=%d component=%u\n",trial,x,y,c);return 1;
            }
        }
    }
    std::puts("PASS tiled resolve: 786432 pixels match integer edge/fog oracle, including alpha-only fog, zero-step fog, tile seams and screen borders");
    return 0;
}

static void present(id<MTLDevice> device, bool native) {
    unsigned parsed=0;
    for(unsigned i=1;i<=16;++i){char v[8];std::snprintf(v,sizeof v,"%u",i);assert(HG_Resolution::parse(v,parsed)&&parsed==i);}
    for(const char *v:{"0","17","-1","1x","","999999999999999999"})assert(!HG_Resolution::parse(v,parsed));
    for(unsigned i=0;i<256*384;++i) {
        storage[0][i*4]=255;storage[0][i*4+3]=255;
        storage[4][i*4+2]=255;storage[4][i*4+3]=255;
    }
    auto target = renderTarget(device, 800, 900);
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
    assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));
    // A native-pixel checkerboard in the lower-screen UI must stay exact.
    for(unsigned y=0;y<192;++y)for(unsigned x=0;x<256;++x) {
        size_t i=((191-y)*256+x)*4;
        storage[4][i]=(x&1)?255:0;storage[4][i+1]=(x&1)?0:255;storage[4][i+2]=0;
    }
    target = renderTarget(device, 1024, 1536);
    assert(HG_G2BeginFrame(layers));
    for(unsigned y=0;y<192;++y)lines[y].engine[0].display|=8;
    assert(HG_G2EndFrameToTexture(target));
    double gpuTotal=0,cpuTotal=0,sceneTotal=0,compositionTotal=0;
    for(unsigned frame=0;frame<20;++frame) {
        const auto start=std::chrono::steady_clock::now();
        assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));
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
        auto destination = renderTarget(device, width, height);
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
    auto bypassTarget = renderTarget(device, 1024, 1536);
    assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
    [bypassTarget getBytes:noEffects.data() bytesPerRow:1024*4 fromRegion:MTLRegionMake2D(0,0,1024,1536) mipmapLevel:0];
    s_reg_G3X_DISP3DCNT=16|128;
    assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));
    assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
    [bypassTarget getBytes:withResolve.data() bytesPerRow:1024*4 fromRegion:MTLRegionMake2D(0,0,1024,1536) mipmapLevel:0];
    assert(noEffects==withResolve);
    // Exercise real fog/edge effects as well as routing, windows, scroll,
    // brightness and blending. Every line deliberately differs.
    s_reg_G3X_DISP3DCNT=16|32|128;
    draw->polygon|=1<<15;
    registers->clear_color|=1<<15;registers->fog_color=31|(31u<<16);
    for(unsigned i=0;i<32;++i)registers->fog[i]=(i*7)&127;
    assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));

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
        assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));
        assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrameToTexture(bypassTarget));
    }
    const auto effectBefore=HG_GraphicsGetMemoryStats();
    double effectGPU=0,effectCPU=0;
    for(unsigned frame=0;frame<20;++frame) {
        auto start=std::chrono::steady_clock::now();
        assert(HG_G3SubmitShared(vertices,3,draw,1,vram,sizeof vram,registers));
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
    assert(HG_G3Submit(vertices,3,draw,1,vram,sizeof vram,&copy));
    assert(HG_G3Readback(reference.data(),1024));
    assert(nativeReadback==reference); // Capture/readback is scale independent.
    std::printf("PASS display detail: %u native-pixel blocks contain finer geometry, with zero averaged colors and exact UI texels\n",detailed);
    puts("PASS persistent shared compute output -> presentation texture: orientation, nearest scaling, letterboxing, no reallocation/copies");
}

struct Image { std::vector<uint8_t> bgra,native; };
static void lighting(id<MTLDevice> device, const char *capture) {
    assert(device.supportsRaytracingFromRender);
    assert(HG_LightingEnabled());
    auto target = renderTarget(device, 512, 768);
    auto *vertices=(G3NativeVertex *)HG_GraphicsAllocateArena(12*sizeof(G3NativeVertex),HG_VERTEX_ARENA);
    auto *draws=(HG_G3Draw *)HG_GraphicsAllocateArena(2*sizeof(HG_G3Draw),HG_DRAW_ARENA);
    assert(vertices&&draws);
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
    if(capture) {
        auto *rep=[[NSBitmapImageRep alloc] initWithBitmapDataPlanes:nullptr pixelsWide:1024 pixelsHigh:384
            bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace
            bytesPerRow:1024*4 bitsPerPixel:32];
        for(unsigned y=0;y<384;++y)for(unsigned x=0;x<1024;++x) {
            const auto &im=x<512?original:bounce;auto *p=&im.bgra[(y*512+x%512)*4];
            auto *q=rep.bitmapData+(y*1024+x)*4;q[0]=p[2];q[1]=p[1];q[2]=p[0];q[3]=p[3];
        }
        assert([[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}]
            writeToFile:[NSString stringWithUTF8String:capture] atomically:YES]);
    }
    std::printf("PASS %s shadows (%u penumbra pixels), diffuse bounce, cutouts, night/darkness, cartridge tree-shadow cleanup with retained trunk, unchanged native readback\n",hard?"hard":"soft",penumbra);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    @autoreleasepool {
        auto device = MTLCreateSystemDefaultDevice();
        assert(device);
        for (unsigned i = 0; i < 18; ++i) layers[i] = storage[i];
        if (!std::strcmp(argv[1], "resolve")) return resolveEdges(device);
        if (!std::strcmp(argv[1], "lighting")) lighting(device, argc == 3 ? argv[2] : nullptr);
        else if (!std::strcmp(argv[1], "presentation")) present(device, false);
        else if (!std::strcmp(argv[1], "native")) present(device, true);
        else return 2;
    }
}
