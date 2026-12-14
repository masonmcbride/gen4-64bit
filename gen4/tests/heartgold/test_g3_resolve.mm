/* Compare tiled Metal edge resolution against an independent integer oracle. */
#import <Metal/Metal.h>
#include <ntr_host.h>
#include "hg_ds_graphics_shader.h"
#include <array>
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <vector>
#include <cstdlib>
#include <cstring>
#include "../../common/graphics/metal/tinygrad_runtime.h"

struct Registers { HG_G3Registers ds;uint32_t edges[8],control,image_offset; };
static_assert(sizeof(Registers)==344);
using Color=std::array<uint8_t,4>;
using Attribute=std::array<uint32_t,4>;
static uint32_t seed=0x319afe67;
static uint32_t random32(){seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;return seed;}
static uint8_t packed(unsigned value,unsigned maximum){return (value*255+maximum/2)/maximum;}

int main() {
    @autoreleasepool {
        auto device=MTLCreateSystemDefaultDevice();assert(device);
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
    }
}
