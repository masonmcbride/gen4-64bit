/* SPDX-License-Identifier: MIT */
// Nintendo DS geometry and pixel rules from ds_graphics.metal.
#version 450
#extension GL_GOOGLE_include_directive : require
#extension GL_EXT_shader_explicit_arithmetic_types_int64 : require
#include "g3.glsl"

layout(location=0) out vec4 color;
layout(location=1) out vec2 texcoord;
layout(location=2) noperspective out float depth;
layout(location=3) noperspective out vec3 triangle;
layout(location=4) flat out uint edgeMask;

struct Projected { vec4 position; vec4 color; vec2 texcoord; float depth; uint edgeMask; };
Projected project_vertex(Vertex source, Draw draw) {
    vec4 p=vec4(source.position)/4096.0;
    float dsDepth=0.0;
    if(draw.wbuffer==0u && source.position.w>0) {
        int64_t z=(int64_t(source.position.z)*0x4000l/int64_t(source.position.w)+0x3fffl)*0x200l;
        z=clamp(z,0l,0xffffffl);
        dsDepth=float(z);
        p.z=dsDepth/16777215.0*p.w;
    } else p.z=(p.z+p.w)*0.5;
    if(draw.wbuffer!=0u)p.z=float(uint(source.position.w)&0xffffffu)/16777215.0*p.w;
    ivec3 rgb=source.color.rgb*2+ivec3(greaterThan(source.color.rgb,ivec3(0)));
    float alpha=((draw.polygon>>16)&31u)!=0u ? float(source.color.a)/31.0 : 1.0;
    return Projected(p,vec4(vec3(rgb)/63.0,alpha),vec2(source.texcoord)/16.0,dsDepth,
                     source.reserved.x!=0 ? uint(source.reserved.x)&7u : 7u);
}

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
    depth=v.depth;
    triangle=vec3(id%3u==0u,id%3u==1u,id%3u==2u);
    edgeMask=v.edgeMask;
}
