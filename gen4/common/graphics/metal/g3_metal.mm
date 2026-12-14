/* SPDX-License-Identifier: MIT */
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <ntr_host.h>
#include <cstdlib>
#include <algorithm>
#include <cstring>
#include <mutex>
#include <thread>
#include <unistd.h>
#include "g2_metal.h"
#include "graphics_memory.h"
#include "resolution.h"
#include "lighting_capture.h"
#include "tinygrad_runtime.h"
#include <chrono>
#include <cmath>
#include "desktop_metal.h"
#include "startup.h"

extern "C" {
extern volatile uint32_t s_reg_G3X_EDGE_COLOR_0, s_reg_G3X_EDGE_COLOR_1;
extern volatile uint32_t s_reg_G3X_EDGE_COLOR_2, s_reg_G3X_EDGE_COLOR_3;
extern volatile uint16_t s_reg_G3X_DISP3DCNT, s_reg_G3X_CLRIMAGE_OFFSET;
}
struct MetalRegisters { HG_G3Registers ds; uint32_t edges[8], control, image_offset; };
struct ComposeParameters { uint32_t has3d,scale; };
struct LightingParameters {
    uint32_t surfaces,triangles,samples,active,shadowSamples;
    float shadowRadius;
    uint32_t padding[2];
};
static_assert(sizeof(LightingParameters)==32);
static_assert(sizeof(MetalRegisters)==344,"Metal register layout");
#include "hg_ds_graphics_shader.h"
#include "hg_ds_graphics_library.h"

namespace {
constexpr size_t vertexCapacity=6144*8,drawCapacity=2048,vramBytes=0xa4000;
constexpr size_t screenBytes=256*384*4;
struct Arena {
    void *cpu=nullptr;
    size_t size=0;
    HG_GraphicsArenaKind kind=HG_VERTEX_ARENA;
    id<MTLBuffer> view;
    id<MTLCommandBuffer> consumer;
};
struct Slot {
    // Persistent compatibility snapshots. Native GX uses shared arenas instead.
    id<MTLBuffer> vertices,draws,vram,registers;
    id<MTLTexture> target,color,attributes;
    id<MTLTexture> highColor,highAttributes;
    MTLRenderPassDescriptor *pass,*highPass;
    id<MTLCommandBuffer> command;
    unsigned scale=1;
    bool highNeedsResolve=true;
    id<MTLBuffer> lightSurfaces,lightTriangles,rayVertices,rayScratch,lightParameters;
    id<MTLAccelerationStructure> rayScene;
    size_t raySceneBytes=0,rayScratchBytes=0;
    bool lighting=false;
};
bool completed(id<MTLCommandBuffer> command) {
    if(!command)return true;
    [command waitUntilCompleted];
    if(command.status!=MTLCommandBufferStatusCompleted) {
        NSLog(@"Native Metal execution: %@",command.error);return false;
    }
    return true;
}
struct Renderer {
    id<MTLDevice> device;
    id<MTLCommandQueue> queue;
    id<MTLRenderPipelineState> raster,litRaster,wire,present,directPresent;
    id<MTLComputePipelineState> resolve,compose,composeReference,clearImage,preview;
    id<MTLArgumentEncoder> layerEncoder;
    id<MTLBuffer> arguments,lines,output,displayOutput,parameters,layerViews[18],sharedVRAM;
    id<MTLTexture> outputTexture,displayTexture,presentationTexture;
    MTLRenderPassDescriptor *presentPass;
    id<MTLTexture> enhancedStoredAttributes,enhancedResolved;
    HG_TinygradRuntime tinygrad;
    bool useTinygrad=false,memoryless=false,presentationLogged=false,geometryLogged=false;
    bool raytracedLighting=false;
    unsigned lightingSamples=4;
    unsigned shadowSamples=32;
    float shadowRadius=0.05240778f; // tan(3 degrees), an artistic emitter half-angle

    const uint8_t *layerAddresses[18]={},*vramAddress=nullptr;
    id<MTLCommandBuffer> sharedReads,composition;
    Slot slots[3];
    Arena arenas[4];
    unsigned next=0,last=0;
    HG_Resolution resolution;
    uint64_t submitted=0,measuredSubmission=0;
    bool ready=false,frameOpen=false;
    std::thread::id frameOwner;
    HG_GraphicsMemoryStats stats={};
    std::mutex mutex;

    id<MTLBuffer> buffer(size_t bytes) {
        id<MTLBuffer> b=[device newBufferWithLength:bytes options:MTLResourceStorageModeShared];
        if(b){++stats.buffers;stats.allocated_bytes+=b.allocatedSize;}
        return b;
    }
    id<MTLTexture> texture(MTLTextureDescriptor *description) {
        id<MTLTexture> t=[device newTextureWithDescriptor:description];
        if(t){++stats.textures;stats.allocated_bytes+=t.allocatedSize;}
        return t;
    }
    id<MTLBuffer> view(const void *address,size_t bytes,size_t &offset) {
        const uintptr_t p=(uintptr_t)address;
        const size_t pages=getpagesize();
        if(!p || !bytes || p>UINTPTR_MAX-bytes-pages)return nil;
        uintptr_t base=p/pages*pages;offset=p-base;
        size_t length=(offset+bytes+pages-1)/pages*pages;
        id<MTLBuffer> b=[device newBufferWithBytesNoCopy:(void *)base length:length
            options:MTLResourceStorageModeShared deallocator:nil];
        if(b)++stats.shared_views;
        return b;
    }
    Arena *arena(const void *address) {
        for(auto &a:arenas)if(a.cpu && a.cpu==address)return &a;
        return nullptr;
    }
    bool finishReads() {
        if(!completed(sharedReads))return false;
        sharedReads=nil;return true;
    }
    bool initialize() {
        if(ready)return true;
        if(device)return false;
        HG_StartupMark("gpu_begin");
        if(!HG_Resolution::parse(std::getenv("HEARTGOLD_RENDER_SCALE"),resolution.scale)) {
            NSLog(@"HEARTGOLD_RENDER_SCALE must be an integer from 1 through 16");return false;
        }
        const char *backend=std::getenv("HEARTGOLD_GRAPHICS_BACKEND");
        if(backend && std::strcmp(backend,"metal") && std::strcmp(backend,"tinygrad")) {
            NSLog(@"HEARTGOLD_GRAPHICS_BACKEND must be metal or tinygrad");return false;
        }
        useTinygrad=backend && !std::strcmp(backend,"tinygrad");
        device=MTLCreateSystemDefaultDevice();if(!device)return false;
        HG_StartupMark("gpu_device");
        raytracedLighting=HG_LightingEnabled();
        if(raytracedLighting) {
            if(!device.supportsRaytracingFromRender || resolution.scale<2) {
                NSLog(@"Ray-traced lighting requires render-pipeline ray tracing and HEARTGOLD_RENDER_SCALE >= 2");return false;
            }
            if(const char *samples=std::getenv("HEARTGOLD_LIGHTING_SAMPLES")) {
                char *end=nullptr;unsigned long n=std::strtoul(samples,&end,10);
                if(!*samples || *end || n<1 || n>64) {
                    NSLog(@"HEARTGOLD_LIGHTING_SAMPLES must be an integer from 1 through 64");return false;
                }
                lightingSamples=(unsigned)n;
            }
            if(const char *samples=std::getenv("HEARTGOLD_SHADOW_SAMPLES")) {
                char *end=nullptr;unsigned long n=std::strtoul(samples,&end,10);
                if(!*samples || *end || n<1 || n>64) {
                    NSLog(@"HEARTGOLD_SHADOW_SAMPLES must be an integer from 1 through 64");return false;
                }
                shadowSamples=(unsigned)n;
            }
            if(const char *angle=std::getenv("HEARTGOLD_SHADOW_ANGLE")) {
                char *end=nullptr;float degrees=std::strtof(angle,&end);
                if(!*angle || *end || !std::isfinite(degrees) || degrees<0 || degrees>15) {
                    NSLog(@"HEARTGOLD_SHADOW_ANGLE must be a number from 0 through 15 degrees");return false;
                }
                shadowRadius=std::tan(degrees*0.01745329252f);
            }
        }
        memoryless=[device supportsFamily:MTLGPUFamilyApple1];
        if(useTinygrad && !tinygrad.initialize(shader,device.registryID))return false;

        // All supported Apple Silicon families allow 16384-wide 2D textures.
        // Reject allocations beyond the device's buffer/working-set budgets.
        size_t display=resolution.displayBytes();
        size_t estimate=size_t(256)*192*16*(3+(resolution.scale>1?resolution.scale*resolution.scale:0))+display;
        if(resolution.rasterHeight()*2>16384 || display>device.maxBufferLength ||
           estimate>device.recommendedMaxWorkingSetSize) {
            NSLog(@"Requested Metal resolution exceeds device resource limits");return false;
        }
        queue=[device newCommandQueue];
        NSError *error=nil;
        dispatch_data_t libraryData=dispatch_data_create(hg_metal_library,sizeof(hg_metal_library),
            dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{});
        id<MTLLibrary> lib=[device newLibraryWithData:libraryData error:&error];
        if(!lib){NSLog(@"Native Metal shader: %@",error);device=nil;return false;}
        HG_StartupMark("gpu_library");
        MTLRenderPipelineDescriptor *p=[MTLRenderPipelineDescriptor new];
        p.vertexFunction=[lib newFunctionWithName:@"g3_vertex"];p.fragmentFunction=[lib newFunctionWithName:@"g3_fragment"];
        p.colorAttachments[0].pixelFormat=MTLPixelFormatRGBA8Unorm;
        p.colorAttachments[1].pixelFormat=MTLPixelFormatRG32Uint;
        raster=[device newRenderPipelineStateWithDescriptor:p error:&error];
        if(raytracedLighting) {
            p.vertexFunction=[lib newFunctionWithName:@"g3_lit_vertex"];
            p.fragmentFunction=[lib newFunctionWithName:@"g3_lit_fragment"];
            litRaster=[device newRenderPipelineStateWithDescriptor:p error:&error];
            if(!litRaster){NSLog(@"Ray-traced lighting pipeline: %@",error);return false;}
        }
        p.vertexFunction=[lib newFunctionWithName:@"g3_wire_vertex"];
        p.fragmentFunction=[lib newFunctionWithName:@"g3_fragment"];
        wire=[device newRenderPipelineStateWithDescriptor:p error:&error];
        p=[MTLRenderPipelineDescriptor new];
        p.vertexFunction=[lib newFunctionWithName:@"present_vertex"];p.fragmentFunction=[lib newFunctionWithName:@"present_fragment"];
        p.colorAttachments[0].pixelFormat=MTLPixelFormatBGRA8Unorm;
        present=[device newRenderPipelineStateWithDescriptor:p error:&error];
        p.fragmentFunction=[lib newFunctionWithName:@"present_composed_fragment"];
        directPresent=[device newRenderPipelineStateWithDescriptor:p error:&error];

        resolve=[device newComputePipelineStateWithFunction:[lib newFunctionWithName:@"g3_resolve"] error:&error];
        clearImage=[device newComputePipelineStateWithFunction:[lib newFunctionWithName:@"g3_clear_image"] error:&error];
        preview=[device newComputePipelineStateWithFunction:[lib newFunctionWithName:@"g3_preview"] error:&error];
        id<MTLFunction> g2=[lib newFunctionWithName:@"g2_compose"];
        compose=[device newComputePipelineStateWithFunction:g2 error:&error];
        composeReference=[device newComputePipelineStateWithFunction:[lib newFunctionWithName:@"g2_compose_reference"] error:&error];
        layerEncoder=[g2 newArgumentEncoderWithBufferIndex:0];
        if(!queue||!raster||!wire||!present||!directPresent||!resolve||!compose||!composeReference||!clearImage||!preview||!layerEncoder) {
            NSLog(@"Native Metal pipeline: %@",error);device=nil;return false;
        }
        for(auto &s:slots) {
            if(&s==&slots[0])HG_StartupMark("gpu_pipelines");
            s.registers=buffer(sizeof(MetalRegisters));
            auto *t=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:256 height:192 mipmapped:NO];
            t.storageMode=MTLStorageModeShared;t.usage=MTLTextureUsageShaderWrite|MTLTextureUsageShaderRead;
            s.target=texture(t);
            t.storageMode=MTLStorageModePrivate;t.usage=MTLTextureUsageRenderTarget|MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
            s.color=texture(t);t.pixelFormat=MTLPixelFormatRG32Uint;s.attributes=texture(t);
            s.pass=[MTLRenderPassDescriptor renderPassDescriptor];
            s.pass.colorAttachments[0].texture=s.color;s.pass.colorAttachments[1].texture=s.attributes;
            s.pass.colorAttachments[0].storeAction=s.pass.colorAttachments[1].storeAction=MTLStoreActionStore;
            if(!s.registers||!s.target||!s.color||!s.attributes)return false;
            if(resolution.scale>1) {
                // One queue serializes enhanced scene writes and composition
                // reads. CPU register/native readback slots remain independent.
                if(&s!=&slots[0]) {
                    s.highColor=slots[0].highColor;s.highAttributes=slots[0].highAttributes;
                    s.highPass=slots[0].highPass;
                    continue;
                }

                t.width=256*resolution.scale;t.height=192*resolution.scale;
                t.pixelFormat=MTLPixelFormatRGBA8Unorm;
                s.highColor=texture(t);s.highPass=[MTLRenderPassDescriptor renderPassDescriptor];
                t.pixelFormat=MTLPixelFormatRG32Uint;
                if(memoryless){t.storageMode=MTLStorageModeMemoryless;t.usage=MTLTextureUsageRenderTarget;}
                s.highAttributes=texture(t);

                s.highPass.colorAttachments[0].texture=s.highColor;s.highPass.colorAttachments[1].texture=s.highAttributes;
                s.highPass.colorAttachments[0].storeAction=s.highPass.colorAttachments[1].storeAction=MTLStoreActionStore;
                if(!s.highColor||!s.highAttributes)return false;
            }
        }
        HG_StartupMark("gpu_ready");
        NSLog(@"HeartGold graphics: backend=%s GPU=%@ unified=%s render scale=%u raster=%ux%u per display tile attributes=%s",
            useTinygrad?"tinygrad":"metal",device.name,device.hasUnifiedMemory?"yes":"no",resolution.scale,
            resolution.rasterWidth(),resolution.rasterHeight(),memoryless?"memoryless":"private");
        ready=true;return true;

    }
    bool prepareLighting(id<MTLCommandBuffer> command,Slot &slot) {
        slot.lighting=false;
        if(!raytracedLighting)return true;
        size_t count=0;const HG_LightSurface *surfaces=HG_LightingPending(&count);
        if(count>HG_LIGHT_SURFACES) {
            NSLog(@"Ray-traced lighting source geometry exceeded %zu surfaces",HG_LIGHT_SURFACES);return false;
        }
        if(!count)return true;
        if(!slot.lightSurfaces) {
            slot.lightSurfaces=buffer(sizeof(HG_LightSurface)*HG_LIGHT_SURFACES);
            slot.lightTriangles=buffer(sizeof(HG_LightTriangle)*HG_LIGHT_SURFACES*2);
            slot.rayVertices=buffer(sizeof(simd_float4)*HG_LIGHT_SURFACES*6);
            slot.lightParameters=buffer(sizeof(LightingParameters));
        }
        if(!slot.lightSurfaces||!slot.lightTriangles||!slot.rayVertices||!slot.lightParameters)return false;
        std::memcpy(slot.lightSurfaces.contents,surfaces,sizeof(*surfaces)*count);
        auto *triangles=(HG_LightTriangle *)slot.lightTriangles.contents;
        auto *positions=(simd_float4 *)slot.rayVertices.contents;
        size_t used=0;
        for(size_t i=0;i<count;++i) {
            const auto &s=surfaces[i];uint32_t polygon=s.flags[1];
            if(!s.flags[7] || ((polygon>>16)&31)!=31 || ((polygon>>4)&3)==3)continue;
            for(unsigned j=1;j+1<s.flags[6];++j) {
                simd_float3 a=s.position[0].xyz,b=s.position[j].xyz,c=s.position[j+1].xyz;
                simd_float3 n=simd_cross(b-a,c-a);
                if(simd_dot(n,n)<1e-12f)continue;
                triangles[used]={(uint32_t)i,0,j,j+1};
                positions[used*3]=s.position[0];positions[used*3+1]=s.position[j];positions[used*3+2]=s.position[j+1];
                ++used;
            }
        }
        if(!used)return true;
        auto *geometry=[MTLAccelerationStructureTriangleGeometryDescriptor descriptor];
        geometry.vertexBuffer=slot.rayVertices;geometry.vertexStride=sizeof(simd_float4);
        geometry.vertexFormat=MTLAttributeFormatFloat3;geometry.triangleCount=used;geometry.opaque=YES;
        auto *description=[MTLPrimitiveAccelerationStructureDescriptor descriptor];
        description.geometryDescriptors=@[geometry];
        MTLAccelerationStructureSizes sizes=[device accelerationStructureSizesWithDescriptor:description];
        if(sizes.accelerationStructureSize>slot.raySceneBytes) {
            if(slot.rayScene)stats.allocated_bytes-=slot.rayScene.size;
            slot.rayScene=[device newAccelerationStructureWithSize:sizes.accelerationStructureSize];
            if(!slot.rayScene)return false;
            slot.raySceneBytes=sizes.accelerationStructureSize;stats.allocated_bytes+=slot.rayScene.size;
        }
        if(sizes.buildScratchBufferSize>slot.rayScratchBytes) {
            if(slot.rayScratch){stats.allocated_bytes-=slot.rayScratch.allocatedSize;--stats.buffers;}
            slot.rayScratch=buffer(sizes.buildScratchBufferSize);slot.rayScratchBytes=sizes.buildScratchBufferSize;
        }
        if(!slot.rayScene||!slot.rayScratch)return false;
        id<MTLAccelerationStructureCommandEncoder> enc=[command accelerationStructureCommandEncoder];
        if(!enc)return false;
        [enc buildAccelerationStructure:slot.rayScene descriptor:description scratchBuffer:slot.rayScratch scratchBufferOffset:0];
        [enc endEncoding];
        *(LightingParameters *)slot.lightParameters.contents={(uint32_t)count,(uint32_t)used,
            lightingSamples,1,shadowSamples,shadowRadius,{0,0}};
        slot.lighting=true;
        return true;
    }
    bool enhancedResources(bool attributes,bool resolved) {
        auto *t=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG32Uint
            width:resolution.rasterWidth() height:resolution.rasterHeight() mipmapped:NO];
        t.storageMode=MTLStorageModePrivate;
        t.usage=MTLTextureUsageRenderTarget|MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
        if(attributes&&!enhancedStoredAttributes)enhancedStoredAttributes=texture(t);
        t.pixelFormat=MTLPixelFormatRGBA8Unorm;t.usage=MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
        if(resolved&&!enhancedResolved)enhancedResolved=texture(t);
        return (!attributes||enhancedStoredAttributes)&&(!resolved||enhancedResolved);
    }
    bool initializeComposition(const uint8_t *const layers[18]) {
        if(!arguments) {
            arguments=buffer(layerEncoder.encodedLength);lines=buffer(sizeof(HG_G2Scanline)*192);
            output=buffer(screenBytes);parameters=buffer(512);
            auto *t=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:256 height:384 mipmapped:NO];
            t.storageMode=MTLStorageModeShared;t.usage=MTLTextureUsageShaderRead;
            outputTexture=[output newTextureWithDescriptor:t offset:0 bytesPerRow:1024];
            if(outputTexture)++stats.textures;
            presentPass=[MTLRenderPassDescriptor renderPassDescriptor];
            presentPass.colorAttachments[0].loadAction=MTLLoadActionClear;
            presentPass.colorAttachments[0].storeAction=MTLStoreActionStore;
            presentPass.colorAttachments[0].clearColor=MTLClearColorMake(0,0,0,1);
        }
        if(!arguments||!lines||!output||!parameters||!outputTexture)return false;
        [layerEncoder setArgumentBuffer:arguments offset:0];
        for(unsigned i=0;i<18;++i) {
            if(!layers[i])return false;
            size_t offset=(uintptr_t)layers[i]%getpagesize();
            if(layerAddresses[i]!=layers[i]) {
                layerViews[i]=view(layers[i],screenBytes,offset);if(!layerViews[i])return false;
                layerAddresses[i]=layers[i];
                [layerEncoder setBuffer:layerViews[i] offset:offset atIndex:i];
            }
        }
        return true;
    }
    int encodeMaterializedPresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination,bool oracle=false) {
        if(!command||!destination||!outputTexture||frameOpen)return 0;
        if(!displayOutput) {
            displayOutput=buffer(screenBytes*resolution.scale*resolution.scale);
            if(!displayOutput)return 0;
            auto *t=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                width:256*resolution.scale height:384*resolution.scale mipmapped:NO];
            t.storageMode=MTLStorageModeShared;t.usage=MTLTextureUsageShaderRead;
            displayTexture=[displayOutput newTextureWithDescriptor:t offset:0 bytesPerRow:1024*resolution.scale];
            if(displayTexture)++stats.textures;
        }
        if(!displayOutput||!displayTexture)return 0;
        auto enc=[command computeCommandEncoder];if(!enc)return 0;
        [enc setComputePipelineState:oracle?composeReference:compose];[enc setBuffer:arguments offset:0 atIndex:0];
        [enc setBuffer:output offset:0 atIndex:4];
        [enc setBuffer:lines offset:0 atIndex:1];[enc setBuffer:displayOutput offset:0 atIndex:2];
        [enc setBuffer:parameters offset:256 atIndex:3];[enc setTexture:presentationTexture atIndex:0];
        for(auto view:layerViews)[enc useResource:view usage:MTLResourceUsageRead];
        [enc dispatchThreads:MTLSizeMake(256*resolution.scale,384*resolution.scale,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];
        [enc endEncoding];return encodePresentation(command,destination,true);
    }
    bool encodePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination,bool reference=false) {
        if(!command||!destination||destination.pixelFormat!=MTLPixelFormatBGRA8Unorm||!outputTexture)return false;
        double scale=std::min(destination.width/256.,destination.height/384.);
        // Small internal images are cheaper to composite once and magnify.
        if(!reference && resolution.scale>1 && submitted && scale>resolution.scale)
            return encodeMaterializedPresentation(command,destination);
        if(!presentationLogged) {
            NSLog(@"HeartGold presentation: %lux%lu drawable; %s compositor; scene texture %lux%lu",
                (unsigned long)destination.width,(unsigned long)destination.height,reference?"materialized":"direct",
                (unsigned long)presentationTexture.width,(unsigned long)presentationTexture.height);
            presentationLogged=true;
        }
        presentPass.colorAttachments[0].texture=destination;


        id<MTLRenderCommandEncoder> enc=[command renderCommandEncoderWithDescriptor:presentPass];
        presentPass.colorAttachments[0].texture=nil; // Do not retain a drawable between frames.
        if(!enc)return false;

        [enc setViewport:MTLViewport{(destination.width-256*scale)/2,(destination.height-384*scale)/2,256*scale,384*scale,0,1}];
        if(resolution.scale>1 && !reference) {
            [enc setRenderPipelineState:directPresent];
            [enc setFragmentBuffer:arguments offset:0 atIndex:0];[enc setFragmentBuffer:lines offset:0 atIndex:1];
            [enc setFragmentBuffer:output offset:0 atIndex:2];[enc setFragmentBuffer:parameters offset:256 atIndex:3];
            [enc setFragmentTexture:presentationTexture atIndex:0];
            for(auto view:layerViews)[enc useResource:view usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
        } else {
            [enc setRenderPipelineState:present];[enc setFragmentTexture:reference?displayTexture:outputTexture atIndex:0];
        }

        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];[enc endEncoding];
        return true;
    }
};
Renderer &renderer() {
    // CPU geometry arenas can exist without initializing a Metal device.
    static Renderer instance;return instance;
}
bool validFrame(const G3NativeVertex *v,size_t vc,const HG_G3Draw *d,size_t dc,
                const uint8_t *vram,size_t bytes,const HG_G3Registers *regs) {
    if((vc&&!v)||(dc&&!d)||!vram||bytes!=vramBytes||!regs||vc>vertexCapacity||dc>drawCapacity)return false;
    for(size_t i=0;i<dc;++i)
        if((((d[i].polygon>>16)&31)&&d[i].count%3)||d[i].first>vc||d[i].count>vc-d[i].first)return false;
    return true;
}
int submit(const G3NativeVertex *v,size_t vc,const HG_G3Draw *d,size_t dc,
           const uint8_t *vram,size_t bytes,const HG_G3Registers *regs,bool shared) {
    if(!validFrame(v,vc,d,dc,vram,bytes,regs))return 0;
    @autoreleasepool {
        Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
        if(!r.initialize())return 0;
        Slot &s=r.slots[r.next];if(!completed(s.command))return 0;
        id<MTLBuffer> vertices=s.vertices,draws=s.draws,texture=s.vram;
        Arena *va=nullptr,*da=nullptr;
        if(shared) {
            va=r.arena(v);da=r.arena(d);
            if(!va||!da||va->kind!=HG_VERTEX_ARENA||da->kind!=HG_DRAW_ARENA||vc*sizeof(*v)>va->size||dc*sizeof(*d)>da->size)return 0;
            if(!r.finishReads())return 0;
            for(Arena *a:{va,da})if(!a->view) {
                size_t offset=0;a->view=r.view(a->cpu,a->size,offset);
                if(!a->view||offset)return 0;
            }
            if(!r.sharedVRAM) {
                size_t offset=0;r.sharedVRAM=r.view(vram,bytes,offset);
                // The SDK VRAM array may start within a VM page.
                if(!r.sharedVRAM)return 0;r.vramAddress=vram;
            }
            if(r.vramAddress!=vram)return 0;
            vertices=va->view;draws=da->view;texture=r.sharedVRAM;
        } else {
            // Only compatibility/readback callers require copied snapshots.
            // The normal native path never reserves duplicate upload storage.
            if(!s.vertices)s.vertices=r.buffer(vertexCapacity*sizeof(G3NativeVertex));
            if(!s.draws)s.draws=r.buffer(drawCapacity*sizeof(HG_G3Draw));
            if(!s.vram)s.vram=r.buffer(vramBytes);
            vertices=s.vertices;draws=s.draws;texture=s.vram;
            if(!vertices||!draws||!texture)return 0;
            if(vc){std::memcpy(vertices.contents,v,vc*sizeof(*v));r.stats.vertex_copy_bytes+=vc*sizeof(*v);}
            if(dc){std::memcpy(draws.contents,d,dc*sizeof(*d));r.stats.draw_copy_bytes+=dc*sizeof(*d);}
            bool textured=(s_reg_G3X_DISP3DCNT&(1<<14))!=0;
            for(size_t i=0;i<dc;++i)textured|=(d[i].control&1)&&((d[i].texture>>26)&7);
            if(textured) {
                const size_t offsets[]={0,0x20000,0x40000,0x60000,0x80000,0x90000,0x94000};
                const size_t sizes[]={0x20000,0x20000,0x20000,0x20000,0x10000,0x4000,0x4000};
                for(unsigned b=0;b<7;++b)if((regs->banks[b]&0x87)==0x83) {
                    std::memcpy((uint8_t *)texture.contents+offsets[b],vram+offsets[b],sizes[b]);r.stats.vram_copy_bytes+=sizes[b];
                }
            }
        }
        auto *state=(MetalRegisters *)s.registers.contents;
        if(&state->ds!=regs)state->ds=*regs;
        const uint32_t edge[]={s_reg_G3X_EDGE_COLOR_0,s_reg_G3X_EDGE_COLOR_1,s_reg_G3X_EDGE_COLOR_2,s_reg_G3X_EDGE_COLOR_3};
        for(unsigned i=0;i<4;++i){state->edges[i*2]=edge[i]&65535;state->edges[i*2+1]=edge[i]>>16;}
        state->control=s_reg_G3X_DISP3DCNT;state->image_offset=s_reg_G3X_CLRIMAGE_OFFSET;
        // Native raster remains authoritative for hardware-visible readback.
        // Compatibility submissions retain their native-resolution contract.
        // No antialiasing, averaging, or reconstruction filter is applied.
        unsigned sceneScale=shared?r.resolution.scale:1;s.scale=sceneScale;
        // Raster writes already quantize to six-bit RGB / five-bit alpha.
        // Without fog/edge marking resolve is an exact identity; keep the
        // tile-local depth/ID state for draw ordering, but do not spill it.
        s.highNeedsResolve=(state->control&(32|128))!=0;

        id<MTLCommandBuffer> command=[r.queue commandBuffer];if(!command)return 0;
        s.lighting=false;
        if(shared && !r.prepareLighting(command,s))return 0;
        auto encodeScene=[&](unsigned scale) -> bool {
            bool enhanced=scale>1;
            bool lit=enhanced&&s.lighting;
            bool transient=enhanced && r.memoryless && !s.highNeedsResolve && !(state->control&(1<<14));
            if(enhanced && !r.enhancedResources(!transient,s.highNeedsResolve))return false;
            id<MTLTexture> color=enhanced?s.highColor:s.color;
            id<MTLTexture> attributes=enhanced?(transient?s.highAttributes:r.enhancedStoredAttributes):s.attributes;
            id<MTLTexture> target=enhanced?r.enhancedResolved:s.target;

            MTLRenderPassDescriptor *pass=enhanced?s.highPass:s.pass;
            pass.colorAttachments[1].texture=attributes;
            uint32_t clear=regs->clear_color,z=regs->clear_depth&32767;
            auto rgb6=[](uint32_t c){return c?(c*2+1)/63.:0.;};
            pass.colorAttachments[0].clearColor=MTLClearColorMake(rgb6(clear&31),rgb6((clear>>5)&31),rgb6((clear>>10)&31),((clear>>16)&31)/31.);
            pass.colorAttachments[1].clearColor=MTLClearColorMake((z<<9)+(z==32767?511:0),((clear>>24)&63)|(64<<6)|(((clear>>15)&1)<<13),0,0);
            pass.colorAttachments[0].loadAction=pass.colorAttachments[1].loadAction=MTLLoadActionClear;
            pass.colorAttachments[1].storeAction=(enhanced&&!s.highNeedsResolve)?MTLStoreActionDontCare:MTLStoreActionStore;


            size_t textureOffset=shared?(uintptr_t)vram%getpagesize():0;
            if(state->control&(1<<14)) {
                id<MTLComputeCommandEncoder> enc=[command computeCommandEncoder];if(!enc)return 0;
                [enc setComputePipelineState:r.clearImage];[enc setBuffer:s.registers offset:0 atIndex:0];[enc setBuffer:texture offset:textureOffset atIndex:1];
                [enc setTexture:color atIndex:0];[enc setTexture:attributes atIndex:1];
                [enc dispatchThreads:MTLSizeMake(256*scale,192*scale,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];[enc endEncoding];
                pass.colorAttachments[0].loadAction=pass.colorAttachments[1].loadAction=MTLLoadActionLoad;
            }
            id<MTLRenderCommandEncoder> enc=[command renderCommandEncoderWithDescriptor:pass];if(!enc)return 0;
            [enc setScissorRect:MTLScissorRect{0,0,256*scale,192*scale}];
            [enc setCullMode:MTLCullModeNone];[enc setRenderPipelineState:r.raster];
            [enc setVertexBuffer:vertices offset:0 atIndex:0];[enc setVertexBuffer:draws offset:0 atIndex:1];
            [enc setFragmentBuffer:draws offset:0 atIndex:1];[enc setFragmentBuffer:texture offset:textureOffset atIndex:2];
            [enc setFragmentBuffer:s.registers offset:0 atIndex:3];
            if(lit) {
                [enc setVertexBuffer:s.lightSurfaces offset:0 atIndex:4];
                [enc setVertexBuffer:s.lightParameters offset:0 atIndex:7];
                [enc setFragmentBuffer:s.lightSurfaces offset:0 atIndex:4];
                [enc setFragmentBuffer:s.lightTriangles offset:0 atIndex:5];
                [enc setFragmentAccelerationStructure:s.rayScene atBufferIndex:6];
                [enc setFragmentBuffer:s.lightParameters offset:0 atIndex:7];
            }
            for(size_t i=0;i<dc;++i) {
                unsigned x=d[i].viewport&255,y=(d[i].viewport>>8)&255,x2=(d[i].viewport>>16)&255,y2=d[i].viewport>>24;
                unsigned w=(x2-x+1)&511,h=(y2-y+1)&255;if(!w||!h)continue;
                [enc setViewport:MTLViewport{double(x*scale),(192.-double(y+h))*scale,double(w*scale),double(h*scale),0,1}];
                if((d[i].polygon>>16)&31) {
                    [enc setRenderPipelineState:lit?r.litRaster:r.raster];
                    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:d[i].first vertexCount:d[i].count instanceCount:1 baseInstance:i];
                } else if(d[i].count>1) {
                    [enc setRenderPipelineState:r.wire];
                    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6 instanceCount:d[i].count-1 baseInstance:i<<16];
                }
            }
            [enc endEncoding];
            if(enhanced) {
                if(transient)++r.stats.memoryless_frames;else ++r.stats.stored_attribute_frames;
                if(!s.highNeedsResolve)return true;
                if(r.useTinygrad) {
                    if(!r.tinygrad.encode(command,color,attributes,target,s.registers))return false;
                    ++r.stats.tinygrad_dispatches;return true;
                }
            }

            id<MTLComputeCommandEncoder> post=[command computeCommandEncoder];if(!post)return 0;
            [post setComputePipelineState:r.resolve];[post setTexture:color atIndex:0];[post setTexture:attributes atIndex:1];
            [post setTexture:target atIndex:2];[post setBuffer:s.registers offset:0 atIndex:0];
            // g3_resolve shares an 18x10 attribute halo across each 16x8 tile.
            [post dispatchThreads:MTLSizeMake(256*scale,192*scale,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];[post endEncoding];
            return true;
        };
        if(!encodeScene(1) || (sceneScale>1 && !encodeScene(sceneScale)))return 0;
        if(shared&&vc&&dc&&!r.geometryLogged) {
            r.presentationLogged=false;r.geometryLogged=true;
            NSLog(@"HeartGold first nonempty GX submission: %zu vertices, %zu draws; actual raster %ux%u; native readback remains 256x192",vc,dc,256*sceneScale,192*sceneScale);
        }
        s.command=command;

        if(shared){va->consumer=da->consumer=r.sharedReads=command;++r.stats.shared_submissions;}
        [command commit];r.last=r.next;r.next=(r.next+1)%3;++r.submitted;return 1;
    }
}
const uint8_t *endFrame(bool present,id<MTLTexture> offscreen) {
    @autoreleasepool {
        Renderer &r=renderer();std::unique_lock<std::mutex> lock(r.mutex);
        if(!r.frameOpen||r.frameOwner!=std::this_thread::get_id())return nullptr;
        const auto cpuStart=std::chrono::steady_clock::now();
        r.frameOpen=false;
        id<MTLCommandBuffer> command=[r.queue commandBuffer];
        if(!command)return nullptr;
        Slot &scene=r.slots[r.last];
        id<MTLTexture> source=scene.scale>1?(scene.highNeedsResolve?r.enhancedResolved:scene.highColor):scene.target;

        auto compose=[&](unsigned scale,id<MTLBuffer> output,NSUInteger offset) {
            id<MTLTexture> input=scale==1?scene.target:source;
            auto *parameters=(ComposeParameters *)((uint8_t *)r.parameters.contents+offset);
            *parameters={uint32_t(r.submitted!=0),scale};
            id<MTLComputeCommandEncoder> enc=[command computeCommandEncoder];if(!enc)return false;
            [enc setComputePipelineState:r.compose];[enc setBuffer:r.arguments offset:0 atIndex:0];
            [enc setBuffer:r.output offset:0 atIndex:4];
            [enc setBuffer:r.lines offset:0 atIndex:1];[enc setBuffer:output offset:0 atIndex:2];
            [enc setBuffer:r.parameters offset:offset atIndex:3];[enc setTexture:input atIndex:0];
            for(auto view:r.layerViews)[enc useResource:view usage:MTLResourceUsageRead];
            [enc dispatchThreads:MTLSizeMake(256*scale,384*scale,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];[enc endEncoding];return true;
        };
        // Native output serves diagnostics/capture and logical UI reuse.
        // Presentation keeps enhanced samples through the final blend.
        if(!compose(1,r.output,0))return nullptr;
        *(ComposeParameters *)((uint8_t *)r.parameters.contents+256)={uint32_t(r.submitted!=0),r.resolution.scale};
        r.presentationTexture=source;

        id<CAMetalDrawable> drawable=present?HG_RuntimeNextMetalDrawable(r.device):nil;
        id<MTLTexture> destination=drawable?drawable.texture:offscreen;
        if(destination && !r.encodePresentation(command,destination))return nullptr;
        if(drawable){[command presentDrawable:drawable];++r.stats.presented_frames;}
        r.composition=command;[command commit];
        // One handoff at the frame boundary protects the borrowed SDK layers;
        // there are no per-polygon waits or CPU framebuffer transfers.
        if(!completed(command))return nullptr;
        // GPU command intervals can overlap, even on one ordered queue.
        // Report their elapsed span rather than double-counting overlap. A
        // frame reusing the previous scene must not count its old timestamps.
        bool newScene=r.submitted && r.submitted!=r.measuredSubmission;
        r.measuredSubmission=r.submitted;
        r.stats.scene_gpu_ms=newScene?1000*(scene.command.GPUEndTime-scene.command.GPUStartTime):0;
        r.stats.composition_gpu_ms=1000*(command.GPUEndTime-command.GPUStartTime);
        double first=newScene?std::min(scene.command.GPUStartTime,command.GPUStartTime):command.GPUStartTime;
        double last=newScene?std::max(scene.command.GPUEndTime,command.GPUEndTime):command.GPUEndTime;
        r.stats.gpu_frame_ms=std::max(0.,1000*(last-first));


        r.stats.cpu_frame_ms=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-cpuStart).count();
        r.sharedReads=nil; // This command follows the 3D consumer on the same queue.
        const auto *pixels=(const uint8_t *)r.output.contents;
        lock.unlock();if(present)HG_RuntimeFinishMetalFrame(pixels);
        return pixels;
    }
}
}

extern "C" void *HG_GraphicsAllocateArena(size_t bytes,HG_GraphicsArenaKind kind) {
    if(kind!=HG_VERTEX_ARENA&&kind!=HG_DRAW_ARENA)return nullptr;
    size_t capacity=kind==HG_VERTEX_ARENA?vertexCapacity*sizeof(G3NativeVertex):drawCapacity*sizeof(HG_G3Draw);
    if(!bytes||bytes>capacity)return nullptr;
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
    unsigned begin=kind==HG_VERTEX_ARENA?0:2;
    for(unsigned i=begin;i<begin+2;++i)if(!r.arenas[i].cpu) {
        void *memory=nullptr;size_t pages=getpagesize(),size=(capacity+pages-1)/pages*pages;
        if(posix_memalign(&memory,pages,size))return nullptr;
        r.arenas[i].cpu=memory;r.arenas[i].size=size;r.arenas[i].kind=kind;++r.stats.arenas;return memory;
    }
    return nullptr;
}
extern "C" void HG_GraphicsReleaseArena(void *) { /* Fixed process-lifetime storage. */ }
extern "C" int HG_GraphicsWaitArena(const void *address) {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
    Arena *a=r.arena(address);return !a||completed(a->consumer);
}
extern "C" int HG_GraphicsFinishReads() {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);return r.finishReads();
}
extern "C" HG_G3Registers *HG_G3BeginSharedRegisters() {
    @autoreleasepool {
        Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
        if(!r.initialize()||!r.finishReads()||!completed(r.slots[r.next].command))return nullptr;
        return &((MetalRegisters *)r.slots[r.next].registers.contents)->ds;
    }
}
extern "C" HG_GraphicsMemoryStats HG_GraphicsGetMemoryStats() {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
    auto stats=r.stats;stats.render_scale=r.resolution.scale;stats.raster_width=r.resolution.rasterWidth();stats.raster_height=r.resolution.rasterHeight();stats.texture_borrowed=r.sharedReads!=nil;return stats;
}
extern "C" int HG_G3Submit(const G3NativeVertex *v,size_t vc,const HG_G3Draw *d,size_t dc,const uint8_t *vram,size_t bytes,const HG_G3Registers *regs) {
    return submit(v,vc,d,dc,vram,bytes,regs,false);
}
extern "C" int HG_G3SubmitShared(const G3NativeVertex *v,size_t vc,const HG_G3Draw *d,size_t dc,const uint8_t *vram,size_t bytes,const HG_G3Registers *regs) {
    return submit(v,vc,d,dc,vram,bytes,regs,true);
}
extern "C" uint64_t HG_G3SubmittedFrames() {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);return r.submitted;
}
extern "C" int HG_G3Readback(uint8_t *rgba,size_t stride) {
    if(!rgba||stride<1024||stride>SIZE_MAX/192)return 0;
    @autoreleasepool {
        Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
        if(!r.submitted||!completed(r.slots[r.last].command))return 0;
        Slot &s=r.slots[r.last];
        [r.slots[r.last].target getBytes:rgba bytesPerRow:stride fromRegion:MTLRegionMake2D(0,0,256,192) mipmapLevel:0];
        r.stats.output_copy_bytes+=256*192*4;return 1;
    }
}
extern "C" HG_G2Scanline *HG_G2BeginFrame(const uint8_t *const layers[18]) {
    if(!layers)return nullptr;
    @autoreleasepool {
        Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
        if(r.frameOpen||!r.initialize()||!completed(r.composition)||!r.initializeComposition(layers))return nullptr;
        r.frameOwner=std::this_thread::get_id();r.frameOpen=true;
        return (HG_G2Scanline *)r.lines.contents;
    }
}
extern "C" const uint8_t *HG_G2EndFrame(int present) {return endFrame(present!=0,nil);}
const uint8_t *HG_G2EndFrameToTexture(id<MTLTexture> destination) {return endFrame(false,destination);}
int HG_G2EncodePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination) {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);return r.encodePresentation(command,destination);
}
extern "C" int HG_G2Compose(const uint8_t *const layers[18],const HG_G2Scanline lines[192],uint8_t *rgba,size_t stride) {
    if(!lines||!rgba||stride<1024||stride>SIZE_MAX/384)return 0;
    HG_G2Scanline *shared=HG_G2BeginFrame(layers);if(!shared)return 0;
    if(shared!=lines)std::memcpy(shared,lines,sizeof(HG_G2Scanline)*192);
    const uint8_t *pixels=HG_G2EndFrame(0);if(!pixels)return 0;
    for(unsigned y=0;y<384;++y)std::memcpy(rgba+y*stride,pixels+y*1024,1024);
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
    r.stats.scanline_copy_bytes+=sizeof(HG_G2Scanline)*192;r.stats.output_copy_bytes+=screenBytes;return 1;
}

int HG_G2EncodeReferencePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination) {
    Renderer &r=renderer();std::lock_guard<std::mutex> lock(r.mutex);
    return r.encodeMaterializedPresentation(command,destination,true);
}
