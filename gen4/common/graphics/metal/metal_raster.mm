// SPDX-License-Identifier: MIT
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "../graphics_memory.h"
#include "hg_ds_graphics_shader.h"

id<MTLLibrary> HG_MetalLibrary(id<MTLDevice> device, NSError **error)
{
    // Compile the embedded source with the system Metal runtime. This also
    // works with Apple's Command Line Tools, which omit the offline compiler.
    MTLCompileOptions *options = [MTLCompileOptions new];
    options.languageVersion = MTLLanguageVersion3_1;
    options.fastMathEnabled = NO;
    return [device newLibraryWithSource:[NSString stringWithUTF8String:shader] options:options error:error];
}

struct HG_Raster : RasterExtent {
    id<MTLDevice> device;
    id<MTLCommandQueue> queue;
    id<MTLTexture> target;
    id<MTLRenderPipelineState> pipeline;
};

static bool failure(NSString *context, NSError *error = nil)
{
    fprintf(stderr, "Gen 4 Metal: %s%s%s\n", context.UTF8String, error ? ": " : "",
            error ? error.localizedDescription.UTF8String : "");
    return false;
}

static bool initialize(HG_Raster *raster)
{
    id<MTLDevice> device = raster->device = MTLCreateSystemDefaultDevice();
    if (!device)
        return failure(@"No Metal device");
    raster->queue = [device newCommandQueue];
    if (!raster->queue)
        return failure(@"Could not create command queue");

    NSError *error = nil;
    id<MTLLibrary> library = HG_MetalLibrary(device, &error);
    if (!library)
        return failure(@"Could not load Metal shader library", error);
    MTLRenderPipelineDescriptor *descriptor = [MTLRenderPipelineDescriptor new];
    descriptor.vertexFunction = [library newFunctionWithName:@"hg_vertex"];
    descriptor.fragmentFunction = [library newFunctionWithName:@"hg_fragment"];
    if (!descriptor.vertexFunction || !descriptor.fragmentFunction)
        return failure(@"Metal shader entry point missing");
    descriptor.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    raster->pipeline = [device newRenderPipelineStateWithDescriptor:descriptor error:&error];
    if (!raster->pipeline)
        return failure(@"Metal pipeline creation failed", error);

    MTLTextureDescriptor *texture = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
        width:raster->width height:raster->height mipmapped:NO];
    texture.storageMode = MTLStorageModeShared;
    texture.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    raster->target = [device newTextureWithDescriptor:texture];
    return raster->target != nil || failure(@"Metal texture allocation failed");
}

HG_Raster *HG_RasterCreate(uint32_t width, uint32_t height)
{
    @autoreleasepool {
        return RasterExtent::create(width, height, initialize);
    }
}

void HG_RasterDestroy(HG_Raster *raster)
{
    delete raster;
}

int HG_RasterDrawClipTriangles(HG_Raster *raster, const HG_ClipVertex *vertices,
                               size_t count, uint8_t *rgba, size_t row_stride)
{
    if (!raster || !raster->accepts(vertices, count, rgba, row_stride))
        return 0;
    @autoreleasepool {
        id<MTLBuffer> verticesBuffer = nil;
        if (count) {
            verticesBuffer = [raster->device newBufferWithBytes:vertices
                                                         length:count * sizeof(*vertices)
                                                        options:MTLResourceStorageModeShared];
            if (!verticesBuffer)
                return failure(@"Metal vertex-buffer allocation failed");
        }
        id<MTLCommandBuffer> command = [raster->queue commandBuffer];
        if (!command)
            return failure(@"Metal command-buffer allocation failed");
        MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
        pass.colorAttachments[0].texture = raster->target;
        pass.colorAttachments[0].loadAction = MTLLoadActionClear;
        pass.colorAttachments[0].storeAction = MTLStoreActionStore;
        pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
        id<MTLRenderCommandEncoder> encoder = [command renderCommandEncoderWithDescriptor:pass];
        if (!encoder)
            return failure(@"Metal render encoder creation failed");
        if (count) {
            [encoder setRenderPipelineState:raster->pipeline];
            [encoder setCullMode:MTLCullModeNone];
            [encoder setVertexBuffer:verticesBuffer offset:0 atIndex:0];
            [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:count];
        }
        [encoder endEncoding];
        [command commit];
        [command waitUntilCompleted];
        if (command.status != MTLCommandBufferStatusCompleted)
            return failure(@"Metal frame did not complete", command.error);
        MTLRegion region = MTLRegionMake2D(0, 0, raster->width, raster->height);
        [raster->target getBytes:rgba bytesPerRow:row_stride fromRegion:region mipmapLevel:0];
        return 1;
    }
}
