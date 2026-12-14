/* SPDX-License-Identifier: MIT */
#include <metal_stdlib>
#include <metal_raytracing>
using namespace metal;
using namespace metal::raytracing;
struct Vertex { int4 position; int4 color; int2 texcoord; int2 reserved; };
struct Draw { uint first,count,polygon,texture,palette,viewport,control,wbuffer; };
struct Registers { uint clear_color,clear_depth,banks[7],toon[32],alpha_ref,fog_color,fog_offset,fog[32],edges[8],control,image_offset; };
struct LightSurface {
    float4 inverseProjection[4],direction[4],lightColor[4];
    float4 diffuse,ambient,specular,emission;
    float4 position[4],texcoord[4],color[4];
    uint flags[8];
};
struct LightTriangle { uint surface,a,b,c; };
struct LightingParameters {
    uint surfaces,triangles,samples,active,shadowSamples;
    float shadowRadius;
    uint padding[2];
};
struct Interpolated {
    float4 position [[position]];float4 color;float2 texcoord;
    float ds_depth [[center_no_perspective]];
    float3 triangle [[center_no_perspective]];
    uint draw_index [[flat]],edge_mask [[flat]];
    float3 eye;
    uint surface [[flat]];
};
Interpolated project_vertex(Vertex src,Draw draw,uint instance,uint corner) {
    float4 p=float4(src.position)/4096.0f;
    float dsDepth=0;
    // HG_DS_Z_DEPTH: quantize original homogeneous Z/W into
    // Nintendo's depth representation before raster interpolation.
    // Preserve clip-space X, Y and W for perspective interpolation.
    if (!draw.wbuffer && src.position.w > 0) {
        long numerator = long(src.position.z) * 0x4000L;
        long z = (numerator / long(src.position.w) + 0x3FFFL) * 0x200L;
        z = clamp(z, 0L, 0xFFFFFFL);
        dsDepth=float(z); // Every unsigned 24-bit integer is exact in float32.
        p.z = (float(z) / 16777215.0f) * p.w;
    } else {
        p.z = (p.z + p.w) * 0.5f;
    }
    if(draw.wbuffer) p.z=float(uint(src.position.w)&0xffffff)/16777215.0f*p.w;
    // Preserve projective collinearity for Metal's top-left coverage rule.
    // Independently snapping endpoints to DS integer pixels opens cracks at
    // terrain T-junctions: subdivided edges round differently from long edges.
    // DS integer positions require its inclusive scanline rasterizer as well;
    // applying just that rounding to hardware triangles is not equivalent.
    Interpolated out;
    out.draw_index=instance;out.position=p;out.ds_depth=dsDepth;
    out.eye=float3(0);out.surface=0;
    out.triangle=float3(corner==0,corner==1,corner==2);
    // Native fans distinguish perimeter edges from triangulation diagonals.
    // Raw compatibility callers supply triangles with zeroed reserved fields.
    out.edge_mask=src.reserved.x ? uint(src.reserved.x)&7 : 7;
    int3 rgb=src.color.rgb*2+select(int3(0),int3(1),src.color.rgb>0);
    out.color=float4(float3(rgb)/63.0f,float(src.color.a)/31.0f);
    if(((draw.polygon>>16)&31)==0)out.color.a=1.0f;
    out.texcoord=float2(src.texcoord)/16.0f;
    return out;
}
vertex Interpolated g3_vertex(const device Vertex *v [[buffer(0)]],
    const device Draw *draws [[buffer(1)]],uint id [[vertex_id]],uint instance [[instance_id]]) {
    return project_vertex(v[id],draws[instance],instance,(id-draws[instance].first)%3);
}
vertex Interpolated g3_lit_vertex(const device Vertex *v [[buffer(0)]],
    const device Draw *draws [[buffer(1)]],const device LightSurface *surfaces [[buffer(4)]],
    constant LightingParameters &lighting [[buffer(7)]],uint id [[vertex_id]],uint instance [[instance_id]]) {
    Interpolated out=project_vertex(v[id],draws[instance],instance,(id-draws[instance].first)%3);
    uint surface=uint(v[id].reserved.y);
    if(lighting.active && surface && surface<=lighting.surfaces) {
        const device LightSurface &s=surfaces[surface-1];
        if(s.flags[7]) {
            float4x4 inverse=float4x4(s.inverseProjection[0],s.inverseProjection[1],s.inverseProjection[2],s.inverseProjection[3]);
            float4 eye=inverse*(float4(v[id].position)/4096.0f);
            out.eye=eye.xyz/eye.w;out.surface=surface;
        }
    }
    return out;
}
// Metal lines are always one physical pixel wide. Build wireframe segments
// explicitly so their width remains one DS pixel at every render scale.
vertex Interpolated g3_wire_vertex(const device Vertex *v [[buffer(0)]],
    const device Draw *draws [[buffer(1)]],uint id [[vertex_id]],uint instance [[instance_id]]) {
    uint index=instance>>16,segment=instance&65535;
    Draw draw=draws[index];
    Interpolated a=project_vertex(v[draw.first+segment],draw,index,0);
    Interpolated b=project_vertex(v[draw.first+segment+1],draw,index,0);
    float2 size=float2(((((draw.viewport>>16)&255)-(draw.viewport&255)+1)&511),
                      ((((draw.viewport>>24)-((draw.viewport>>8)&255)+1)&255)));
    float2 direction=(b.position.xy/b.position.w-a.position.xy/a.position.w)*size*0.5f;
    float lengthSquared=dot(direction,direction);
    float2 normal=lengthSquared>0?float2(-direction.y,direction.x)/sqrt(lengthSquared):float2(0,1);
    const uint endpoint[6]={0,0,1,0,1,1};
    const float side[6]={-1,1,1,-1,1,-1};
    Interpolated out=endpoint[id]?b:a;
    out.position.xy+=normal*side[id]/size*out.position.w;
    out.triangle=float3(id%3==0,id%3==1,id%3==2);
    return out;
}
uint texbyte(const device uchar *v,constant Registers &r,uint address) {
    address&=0x7ffff; uint value=0;
    for(uint bank=0;bank<4;++bank) {
        uint cfg=r.banks[bank];
        if((cfg&0x87)==0x83 && (address>>17)==((cfg>>3)&3))value|=v[bank*0x20000+(address&0x1ffff)];
    }
    return value;
}
uint texword(const device uchar *v,constant Registers &r,uint address) {
    return texbyte(v,r,address)|(texbyte(v,r,address+1)<<8);
}
uint palbyte(const device uchar *v,constant Registers &r,uint address) {
    uint value=0; address&=0x1ffff;
    if((r.banks[4]&0x87)==0x83 && address<0x10000)value|=v[0x80000+address];
    for(uint b=5;b<7;++b) {
        uint cfg=r.banks[b], slot=((cfg>>3)&1)*0x4000+((cfg>>4)&1)*0x10000;
        if((cfg&0x87)==0x83 && address>=slot && address<slot+0x4000)value|=v[0x90000+(b-5)*0x4000+address-slot];
    }
    return value;
}
uint palword(const device uchar *v,constant Registers &r,uint address) {
    return palbyte(v,r,address)|(palbyte(v,r,address+1)<<8);
}
uint3 rgb5(uint c) { return uint3(c&31,(c>>5)&31,(c>>10)&31); }
int wrap(int x,int size,bool repeat,bool flip) {
    if(!repeat)return clamp(x,0,size-1);
    if(flip && (x&size))return size-1-(x&(size-1));
    return x&(size-1);
}
// Exact cartridge palette/layout signatures, not a general dark-pixel filter.
// These tree-ground textures contain both a trunk and a painted cast shadow.
// Replace only the shadow ramp with that texture's unshadowed ground color.
constant ushort treeGroundPalettes[4][16]={
    {0x5294,0x576e,0x4f2c,0x4aca,0x4289,0x3a27,0x25d2,0x258f,0x216d,0x214b,0x212a,0x31a8,0x35f0,0x7c1f,0x7c1f,0x7c1f},
    {0x26aa,0x576e,0x4f2c,0x4aca,0x4289,0x3a27,0x31a8,0x254b,0x2109,0x18e7,0x7c1f,0x7c1f,0x7c1f,0x7c1f,0x7c1f,0x258e},
    {0x576e,0x3584,0x3dc5,0x4a28,0x2525,0x214b,0x25b0,0x216d,0x258f,0x14c7,0x212a,0x18e8,0x7fff,0x7fff,0x7fff,0x7fff},
    {0x5df1,0x6ad6,0x7339,0x777b,0x7bbd,0x214b,0x25b0,0x216d,0x258f,0x212a,0x7fff,0x7fff,0x7fff,0x7fff,0x7fff,0x7fff}
};
constant uint treeGroundShadowMasks[4]={0x83c,0x7c,0x1e,0xf};
constant uint treeGroundBackgrounds[4]={1,1,0,4};
uint tree_ground_index(uint index,uint palette,constant Registers &r,const device uchar *v) {
    for(uint recipe=0;recipe<4;++recipe) {
        if(!(treeGroundShadowMasks[recipe]&(1<<index)))continue;
        bool match=true;
        for(uint i=0;i<16;++i)if((palword(v,r,palette+i*2)&32767)!=treeGroundPalettes[recipe][i]){match=false;break;}
        if(match)return treeGroundBackgrounds[recipe];
    }
    return index;
}
float4 texture_color(float2 uv,Draw d,constant Registers &r,const device uchar *v,bool cleanTreeGround=false) {
    uint format=(d.texture>>26)&7;
    if(!format || !(d.control&1))return float4(1);
    int w=8<<((d.texture>>20)&7), h=8<<((d.texture>>23)&7);
    int x=wrap(int(floor(uv.x)),w,d.texture&(1<<16),d.texture&(1<<18));
    int y=wrap(int(floor(uv.y)),h,d.texture&(1<<17),d.texture&(1<<19));
    uint base=(d.texture&65535)*8, index=uint(y*w+x), color=0, alpha=31;
    uint palette=d.palette*(format==2?8:16), ci=0;
    bool color0=d.texture&(1<<29);
    switch(format) {
    case 1: { uint b=texbyte(v,r,base+index); ci=b&31; alpha=(b>>5)*4+(b>>6); break; }
    case 2: ci=(texbyte(v,r,base+index/4)>>((index&3)*2))&3; if(!ci&&color0)alpha=0; break;
    case 3: ci=(texbyte(v,r,base+index/2)>>((index&1)*4))&15; if(!ci&&color0)alpha=0; break;
    case 4: ci=texbyte(v,r,base+index); if(!ci&&color0)alpha=0; break;
    case 5: {
        uint block=uint((y>>2)*(w>>2)+(x>>2));
        ci=(texbyte(v,r,base+block*4+(y&3))>>((x&3)*2))&3;
        uint desc=texword(v,r,0x20000+((base&0x40000)>>2)+((base&0x1ffff)>>1)+block*2);
        uint p=palette+(desc&0x3fff)*4, mode=desc>>14;
        uint3 c0=rgb5(palword(v,r,p)),c1=rgb5(palword(v,r,p+2)),c;
        if(ci<2)c=ci?c1:c0;
        else if(mode==0) { if(ci==3){alpha=0;c=uint3(0);}else c=rgb5(palword(v,r,p+4)); }
        else if(mode==1) { c=(c0+c1)/2; if(ci==3)alpha=0; }
        else if(mode==2)c=rgb5(palword(v,r,p+ci*2));
        else c=ci==2?(c0*5+c1*3)/8:(c0*3+c1*5)/8;
        return float4(float3(c)/31.0f,float(alpha)/31.0f);
    }
    case 6: { uint b=texbyte(v,r,base+index); ci=b&7; alpha=b>>3; break; }
    case 7: color=texword(v,r,base+index*2); alpha=(color&0x8000)?31:0; break;
    }
    if(cleanTreeGround && format==3 && ((d.texture>>20)&63)==18 && alpha)
        ci=tree_ground_index(ci,palette,r,v);
    if(format!=7)color=palword(v,r,palette+ci*2);
    return float4(float3(rgb5(color))/31.0f,float(alpha)/31.0f);
}
// Tile-local ordered attachments retain the DS attribute buffer. Fixed-function
// float depth/blending cannot express its depth tolerance or polygon-ID rules.
// Preserve all DS state exactly in 64 bits rather than four 32-bit lanes:
// depth[23:0] in X; opaque ID[5:0], translucent ID/sentinel[12:6],
// fog/translucent/shadow/edge flags[16:13] in Y.
uint2 pack_attributes(uint4 a) { return uint2(a.x,a.y|(a.z<<6)|(a.w<<13)); }
uint4 unpack_attributes(uint2 a) { return uint4(a.x,a.y&63,(a.y>>6)&127,(a.y>>13)&15); }
struct PixelState {

    float4 color [[color(0), raster_order_group(0)]];
    uint2 attributes [[color(1), raster_order_group(0)]];
};
uint3 expand5(uint3 c) { return c*2+select(uint3(0),uint3(1),c>0); }
PixelState shade_fragment(Interpolated in,const device Draw *draws,
    const device uchar *vram,constant Registers &r,float4 destination,uint2 packedAttributes,bool cleanTreeGround) {
    uint4 attributes=unpack_attributes(packedAttributes);
    Draw d=draws[in.draw_index];
    float3 step=max(abs(dfdx(in.triangle)),abs(dfdy(in.triangle)));
    bool3 border=in.triangle<=step;
    bool perimeter=((d.polygon>>16)&31)==0 ||
        (border.x && (in.edge_mask&1)) || (border.y && (in.edge_mask&2)) || (border.z && (in.edge_mask&4));
    // Screen-linear Z stays in DS units. Normalizing into clip Z and back
    // perturbs even constant depths by one unit and breaks strict depth ties.
    // This removes that round trip; varying-depth interpolation still uses
    // Metal's rasterizer rather than the DS's integer scanline interpolator.
    uint depth=d.wbuffer ? uint(clamp(4096.0f/in.position.w,0.0f,16777215.0f))
                         : uint(round(clamp(in.ds_depth,0.0f,16777215.0f)));
    bool passes=(d.polygon&(1<<14)) ? abs(int(depth)-int(attributes.x))<=0x200
                                    : depth<attributes.x;
    uint mode=(d.polygon>>4)&3, id=(d.polygon>>24)&63;
    if(mode==3 && id==0) {
        if(!passes)attributes.w|=4; // Shadow volume mask marks depth failures.
        return {destination,pack_attributes(attributes)};
    }
    if(!passes)discard_fragment();
    if(mode==3 && (!(attributes.w&4) || attributes.y==id))discard_fragment();
    float4 tex=texture_color(in.texcoord,d,r,vram,cleanTreeGround);
    uint3 tc=expand5(uint3(round(tex.rgb*31.0f)));
    uint3 vc=uint3(round(clamp(in.color.rgb,0.0f,1.0f)*63.0f));
    uint ta=uint(round(tex.a*31.0f)), a=uint(round(in.color.a*31.0f));
    uint3 c;
    if(mode==1 && (d.control&1) && ((d.texture>>26)&7)) {
        uint t6=ta ? ta*2+1 : 0;
        c=ta==0 ? vc : ta==31 ? tc : (tc*t6+vc*(63-t6))/64;
    } else {
        if(mode==2) {
            uint3 toon=expand5(rgb5(r.toon[min(31u,vc.r>>1)]));
            // ((x+1)*(y+1)-1)/64, including the exact all-white endpoint.
            c=((tc+1)*(((d.control&2)?uint3(vc.r):toon)+1)-1)/64;
            if(d.control&2)c=min(c+toon,uint3(63));
        } else c=((tc+1)*(vc+1)-1)/64;
        a=((ta+1)*(a+1)-1)/32;
    }
    if(a<=((d.control&4)?(r.alpha_ref&31):0u))discard_fragment();
    bool translucent=a<31;
    if(translucent && attributes.z==id)discard_fragment();
    uint oldAlpha=uint(round(destination.a*31.0f));
    if(translucent && (d.control&8) && oldAlpha) {
        uint3 old=uint3(round(destination.rgb*63.0f));
        c=(c*(a+1)+old*(31-a))/32;
        a=max(a,oldAlpha);
    }
    uint fog=(d.polygon>>15)&1;
    if(translucent || mode==3) {
        attributes.z=id;
        // Keep the underlying opaque edge eligibility across transparency.
        attributes.w=(attributes.w&8)|((attributes.w&1)&fog)|2;
    } else {
        attributes.y=id; attributes.z=64;
        attributes.w=fog|(perimeter?8u:0u);
    }
    // Decide from the TEXEL alpha, not merely the polygon's alpha field.
    if(!translucent || (d.polygon&(1<<11)))attributes.x=depth;
    return {float4(float3(c)/63.0f,float(a)/31.0f),pack_attributes(attributes)};
}

fragment PixelState g3_fragment(Interpolated in [[stage_in]],const device Draw *draws [[buffer(1)]],
    const device uchar *vram [[buffer(2)]],constant Registers &r [[buffer(3)]],
    float4 destination [[color(0), raster_order_group(0)]],
    uint2 packedAttributes [[color(1), raster_order_group(0)]]) {
    return shade_fragment(in,draws,vram,r,destination,packedAttributes,false);
}

struct LightHit { bool valid;uint surface;float3 point,normal;float2 uv; };
// Continue traversal through transparent texels and unrelated projection groups.
// A bright city texture is not automatically treated as a new light source.
LightHit lighting_hit(float3 origin,float3 direction,uint camera,uint ignore,
    primitive_acceleration_structure scene,const device LightSurface *surfaces,
    const device LightTriangle *triangles,const device uchar *vram,constant Registers &r) {
    ray path;path.origin=origin;path.direction=direction;
    path.min_distance=0.002f;path.max_distance=100000.0f;
    intersector<triangle_data> tracer;
    for(uint step=0;step<16384;++step) {
        auto hit=tracer.intersect(path,scene);
        if(hit.type==intersection_type::none)return {false,0,float3(0),float3(0),float2(0)};
        LightTriangle t=triangles[hit.primitive_id];
        const device LightSurface &s=surfaces[t.surface];
        float3 b=float3(1-hit.triangle_barycentric_coord.x-hit.triangle_barycentric_coord.y,
                       hit.triangle_barycentric_coord);
        float2 uv=s.texcoord[t.a].xy*b.x+s.texcoord[t.b].xy*b.y+s.texcoord[t.c].xy*b.z;
        Draw d={0,0,s.flags[1],s.flags[2],s.flags[3],0,s.flags[4],0};
        float alpha=((d.polygon>>4)&3)==1?1.0f:texture_color(uv,d,r,vram).a;
        float cutoff=(d.control&4)?float(r.alpha_ref&31)/31.0f:0;
        if(t.surface!=ignore && s.flags[5]==camera && alpha>cutoff) {
            float3 n=normalize(cross(s.position[t.b].xyz-s.position[t.a].xyz,
                                     s.position[t.c].xyz-s.position[t.a].xyz));
            if(dot(n,direction)>0)n=-n;
            return {true,t.surface,origin+direction*hit.distance,n,uv};
        }
        path.min_distance=hit.distance+max(0.002f,abs(hit.distance)*0.00001f);
    }
    // The capture capacity bounds the scene to 16384 triangles.
    return {false,0,float3(0),float3(0),float2(0)};
}
float3 lighting_direct(float3 point,float3 normal,uint index,bool shadows,uint samples,float radius,
    primitive_acceleration_structure scene,const device LightSurface *surfaces,
    const device LightTriangle *triangles,const device uchar *vram,constant Registers &r) {
    const device LightSurface &s=surfaces[index];float3 total=0;
    for(uint l=0;l<4;++l)if(s.flags[0]&(1<<l)) {
        float3 light=-s.direction[l].xyz;float length2=dot(light,light);
        if(length2<0.000001f)continue;
        // Keep the magnitude of the authored DS light vector in its intensity;
        // normalize only the direction used for visibility rays.
        float cosine=clamp(dot(normal,light),0.0f,1.0f);light*=rsqrt(length2);
        if(cosine==0 || all(s.lightColor[l].rgb==0))continue;
        float visibility=1;
        if(shadows) {
            uint count=radius>0?samples:1;
            float3 axis=abs(light.z)<0.9f?float3(0,0,1):float3(1,0,0);
            float3 tangent=normalize(cross(axis,light)),bitangent=cross(light,tangent);
            float visibleWeight=0,totalWeight=0;
            for(uint i=0;i<count;++i) {
                float diskRadius=count>1?sqrt((float(i)+0.5f)/count)*radius:0;
                float phi=float(i)*2.39996323f;
                float3 direction=normalize(light+diskRadius*(tangent*cos(phi)+bitangent*sin(phi)));
                float weight=max(0.0f,dot(normal,direction));
                if(weight==0)continue;
                bool blocked=lighting_hit(point+normal*0.004f,direction,s.flags[5],index,
                    scene,surfaces,triangles,vram,r).valid;
                totalWeight+=weight;if(!blocked)visibleWeight+=weight;
            }
            visibility=totalWeight>0?visibleWeight/totalWeight:0;
        }
        total+=s.lightColor[l].rgb*cosine*visibility;
    }
    return total;
}
fragment PixelState g3_lit_fragment(Interpolated in [[stage_in]],const device Draw *draws [[buffer(1)]],
    const device uchar *vram [[buffer(2)]],constant Registers &r [[buffer(3)]],
    const device LightSurface *surfaces [[buffer(4)]],const device LightTriangle *triangles [[buffer(5)]],
    primitive_acceleration_structure scene [[buffer(6)]],constant LightingParameters &lighting [[buffer(7)]],
    float4 destination [[color(0), raster_order_group(0)]],
    uint2 packedAttributes [[color(1), raster_order_group(0)]]) {
    bool enhancedSurface=lighting.active && in.surface && in.surface<=lighting.surfaces;
    bool replaceBakedShadow=false;
    if(enhancedSurface) {
        const device LightSurface &source=surfaces[in.surface-1];
        for(uint l=0;l<4;++l)if(source.flags[7] && (source.flags[0]&(1<<l)) &&
            any(source.lightColor[l].rgb>0) && dot(source.direction[l].xyz,source.direction[l].xyz)>0.000001f)
            replaceBakedShadow=true;
    }
    PixelState result=shade_fragment(in,draws,vram,r,destination,packedAttributes,replaceBakedShadow);
    Draw d=draws[in.draw_index];
    if(!lighting.active || !in.surface || in.surface>lighting.surfaces ||
       !lighting.triangles || ((d.polygon>>4)&3)!=0 || ((d.polygon>>16)&31)!=31)return result;
    const device LightSurface &s=surfaces[in.surface-1];
    if(!s.flags[0] || !s.flags[7])return result;
    float4 tex=texture_color(in.texcoord,d,r,vram,true);
    if(tex.a<1.0f)return result;
    float3 normal=cross(dfdx(in.eye),dfdy(in.eye));float length2=dot(normal,normal);
    if(length2<1e-12f)return result;
    normal*=rsqrt(length2);if(dot(normal,-in.eye)<0)normal=-normal;
    uint surface=in.surface-1;
    float3 unblocked=lighting_direct(in.eye,normal,surface,false,1,0,scene,surfaces,triangles,vram,r);
    float3 visible=lighting_direct(in.eye,normal,surface,true,lighting.shadowSamples,lighting.shadowRadius,
        scene,surfaces,triangles,vram,r);
    float3 ambient=s.emission.rgb;
    for(uint l=0;l<4;++l)if(s.flags[0]&(1<<l))ambient+=s.ambient.rgb*s.lightColor[l].rgb;
    float3 baseline=ambient+s.diffuse.rgb*unblocked;
    float3 shaded=ambient+s.diffuse.rgb*visible;
    // Modulate the existing lighting only by visibility; don't illuminate the
    // already lit texture a second time or introduce a synthetic daytime sun.
    float3 ratio=select(float3(1),clamp(shaded/max(baseline,float3(1e-5f)),0.0f,1.0f),baseline>1e-5f);
    float3 axis=abs(normal.z)<0.9f?float3(0,0,1):float3(1,0,0);
    float3 tangent=normalize(cross(axis,normal)),bitangent=cross(normal,tangent);
    float3 indirect=0;
    // Deterministic cosine-weighted hemisphere quadrature. No frame-varying
    // random seed: static scenes don't acquire temporal grain or history trails.
    for(uint i=0;i<lighting.samples;++i) {
        float u=(float(i)+0.5f)/lighting.samples,phi=float(i)*2.39996323f;
        float3 direction=tangent*(sqrt(u)*cos(phi))+bitangent*(sqrt(u)*sin(phi))+normal*sqrt(1-u);
        LightHit hit=lighting_hit(in.eye+normal*0.004f,direction,s.flags[5],surface,
            scene,surfaces,triangles,vram,r);
        if(!hit.valid)continue;
        const device LightSurface &other=surfaces[hit.surface];
        // Unlit sprites, sky cards, and decorative textures remain artwork;
        // they don't become diffuse emitters just because their pixels are bright.
        if(!other.flags[0] || ((other.flags[1]>>4)&3)!=0)continue;
        Draw otherDraw={0,0,other.flags[1],other.flags[2],other.flags[3],0,other.flags[4],0};
        float3 albedo=texture_color(hit.uv,otherDraw,r,vram,true).rgb;
        float3 incoming=lighting_direct(hit.point,hit.normal,hit.surface,true,1,0,scene,surfaces,triangles,vram,r);
        indirect+=albedo*min(other.diffuse.rgb,float3(0.95f))*incoming;
    }
    indirect/=float(lighting.samples);
    float3 rgb=result.color.rgb*ratio+tex.rgb*min(s.diffuse.rgb,float3(0.95f))*indirect;
    result.color.rgb=round(clamp(rgb,0.0f,1.0f)*63.0f)/63.0f;
    return result;
}

kernel void g3_clear_image(constant Registers &r [[buffer(0)]],
    const device uchar *vram [[buffer(1)]],
    texture2d<float,access::write> color [[texture(0)]],
    texture2d<uint,access::write> attributes [[texture(1)]],
    uint2 p [[thread_position_in_grid]]) {
    if(p.x>=color.get_width() || p.y>=color.get_height())return;
    uint scale=color.get_width()/256;
    uint x=(p.x/scale+(r.image_offset&255))&255,y=(p.y/scale+(r.image_offset>>8))&255;
    uint address=(y*256+x)*2;
    uint c=texword(vram,r,0x40000+address),d=texword(vram,r,0x60000+address),z=d&32767;
    color.write(float4(float3(expand5(rgb5(c)))/63.0f,(c&0x8000)?1.0f:0.0f),p);
    attributes.write(uint4(pack_attributes(uint4((z<<9)+(z==32767?511:0),(r.clear_color>>24)&63,64,(d>>15)&1)),0,0),p);
}

kernel void g3_resolve(texture2d<float,access::read> color [[texture(0)]],
    texture2d<uint,access::read> attributes [[texture(1)]],
    texture2d<float,access::write> output [[texture(2)]],
    constant Registers &r [[buffer(0)]],uint2 p [[thread_position_in_grid]],
    uint2 local [[thread_position_in_threadgroup]],uint tid [[thread_index_in_threadgroup]],
    uint2 group [[threadgroup_position_in_grid]]) {
    // Host dispatches 16x8 threads. Load an 18x10 halo once, sharing neighbors
    // across the tile without reordering a single polygon or depth operation.
    threadgroup uint2 neighborhood[180];
    uint width=color.get_width(),height=color.get_height();
    bool edges=(r.control&32)!=0;
    if(edges) {
        int2 origin=int2(group)*int2(16,8)-1;
        uint z=r.clear_depth&32767;
        uint2 border=pack_attributes(uint4((z<<9)+(z==32767?511:0),(r.clear_color>>24)&63,64,0));
        for(uint i=tid;i<180;i+=128) {
            int2 q=origin+int2(i%18,i/18);
            neighborhood[i]=(q.x>=0 && q.x<int(width) && q.y>=0 && q.y<int(height))
                ? attributes.read(uint2(q)).xy : border;
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
    }
    if(p.x>=width || p.y>=height)return;
    uint center=(local.y+1)*18+local.x+1;
    uint4 meta=unpack_attributes(edges?neighborhood[center]:attributes.read(p).xy);
    float4 value=color.read(p);
    uint3 c=uint3(round(value.rgb*63.0f));
    uint a=uint(round(value.a*31.0f));
    if(edges && (meta.w&8)) {
        const int steps[]={-1,1,-18,18};
        for(uint i=0;i<4;++i) {
            uint4 other=unpack_attributes(neighborhood[int(center)+steps[i]]);
            if(meta.y!=other.y && meta.x<other.x) {
                c=expand5(rgb5(r.edges[meta.y>>3]));break;
            }
        }
    }
    // Fog runs once on the completed color/depth/attribute buffers, after
    // transparency and edge marking, rather than once per overlapping draw.
    if((r.control&128) && (meta.w&1)) {
        uint shift=(r.control>>8)&15, step=0x400u>>shift;
        float index=step ? clamp((float(meta.x>>9)-float(r.fog_offset&32767))/float(step)-1.0f,0.0f,31.0f)
                         : ((meta.x>>9)>(r.fog_offset&32767)?31.0f:0.0f);
        uint i=uint(index),j=min(i+1,31u);
        uint f0=r.fog[i]&127,f1=r.fog[j]&127;
        f0+=f0==127;f1+=f1==127;
        uint density=uint(mix(float(f0),float(f1),fract(index)));
        if(!(r.control&64))c=(c*(128-density)+expand5(rgb5(r.fog_color))*density)/128;
        a=(a*(128-density)+((r.fog_color>>16)&31)*density)/128;
    }
    output.write(float4(float3(c)/63.0f,float(a)/31.0f),p);
}

// Native-size diagnostic preview only. The display consumes the original
// high-resolution texture directly; this point selection never averages it.
kernel void g3_preview(texture2d<float,access::read> source [[texture(0)]],
    texture2d<float,access::write> output [[texture(1)]],uint2 p [[thread_position_in_grid]]) {
    if(p.x>=output.get_width() || p.y>=output.get_height())return;
    uint scale=source.get_width()/output.get_width();
    output.write(source.read(p*scale+scale/2),p);
}

struct G2Engine {
    uint display,background[4],blend,alpha,fade,brightness;
    uint win0h,win0v,win1h,win1v,winin,winout,backdrop,scroll;
};
struct G2Line { G2Engine engine[2];uint power; };
struct G2Layers {
    const device uchar4 *data0 [[id(0)]];
    const device uchar4 *data1 [[id(1)]];
    const device uchar4 *data2 [[id(2)]];
    const device uchar4 *data3 [[id(3)]];
    const device uchar4 *data4 [[id(4)]];
    const device uchar4 *data5 [[id(5)]];
    const device uchar4 *data6 [[id(6)]];
    const device uchar4 *data7 [[id(7)]];
    const device uchar4 *data8 [[id(8)]];
    const device uchar4 *data9 [[id(9)]];
    const device uchar4 *data10 [[id(10)]];
    const device uchar4 *data11 [[id(11)]];
    const device uchar4 *data12 [[id(12)]];
    const device uchar4 *data13 [[id(13)]];
    const device uchar4 *data14 [[id(14)]];
    const device uchar4 *data15 [[id(15)]];
    const device uchar4 *data16 [[id(16)]];
    const device uchar4 *data17 [[id(17)]];
};
uchar4 layer_pixel(constant G2Layers &layers,uint index,uint offset) {
    switch(index) {
    case 0:return layers.data0[offset];
    case 1:return layers.data1[offset];
    case 2:return layers.data2[offset];
    case 3:return layers.data3[offset];
    case 4:return layers.data4[offset];
    case 5:return layers.data5[offset];
    case 6:return layers.data6[offset];
    case 7:return layers.data7[offset];
    case 8:return layers.data8[offset];
    case 9:return layers.data9[offset];
    case 10:return layers.data10[offset];
    case 11:return layers.data11[offset];
    case 12:return layers.data12[offset];
    case 13:return layers.data13[offset];
    case 14:return layers.data14[offset];
    case 15:return layers.data15[offset];
    case 16:return layers.data16[offset];
    case 17:return layers.data17[offset];
    default:return uchar4(0);
    }
}
bool window_range(uint p,uint bounds) {
    uint first=bounds>>8,last=bounds&255;
    return first<=last ? p>=first && p<last : p>=first || p<last;
}
float3 color8(uint c) { return floor((float3(rgb5(c))*527.0f+23.0f)/64.0f); }
struct ComposeParameters { uint has3d,scale; };
// Shared arithmetic for the native compute path, the diagnostic materialized
// compositor, and direct presentation. All paths quantize to the same RGBA8.
uchar4 compose_pixel(constant G2Layers &layers,const device G2Line *lines,
    constant ComposeParameters &parameters,texture2d<float,access::read> g3,uint2 p) {
    uint scale=parameters.scale;
    uint2 pixel=p/scale;
    uint y=pixel.y%192;
    bool top=pixel.y<192,sub=(lines[y].power>>15) ? !top : top;
    G2Engine e=lines[y].engine[sub];
    uint offset=(383-y-(top?0:192))*256+pixel.x;
    uint mask=63;
    if(e.display&0xe000) {
        if((e.display&0x2000)&&window_range(pixel.x,e.win0h)&&window_range(y,e.win0v))mask=e.winin&63;
        else if((e.display&0x4000)&&window_range(pixel.x,e.win1h)&&window_range(y,e.win1v))mask=(e.winin>>8)&63;
        else mask=(e.winout>>(((e.display&0x8000)&&layer_pixel(layers,16+sub,offset).a)?8:0))&63;
    }
    float3 c=color8(e.backdrop);
    uint current=5,mode=(mask&32)?(e.blend>>6)&3:0;
    if(((e.display>>16)&3)==0 || (e.display&128))c=float3(255);
    else for(int priority=3;priority>=0;--priority) {
        // BG0 wins ties, then OBJ wins ties against BG. No per-pixel sort.
        for(int n=3;n>=0;--n) {
            if((e.background[n]&3)!=uint(priority) || !(mask&(1<<n)))continue;
            uchar4 s=layer_pixel(layers,uint(sub)*4+uint(n),offset);
            bool is3d=!sub&&n==0&&(e.display&8)&&(e.display&256);
            if(is3d) {
                uint sx=(pixel.x+e.scroll)&511;
                uint sceneScale=g3.get_width()/256;
                uint2 subpixel=((p%scale)*2+1)*sceneScale/(2*scale);
                s=(parameters.has3d && sx<256) ? uchar4(round(g3.read(uint2(sx,y)*sceneScale+subpixel)*255.0f)) : uchar4(0);
            }
            if(!s.a)continue;
            float a=min(16u,e.alpha&31)/16.0f,b=min(16u,(e.alpha>>8)&31)/16.0f;
            if(!sub&&n==0&&(e.display&8)) {
                uint alpha5=(uint(s.a)*31+127)/255;a=(alpha5+1)/32.0f;b=1-a;
            }
            float f=min(16u,e.fade&31)/16.0f;
            float3 rgb=float3(s.rgb);
            if(!sub&&n==0&&(e.display&8)&&s.a<255&&(e.blend&(1<<(8+current))))c=min(float3(255),rgb*a+c*b);
            else if(mode==1&&(e.blend&(1<<n))&&(e.blend&(1<<(8+current))))c=min(float3(255),rgb*a+c*b);
            else if(mode==2&&(e.blend&(1<<n)))c=rgb+(255-rgb)*f;
            else if(mode==3&&(e.blend&(1<<n)))c=rgb*(1-f);
            else c=rgb;
            current=n;
        }
        uchar4 obj=layer_pixel(layers,8+uint(sub)*4+uint(priority),offset);
        if((mask&16)&&obj.a) {
            bool semi=obj.a==254,bitmap=obj.a<=16;
            float a=bitmap ? float(obj.a)/16.0f : min(16u,e.alpha&31)/16.0f;
            float b=bitmap ? 1-a : min(16u,(e.alpha>>8)&31)/16.0f;
            float f=min(16u,e.fade&31)/16.0f;
            float3 rgb=float3(obj.rgb);
            if((mask&32)&&(e.blend&(1<<(8+current)))&&(semi||bitmap||(mode==1&&(e.blend&16))))c=min(float3(255),rgb*a+c*b);
            else if(!semi&&!bitmap&&mode==2&&(e.blend&16))c=rgb+(255-rgb)*f;
            else if(!semi&&!bitmap&&mode==3&&(e.blend&16))c=rgb*(1-f);
            else c=rgb;
            current=4;
        }
    }
    float f=min(16u,e.brightness&31)/16.0f;
    if((e.brightness>>14)==1)c+=(255-c)*f;
    else if((e.brightness>>14)==2)c*=1-f;
    return uchar4(uchar3(clamp(c,0.0f,255.0f)),255);
}
uchar4 compose_display_pixel(constant G2Layers &layers,const device G2Line *lines,
    const device uchar4 *native,constant ComposeParameters &parameters,
    texture2d<float,access::read> g3,uint2 p) {
    uint2 pixel=p/parameters.scale;
    uint y=pixel.y%192;
    bool top=pixel.y<192,sub=(lines[y].power>>15) ? !top : top;
    uint display=lines[y].engine[sub].display;
    // A screen without 3D repeats exactly the already completed logical UI.
    if(sub || !parameters.has3d || (display&264)!=264 || (display&128) || ((display>>16)&3)==0)
        return native[pixel.y*256+pixel.x];
    return compose_pixel(layers,lines,parameters,g3,p);
}
kernel void g2_compose(constant G2Layers &layers [[buffer(0)]],
    const device uchar4 *native [[buffer(4)]],
    const device G2Line *lines [[buffer(1)]],device uchar4 *output [[buffer(2)]],
    constant ComposeParameters &parameters [[buffer(3)]],texture2d<float,access::read> g3 [[texture(0)]],
    uint2 p [[thread_position_in_grid]]) {
    uint scale=parameters.scale;
    if(p.x>=256*scale || p.y>=384*scale)return;
    output[p.y*(256*scale)+p.x]=scale==1 ? compose_pixel(layers,lines,parameters,g3,p)
        : compose_display_pixel(layers,lines,native,parameters,g3,p);
}


// Differential oracle deliberately performs the complete original blend at
// every internal pixel, bypassing logical-UI reuse and direct presentation.
kernel void g2_compose_reference(constant G2Layers &layers [[buffer(0)]],
    const device G2Line *lines [[buffer(1)]],device uchar4 *output [[buffer(2)]],
    constant ComposeParameters &parameters [[buffer(3)]],texture2d<float,access::read> g3 [[texture(0)]],
    uint2 p [[thread_position_in_grid]]) {
    uint scale=parameters.scale;
    if(p.x>=256*scale || p.y>=384*scale)return;
    output[p.y*(256*scale)+p.x]=compose_pixel(layers,lines,parameters,g3,p);
}

struct PresentedVertex { float4 position [[position]];float2 uv; };
vertex PresentedVertex present_vertex(uint id [[vertex_id]]) {
    const float2 p[]={float2(-1,-1),float2(3,-1),float2(-1,3)};
    return {float4(p[id],0,1),float2((p[id].x+1)*0.5f,(1-p[id].y)*0.5f)};
}
fragment float4 present_fragment(PresentedVertex in [[stage_in]],
    texture2d<float> image [[texture(0)]]) {
    constexpr sampler pixels(coord::normalized,address::clamp_to_edge,filter::nearest);
    return float4(image.sample(pixels,in.uv).rgb,1);
}

// Compose only the raster samples actually presented. Quantize to the same
// internal pixel that nearest sampling of a materialized composite selected.
// The 3D source still contains every high-resolution raster sample.
fragment float4 present_composed_fragment(PresentedVertex in [[stage_in]],
    constant G2Layers &layers [[buffer(0)]],const device G2Line *lines [[buffer(1)]],
    const device uchar4 *native [[buffer(2)]],constant ComposeParameters &parameters [[buffer(3)]],
    texture2d<float,access::read> g3 [[texture(0)]]) {
    uint2 dimensions=uint2(256,384)*parameters.scale;
    uint2 p=uint2(clamp(in.uv*float2(dimensions),float2(0),float2(dimensions-1)));
    return float4(compose_display_pixel(layers,lines,native,parameters,g3,p))/255.0f;
}
