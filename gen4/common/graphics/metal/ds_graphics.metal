/* SPDX-License-Identifier: MIT */
#include <metal_stdlib>
#include <metal_raytracing>
using namespace metal;
using namespace metal::raytracing;

struct ClipVertex { float4 position; float4 rgba; };
struct RasterVertex { float4 position [[position]]; float4 rgba; };

vertex RasterVertex hg_vertex(const device ClipVertex *vertices [[buffer(0)]],
                              uint vertex_id [[vertex_id]]) {
    RasterVertex out;
    out.position = vertices[vertex_id].position;
    out.rgba = vertices[vertex_id].rgba;
    return out;
}

fragment float4 hg_fragment(RasterVertex in [[stage_in]]) {
    return in.rgba;
}

struct Vertex { int4 position; int4 color; int2 texcoord; int2 reserved; };
#include "../g3.glsl"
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
    Projected sampleVertex = project_vertex(src,draw);
    Interpolated out;
    out.draw_index=instance;
    out.position=sampleVertex.position;
    out.ds_depth=sampleVertex.depth;
    out.eye=float3(0);out.surface=0;
    out.triangle=float3(corner==0,corner==1,corner==2);
    // Native fans distinguish perimeter edges from triangulation diagonals.
    // Raw compatibility callers supply triangles with zeroed reserved fields.
    out.edge_mask=sampleVertex.edgeMask;
    out.color=sampleVertex.color;
    out.texcoord=sampleVertex.texcoord;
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
uint TextureMemory::tree_ground_index(uint index, uint palette) {
    for(uint recipe=0;recipe<4;++recipe) {
        if(!(treeGroundShadowMasks[recipe]&(1<<index)))continue;
        bool match=true;
        for(uint i=0;i<16;++i)if((palword(palette+i*2)&32767)!=treeGroundPalettes[recipe][i]){match=false;break;}
        if(match)return treeGroundBackgrounds[recipe];
    }
    return index;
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
    float4 tex=TextureMemory{vram,r,cleanTreeGround}.texture_color(in.texcoord,d);
    uint4 previous=uint4(round(destination*float4(63.0f,63.0f,63.0f,31.0f)));
    FragmentResult result=PixelRules{r}.combine_texel(d,tex,in.color,previous,attributes,depth,perimeter);
    if(!result.rgba.a)discard_fragment();
    return {float4(float3(result.rgba.rgb)/63.0f,float(result.rgba.a)/31.0f),pack_attributes(result.attributes)};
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
        float alpha=((d.polygon>>4)&3)==1?1.0f:TextureMemory{vram,r,false}.texture_color(uv,d).a;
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
    float4 tex=TextureMemory{vram,r,true}.texture_color(in.texcoord,d);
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
        float3 albedo=TextureMemory{vram,r,true}.texture_color(hit.uv,otherDraw).rgb;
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
    TextureMemory memory{vram,r,false};
    uint c=memory.texword(0x40000+address),d=memory.texword(0x60000+address),z=d&32767;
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
    uint4 rgba=PixelRules{r}.resolve_fog(meta,c,a);
    output.write(float4(float3(rgba.rgb)/63.0f,float(rgba.a)/31.0f),p);
}

// Native-size diagnostic preview only. The display consumes the original
// high-resolution texture directly; this point selection never averages it.
kernel void g3_preview(texture2d<float,access::read> source [[texture(0)]],
    texture2d<float,access::write> output [[texture(1)]],uint2 p [[thread_position_in_grid]]) {
    if(p.x>=output.get_width() || p.y>=output.get_height())return;
    uint scale=source.get_width()/output.get_width();
    output.write(source.read(p*scale+scale/2),p);
}

#include "../g2.glsl"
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
