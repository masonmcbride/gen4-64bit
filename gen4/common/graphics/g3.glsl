/* SPDX-License-Identifier: MIT */
#ifdef __METAL_VERSION__
using vec2 = float2;
using vec3 = float3;
using vec4 = float4;
using uvec3 = uint3;
using uvec4 = uint4;
#else

// Compile each stage against the same storage bindings and interpolants.
#ifdef GL_VERTEX_SHADER
#extension GL_EXT_shader_explicit_arithmetic_types_int64 : require
#elif defined(GL_FRAGMENT_SHADER)
#extension GL_ARB_fragment_shader_interlock : require
#endif

struct Vertex { ivec4 position; ivec4 color; ivec2 texcoord; ivec2 reserved; };
#endif
struct Draw { uint first,count,polygon,texture,palette,viewport,control,wbuffer; };
struct Registers { uint clear_color,clear_depth,banks[7],toon[32],alpha_ref,fog_color,fog_offset,fog[32],edges[8],control,image_offset; };
#ifndef __METAL_VERSION__
struct Pixel { uint color, depth, attributes; };
layout(std430, set=0, binding=0) readonly buffer Vertices { Vertex vertices[]; };
layout(std430, set=0, binding=1) readonly buffer Draws { Draw draws[]; };
layout(std430, set=0, binding=2) readonly buffer TextureMemory { uint vram[]; };
layout(std430, set=0, binding=3) readonly buffer GraphicsRegisters { Registers regs; };
layout(std430, set=0, binding=4) coherent buffer Raster { Pixel raster[]; };
layout(std430, set=0, binding=5) writeonly buffer Output { uint pixels[]; };
layout(push_constant) uniform DrawParameters { uint width, height, drawIndex, wire; } params;

#endif

#if defined(__METAL_VERSION__) || defined(GL_VERTEX_SHADER)
struct Projected { vec4 position; vec4 color; vec2 texcoord; float depth; uint edgeMask; };
Projected project_vertex(Vertex source, Draw draw) {
    // Quantize Z/W before screen interpolation. Preserve homogeneous X, Y
    // and W so subdivided terrain edges stay collinear through clipping.
    vec4 p=vec4(source.position)/4096.0f;
    float dsDepth=0.0f;
    if(draw.wbuffer==0u && source.position.w>0) {
        int64_t z=(int64_t(source.position.z)*0x4000l/int64_t(source.position.w)+0x3fffl)*0x200l;
        z=clamp(z,0l,0xffffffl);
        dsDepth=float(z);
        p.z=dsDepth/16777215.0f*p.w;
    } else p.z=(p.z+p.w)*0.5f;
    if(draw.wbuffer!=0u)p.z=float(uint(source.position.w)&0xffffffu)/16777215.0f*p.w;
#ifdef __METAL_VERSION__
    int3 rgb=source.color.rgb*2+select(int3(0),int3(1),source.color.rgb>0);
#else
    ivec3 rgb=source.color.rgb*2+ivec3(greaterThan(source.color.rgb,ivec3(0)));
#endif
    float alpha=((draw.polygon>>16)&31u)!=0u ? float(source.color.a)/31.0f : 1.0f;
    Projected result;
    result.position=p;
    result.color=vec4(vec3(rgb)/63.0f,alpha);
    result.texcoord=vec2(source.texcoord)/16.0f;
    result.depth=dsDepth;
    result.edgeMask=source.reserved.x!=0 ? uint(source.reserved.x)&7u : 7u;
    return result;
}

#endif

#ifndef GL_VERTEX_SHADER
// Vulkan binds the register file and VRAM globally. Metal passes them per draw.
#ifdef __METAL_VERSION__
struct TextureMemory {
    const device uchar *bytes;
    constant Registers &regs;
    bool cleanTreeGround;
    uint tree_ground_index(uint index, uint palette);
    vec4 texture_color(vec2 uv, Draw d);
    uint vram_byte(uint address) { return bytes[address]; }
#else
uint vram_byte(uint address) { return (vram[address>>2]>>((address&3u)*8u))&255u; }
#endif
uint texbyte(uint address) {
    address&=0x7ffff; uint value=0;
    for(uint bank=0;bank<4;++bank) {
        uint cfg=regs.banks[bank];
        if((cfg&0x87)==0x83 && (address>>17)==((cfg>>3)&3))value|=vram_byte(bank*0x20000+(address&0x1ffff));
    }
    return value;
}
uint texword(uint address) {
    return texbyte(address)|(texbyte(address+1)<<8);
}
uint palbyte(uint address) {
    uint value=0; address&=0x1ffff;
    if((regs.banks[4]&0x87)==0x83 && address<0x10000)value|=vram_byte(0x80000+address);
    for(uint b=5;b<7;++b) {
        uint cfg=regs.banks[b], slot=((cfg>>3)&1)*0x4000+((cfg>>4)&1)*0x10000;
        if((cfg&0x87)==0x83 && address>=slot && address<slot+0x4000)value|=vram_byte(0x90000+(b-5)*0x4000+address-slot);
    }
    return value;
}
uint palword(uint address) {
    return palbyte(address)|(palbyte(address+1)<<8);
}
#ifdef __METAL_VERSION__
};
#endif

uvec3 rgb5(uint c) { return uvec3(c&31,(c>>5)&31,(c>>10)&31); }
int wrap(int x,int size,bool repeat,bool flip) {
    if(!repeat)return clamp(x,0,size-1);
    if(flip && ((x&size)!=0))return size-1-(x&(size-1));
    return x&(size-1);
}
#ifdef __METAL_VERSION__
vec4 TextureMemory::texture_color(vec2 uv, Draw d) {
#else
vec4 texture_color(vec2 uv, Draw d) {
#endif
    uint format=(d.texture>>26)&7;
    if(format==0u || (d.control&1u)==0u)return vec4(1);
    int w=8<<((d.texture>>20)&7), h=8<<((d.texture>>23)&7);
    int x=wrap(int(floor(uv.x)),w,(d.texture&(1u<<16))!=0u,(d.texture&(1u<<18))!=0u);
    int y=wrap(int(floor(uv.y)),h,(d.texture&(1u<<17))!=0u,(d.texture&(1u<<19))!=0u);
    uint base=(d.texture&65535)*8, index=uint(y*w+x), color=0, alpha=31;
    uint palette=d.palette*(format==2?8:16), ci=0;
    bool color0=(d.texture&(1u<<29))!=0u;
    switch(format) {
    case 1: { uint b=texbyte(base+index); ci=b&31; alpha=(b>>5)*4+(b>>6); break; }
    case 2: ci=(texbyte(base+index/4)>>((index&3)*2))&3; if(ci==0u&&color0)alpha=0; break;
    case 3: ci=(texbyte(base+index/2)>>((index&1)*4))&15; if(ci==0u&&color0)alpha=0; break;
    case 4: ci=texbyte(base+index); if(ci==0u&&color0)alpha=0; break;
    case 5: {
        uint block=uint((y>>2)*(w>>2)+(x>>2));
        ci=(texbyte(base+block*4+(y&3))>>((x&3)*2))&3;
        uint desc=texword(0x20000+((base&0x40000)>>2)+((base&0x1ffff)>>1)+block*2);
        uint p=palette+(desc&0x3fff)*4, mode=desc>>14;
        uvec3 c0=rgb5(palword(p)),c1=rgb5(palword(p+2)),c;
        if(ci<2)c=ci!=0u?c1:c0;
        else if(mode==0) { if(ci==3){alpha=0;c=uvec3(0);}else c=rgb5(palword(p+4)); }
        else if(mode==1) { c=(c0+c1)/2; if(ci==3)alpha=0; }
        else if(mode==2)c=rgb5(palword(p+ci*2));
        else c=ci==2?(c0*5+c1*3)/8:(c0*3+c1*5)/8;
        return vec4(vec3(c)/31.0f,float(alpha)/31.0f);
    }
    case 6: { uint b=texbyte(base+index); ci=b&7; alpha=b>>3; break; }
    case 7: color=texword(base+index*2); alpha=((color&0x8000u)!=0u)?31:0; break;
    }
#ifdef __METAL_VERSION__
    if(cleanTreeGround && format==3 && ((d.texture>>20)&63)==18 && alpha)
        ci=tree_ground_index(ci,palette);
#endif
    if(format!=7)color=palword(palette+ci*2);
    return vec4(vec3(rgb5(color))/31.0f,float(alpha)/31.0f);
}
#ifdef __METAL_VERSION__
uvec3 expand5(uvec3 c) { return c*2+select(uvec3(0),uvec3(1),c>0); }
#else
uvec3 expand5(uvec3 c) { return c*2u+uvec3(greaterThan(c,uvec3(0))); }
uvec4 unpack_attributes(Pixel p) { return uvec4(p.depth,p.attributes&63u,(p.attributes>>6)&127u,(p.attributes>>13)&15u); }
uint pack_attributes(uvec4 a) { return a.y|(a.z<<6)|(a.w<<13); }
uint pack_color(uvec3 c,uint a) { return c.r|(c.g<<6)|(c.b<<12)|(a<<18); }
uvec3 unpack_color(uint c) { return uvec3(c,c>>6,c>>12)&63u; }
#endif

// The DS uses six-bit RGB and five-bit alpha on both renderers. A zero
// output alpha denotes rejection. Only the backend decides how to discard it.
struct FragmentResult { uvec4 rgba; uvec4 attributes; };
#ifdef __METAL_VERSION__
struct PixelRules {
    constant Registers &regs;
#endif
FragmentResult combine_texel(Draw d, vec4 tex, vec4 color, uvec4 destination,
                             uvec4 attributes, uint depth, bool perimeter) {
    FragmentResult result;
    result.rgba=uvec4(0u);
    result.attributes=attributes;
    uint mode=(d.polygon>>4)&3u,id=(d.polygon>>24)&63u;
    uvec3 tc=expand5(uvec3(round(tex.rgb*31.0f)));
    uvec3 vc=uvec3(round(clamp(color.rgb,0.0f,1.0f)*63.0f));
    uint ta=uint(round(tex.a*31.0f)),a=uint(round(color.a*31.0f));
    uvec3 c;
    if(mode==1u && (d.control&1u)!=0u && ((d.texture>>26)&7u)!=0u) {
        uint t6=ta!=0u ? ta*2u+1u : 0u;
        c=ta==0u ? vc : ta==31u ? tc : (tc*t6+vc*(63u-t6))/64u;
    } else {
        if(mode==2u) {
            uvec3 toon=expand5(rgb5(regs.toon[min(31u,vc.r>>1)]));
            c=((tc+1u)*(((d.control&2u)!=0u ? uvec3(vc.r) : toon)+1u)-1u)/64u;
            if((d.control&2u)!=0u)c=min(c+toon,uvec3(63));
        } else c=((tc+1u)*(vc+1u)-1u)/64u;
        a=((ta+1u)*(a+1u)-1u)/32u;
    }
    if(a<=((d.control&4u)!=0u ? regs.alpha_ref&31u : 0u))return result;
    bool translucent=a<31u;
    if(translucent && attributes.z==id)return result;
    uint oldAlpha=destination.a;
    if(translucent && (d.control&8u)!=0u && oldAlpha!=0u) {
        c=(c*(a+1u)+destination.rgb*(31u-a))/32u;
        a=max(a,oldAlpha);
    }
    uint fog=(d.polygon>>15)&1u;
    // Translucency preserves edge eligibility from the opaque surface.
    if(translucent || mode==3u) {
        attributes.z=id;
        attributes.w=(attributes.w&8u)|((attributes.w&1u)&fog)|2u;
    } else {
        attributes.y=id;attributes.z=64u;attributes.w=fog|(perimeter?8u:0u);
    }
    if(!translucent || (d.polygon&(1u<<11))!=0u)attributes.x=depth;
    result.rgba=uvec4(c,a);
    result.attributes=attributes;
    return result;
}

// Fog is applied once after transparency and edge marking.
uvec4 resolve_fog(uvec4 meta,uvec3 c,uint a) {
    if((regs.control&128u)!=0u && (meta.w&1u)!=0u) {
        uint step=0x400u>>((regs.control>>8)&15u);
        float index=step!=0u ? clamp((float(meta.x>>9)-float(regs.fog_offset&32767u))/float(step)-1.0f,0.0f,31.0f)
                             : ((meta.x>>9)>(regs.fog_offset&32767u) ? 31.0f : 0.0f);
        uint i=uint(index),j=min(i+1u,31u);
        uint f0=regs.fog[i]&127u,f1=regs.fog[j]&127u;
        f0+=uint(f0==127u);f1+=uint(f1==127u);
        uint density=uint(mix(float(f0),float(f1),fract(index)));
        if((regs.control&64u)==0u)c=(c*(128u-density)+expand5(rgb5(regs.fog_color))*density)/128u;
        a=(a*(128u-density)+((regs.fog_color>>16)&31u)*density)/128u;
    }
    return uvec4(c,a);
}
#ifdef __METAL_VERSION__
};
#endif
#endif

#ifndef __METAL_VERSION__
#ifndef GL_COMPUTE_SHADER
#ifdef GL_VERTEX_SHADER
#define VARYING out
#else
layout(pixel_interlock_ordered) in;
#define VARYING in
#endif
layout(location=0) VARYING vec4 color;
layout(location=1) VARYING vec2 texcoord;
layout(location=2) noperspective VARYING float dsDepth;
layout(location=3) noperspective VARYING vec3 triangle;
layout(location=4) flat VARYING uint edgeMask;
#endif

#ifdef GL_VERTEX_SHADER
void main() {
    Draw draw=draws[params.drawIndex];
    uint id=uint(gl_VertexIndex);
    Projected v;
    if(params.wire!=0u) {
        uint segment=uint(gl_InstanceIndex);
        Projected a=project_vertex(vertices[draw.first+segment],draw);
        Projected b=project_vertex(vertices[draw.first+segment+1u],draw);
        vec2 size=vec2((((draw.viewport>>16)&255u)-(draw.viewport&255u)+1u)&511u,
                       ((draw.viewport>>24)-((draw.viewport>>8)&255u)+1u)&255u);
        vec2 direction=(b.position.xy/b.position.w-a.position.xy/a.position.w)*size*0.5;
        float lengthSquared=dot(direction,direction);
        vec2 normal=lengthSquared>0.0 ? vec2(-direction.y,direction.x)/sqrt(lengthSquared) : vec2(0,1);
        const bool endpoint[6]=bool[6](false,false,true,false,true,true);
        const float side[6]=float[6](-1,1,1,-1,1,-1);
        v=endpoint[id] ? b : a;
        v.position.xy+=normal*side[id]/size*v.position.w;
    } else {
        v=project_vertex(vertices[id],draw);
        id-=draw.first;
    }
    gl_Position=v.position;
    color=v.color;
    texcoord=v.texcoord;
    dsDepth=v.depth;
    triangle=vec3(id%3u==0u,id%3u==1u,id%3u==2u);
    edgeMask=v.edgeMask;
}

#elif defined(GL_FRAGMENT_SHADER)
Pixel shade(Draw d, Pixel destination, vec3 step) {
    uvec4 attributes=unpack_attributes(destination);
    bvec3 border=lessThanEqual(triangle,step);
    bool perimeter=((d.polygon>>16)&31u)==0u ||
        (border.x && (edgeMask&1u)!=0u) || (border.y && (edgeMask&2u)!=0u) || (border.z && (edgeMask&4u)!=0u);
    uint depth=d.wbuffer!=0u ? uint(clamp(4096.0/gl_FragCoord.w,0.0,16777215.0))
                             : uint(round(clamp(dsDepth,0.0,16777215.0)));
    bool passes=(d.polygon&(1u<<14))!=0u ? abs(int(depth)-int(attributes.x))<=0x200 : depth<attributes.x;
    uint mode=(d.polygon>>4)&3u,id=(d.polygon>>24)&63u;
    if(mode==3u && id==0u) {
        if(!passes)attributes.w|=4u;
        return Pixel(destination.color,attributes.x,pack_attributes(attributes));
    }
    if(!passes || (mode==3u && ((attributes.w&4u)==0u || attributes.y==id)))return destination;
    vec4 tex=texture_color(texcoord,d);
    uvec4 previous=uvec4(unpack_color(destination.color),destination.color>>18);
    FragmentResult result=combine_texel(d,tex,color,previous,attributes,depth,perimeter);
    if(result.rgba.a==0u)return destination;
    return Pixel(pack_color(result.rgba.rgb,result.rgba.a),result.attributes.x,pack_attributes(result.attributes));
}

void main() {
    uint offset=uint(gl_FragCoord.y)*params.width+uint(gl_FragCoord.x);
    vec3 step=max(abs(dFdx(triangle)),abs(dFdy(triangle)));
    beginInvocationInterlockARB();
    if(!gl_HelperInvocation && uint(gl_FragCoord.x)<params.width && uint(gl_FragCoord.y)<params.height)
        raster[offset]=shade(draws[params.drawIndex],raster[offset],step);
    endInvocationInterlockARB();
}

#elif defined(GL_COMPUTE_SHADER)
layout(local_size_x=16, local_size_y=8) in;

Pixel clear_pixel(uvec2 p) {
    uint c=regs.clear_color,z=regs.clear_depth&32767u;
    uint fog=(c>>15)&1u,a=(c>>16)&31u;
    if((regs.control&(1u<<14))!=0u) {
        uint scale=params.width/256u;
        uvec2 samplePosition=(p/scale+uvec2(regs.image_offset&255u,regs.image_offset>>8))&255u;
        uint address=(samplePosition.y*256u+samplePosition.x)*2u;
        c=texword(0x40000u+address);
        uint d=texword(0x60000u+address);
        z=d&32767u;fog=d>>15;a=(c&0x8000u)!=0u ? 31u : 0u;
    }
    uint depth=(z<<9)+(z==32767u ? 511u : 0u);
    return Pixel(pack_color(expand5(rgb5(c)),a),depth,(regs.clear_color>>24)&63u|64u<<6|fog<<13);
}

uvec4 neighbor(ivec2 p) {
    if(p.x>=0 && p.y>=0 && p.x<int(params.width) && p.y<int(params.height))
        return unpack_attributes(raster[uint(p.y)*params.width+uint(p.x)]);
    uint z=regs.clear_depth&32767u;
    return uvec4((z<<9)+(z==32767u ? 511u : 0u),(regs.clear_color>>24)&63u,64u,0u);
}

uvec4 resolve(uvec2 p, Pixel pixel) {
    uvec4 meta=unpack_attributes(pixel);
    uvec3 c=unpack_color(pixel.color);
    uint a=pixel.color>>18;
    if((regs.control&32u)!=0u && (meta.w&8u)!=0u) {
        const ivec2 steps[4]=ivec2[4](ivec2(-1,0),ivec2(1,0),ivec2(0,-1),ivec2(0,1));
        for(uint i=0u;i<4u;++i) {
            uvec4 other=neighbor(ivec2(p)+steps[i]);
            if(meta.y!=other.y && meta.x<other.x) {
                c=expand5(rgb5(regs.edges[meta.y>>3]));
                break;
            }
        }
    }
    uvec4 rgba=resolve_fog(meta,c,a);
    c=(rgba.rgb*255u+31u)/63u;
    a=(rgba.a*255u+15u)/31u;
    return uvec4(c,a);
}

void main() {
    uvec2 p=gl_GlobalInvocationID.xy;
    // In the compute pass the draw index is zero for a clear, otherwise
    // it gives the side of the sample block for each output pixel.
    uint factor=params.drawIndex;
    if(factor==0u) {
        raster[p.y*params.width+p.x]=clear_pixel(p);
        return;
    }
    uvec4 color;
    if(factor==1u) {
        color=resolve(p,raster[p.y*params.width+p.x]);
    } else {
        // Apply fog and edge marking at raster resolution. Average in
        // premultiplied alpha so transparent texels don't tint the edges.
        uvec4 sum=uvec4(0);
        for(uint y=0u;y<factor;++y)for(uint x=0u;x<factor;++x) {
            uvec2 q=p*factor+uvec2(x,y);
            uvec4 s=resolve(q,raster[q.y*params.width+q.x]);
            sum+=uvec4(s.rgb*s.a,s.a);
        }
        uint count=factor*factor;
        color=uvec4((sum.rgb+sum.a/2u)/max(sum.a,1u),(sum.a+count/2u)/count);
    }
    pixels[p.y*(params.width/factor)+p.x]=color.r|(color.g<<8)|(color.b<<16)|(color.a<<24);
}
#endif
#endif
