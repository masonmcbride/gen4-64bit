/* SPDX-License-Identifier: MIT */
// Nintendo DS geometry and pixel rules from ds_graphics.metal.
#version 450
#extension GL_GOOGLE_include_directive : require
#extension GL_ARB_fragment_shader_interlock : require
#include "g3.glsl"
#include "g3_pixels.glsl"

layout(pixel_interlock_ordered) in;
layout(location=0) in vec4 color;
layout(location=1) in vec2 texcoord;
layout(location=2) noperspective in float dsDepth;
layout(location=3) noperspective in vec3 triangle;
layout(location=4) flat in uint edgeMask;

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
    uvec3 tc=expand5(uvec3(round(tex.rgb*31.0)));
    uvec3 vc=uvec3(round(clamp(color.rgb,0.0,1.0)*63.0));
    uint ta=uint(round(tex.a*31.0)),a=uint(round(color.a*31.0));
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
    if(a<=((d.control&4u)!=0u ? regs.alpha_ref&31u : 0u))return destination;
    bool translucent=a<31u;
    if(translucent && attributes.z==id)return destination;
    uint oldAlpha=destination.color>>18;
    if(translucent && (d.control&8u)!=0u && oldAlpha!=0u) {
        c=(c*(a+1u)+unpack_color(destination.color)*(31u-a))/32u;
        a=max(a,oldAlpha);
    }
    uint fog=(d.polygon>>15)&1u;
    if(translucent || mode==3u) {
        attributes.z=id;
        attributes.w=(attributes.w&8u)|((attributes.w&1u)&fog)|2u;
    } else {
        attributes.y=id;attributes.z=64u;attributes.w=fog|(perimeter?8u:0u);
    }
    if(!translucent || (d.polygon&(1u<<11))!=0u)attributes.x=depth;
    return Pixel(pack_color(c,a),attributes.x,pack_attributes(attributes));
}

void main() {
    uint offset=uint(gl_FragCoord.y)*params.width+uint(gl_FragCoord.x);
    vec3 step=max(abs(dFdx(triangle)),abs(dFdy(triangle)));
    beginInvocationInterlockARB();
    if(!gl_HelperInvocation && uint(gl_FragCoord.x)<params.width && uint(gl_FragCoord.y)<params.height)
        raster[offset]=shade(draws[params.drawIndex],raster[offset],step);
    endInvocationInterlockARB();
}
