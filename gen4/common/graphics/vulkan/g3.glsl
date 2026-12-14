/* SPDX-License-Identifier: MIT */
// Nintendo DS geometry and pixel rules from ds_graphics.metal.
struct Vertex { ivec4 position; ivec4 color; ivec2 texcoord; ivec2 reserved; };
struct Draw { uint first,count,polygon,texture,palette,viewport,control,wbuffer; };
struct Registers { uint clear_color,clear_depth,banks[7],toon[32],alpha_ref,fog_color,fog_offset,fog[32],edges[8],control,image_offset; };
struct Pixel { uint color, depth, attributes; };
layout(std430, set=0, binding=0) readonly buffer Vertices { Vertex vertices[]; };
layout(std430, set=0, binding=1) readonly buffer Draws { Draw draws[]; };
layout(std430, set=0, binding=2) readonly buffer TextureMemory { uint vram[]; };
layout(std430, set=0, binding=3) readonly buffer GraphicsRegisters { Registers regs; };
layout(std430, set=0, binding=4) coherent buffer Raster { Pixel raster[]; };
layout(std430, set=0, binding=5) writeonly buffer Output { uint pixels[]; };
layout(push_constant) uniform DrawParameters { uint width, height, drawIndex, wire; } params;
