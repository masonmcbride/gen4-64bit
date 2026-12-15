/* SPDX-License-Identifier: MIT */
struct G2Engine {
    uint display,background[4],blend,alpha,fade,brightness;
    uint win0h,win0v,win1h,win1v,winin,winout,backdrop,scroll;
};
struct G2Line { G2Engine engine[2];uint power; };
#ifdef __METAL_VERSION__
using vec3 = float3;
using uvec2 = uint2;
struct G2Layers { array<const device uchar4 *, 18> data [[id(0)]]; };
struct ComposeParameters { uint has3d,scale; };
#else
layout(local_size_x=16, local_size_y=8) in;
const uint screenPixels=256u*384u;
#define uchar4 uvec4
#define uchar3 uvec3
layout(std430, set=0, binding=0) readonly buffer Scanlines { G2Line lines[]; };
layout(std430, set=0, binding=1) readonly buffer Layers { uint layerData[]; };
layout(std430, set=0, binding=2) readonly buffer Scene { uint scene[]; };
layout(std430, set=0, binding=3) writeonly buffer Output { uint pixels[]; };
layout(push_constant) uniform ComposeParameters { uint sceneScale, scale; } parameters;

uvec3 rgb5(uint c) { return uvec3(c&31u,(c>>5)&31u,(c>>10)&31u); }
uvec4 unpack_pixel(uint p) { return uvec4(p,p>>8,p>>16,p>>24)&255u; }
uvec4 layer_pixel(uint index,uint offset) { return unpack_pixel(layerData[index*screenPixels+offset]); }
#endif

bool window_range(uint p,uint bounds) {
    uint first=bounds>>8,last=bounds&255;
    return first<=last ? p>=first && p<last : p>=first || p<last;
}
vec3 color8(uint c) { return floor((vec3(rgb5(c))*527.0f+23.0f)/64.0f); }

// Composite logical UI, scaled display and reference frames with the same DS rules.
#ifdef __METAL_VERSION__
uchar4 compose_pixel(constant G2Layers &layers,const device G2Line *lines,
    constant ComposeParameters &parameters,texture2d<float,access::read> g3,uint2 p) {
#define layer_pixel(index, offset) layers.data[index][offset]
#else
uchar4 compose_pixel(uvec2 p) {
#endif
    uint scale=parameters.scale;
    uvec2 pixel=p/scale;
    uint y=pixel.y%192;
    bool top=pixel.y<192,sub=(lines[y].power>>15)!=0u ? !top : top;
    G2Engine e=lines[y].engine[uint(sub)];
    uint offset=(383-y-(top?0:192))*256+pixel.x;
    uint mask=63;
    if((e.display&0xe000u)!=0u) {
        if(((e.display&0x2000u)!=0u)&&window_range(pixel.x,e.win0h)&&window_range(y,e.win0v))mask=e.winin&63;
        else if(((e.display&0x4000u)!=0u)&&window_range(pixel.x,e.win1h)&&window_range(y,e.win1v))mask=(e.winin>>8)&63;
        else mask=(e.winout>>((((e.display&0x8000u)!=0u)&&layer_pixel(16u+uint(sub),offset).a!=0u)?8:0))&63;
    }
    vec3 c=color8(e.backdrop);
    uint current=5,mode=((mask&32u)!=0u)?(e.blend>>6)&3:0;
    if(((e.display>>16)&3)==0 || ((e.display&128u)!=0u))c=vec3(255);
    else for(int priority=3;priority>=0;--priority) {
        // BG0 wins ties, then OBJ wins ties against BG. No per-pixel sort.
        for(int n=3;n>=0;--n) {
            if((e.background[n]&3)!=uint(priority) || ((mask&(1u<<n))==0u))continue;
            uchar4 s=layer_pixel(uint(sub)*4+uint(n),offset);
            bool is3d=!sub&&n==0&&((e.display&8u)!=0u)&&((e.display&256u)!=0u);
            if(is3d) {
                uint sx=(pixel.x+e.scroll)&511;
#ifdef __METAL_VERSION__
                uint sceneScale=parameters.has3d ? g3.get_width()/256u : 0u;
#else
                uint sceneScale=parameters.sceneScale;
#endif
                uvec2 subpixel=((p%scale)*2u+1u)*sceneScale/(2u*scale);
                uvec2 samplePosition=uvec2(sx,y)*sceneScale+subpixel;
#ifdef __METAL_VERSION__
                s=(sceneScale!=0u && sx<256u)
                    ? uchar4(round(g3.read(samplePosition)*255.0f)) : uchar4(0);
#else
                s=(sceneScale!=0u && sx<256u)
                    ? unpack_pixel(scene[samplePosition.y*256u*sceneScale+samplePosition.x]) : uchar4(0);
#endif
            }
            if(s.a==0u)continue;
            float a=min(16u,e.alpha&31)/16.0f,b=min(16u,(e.alpha>>8)&31)/16.0f;
            if(!sub&&n==0&&((e.display&8u)!=0u)) {
                uint alpha5=(uint(s.a)*31+127)/255;a=(alpha5+1)/32.0f;b=1-a;
            }
            float f=min(16u,e.fade&31)/16.0f;
            vec3 rgb=vec3(s.rgb);
            if(!sub&&n==0&&((e.display&8u)!=0u)&&s.a<255&&((e.blend&(1u<<(8u+current)))!=0u))c=min(vec3(255),rgb*a+c*b);
            else if(mode==1&&((e.blend&(1u<<n))!=0u)&&((e.blend&(1u<<(8u+current)))!=0u))c=min(vec3(255),rgb*a+c*b);
            else if(mode==2&&((e.blend&(1u<<n))!=0u))c=rgb+(255-rgb)*f;
            else if(mode==3&&((e.blend&(1u<<n))!=0u))c=rgb*(1-f);
            else c=rgb;
            current=uint(n);
        }
        uchar4 obj=layer_pixel(8+uint(sub)*4+uint(priority),offset);
        if(((mask&16u)!=0u)&&obj.a!=0u) {
            bool semi=obj.a==254,bitmap=obj.a<=16;
            float a=bitmap ? float(obj.a)/16.0f : min(16u,e.alpha&31)/16.0f;
            float b=bitmap ? 1-a : min(16u,(e.alpha>>8)&31)/16.0f;
            float f=min(16u,e.fade&31)/16.0f;
            vec3 rgb=vec3(obj.rgb);
            if(((mask&32u)!=0u)&&((e.blend&(1u<<(8u+current)))!=0u)&&(semi||bitmap||(mode==1&&((e.blend&16u)!=0u))))c=min(vec3(255),rgb*a+c*b);
            else if(!semi&&!bitmap&&mode==2&&((e.blend&16u)!=0u))c=rgb+(255-rgb)*f;
            else if(!semi&&!bitmap&&mode==3&&((e.blend&16u)!=0u))c=rgb*(1-f);
            else c=rgb;
            current=4;
        }
    }
    float f=min(16u,e.brightness&31)/16.0f;
    if((e.brightness>>14)==1)c+=(255-c)*f;
    else if((e.brightness>>14)==2)c*=1-f;
    return uchar4(uchar3(clamp(c,0.0f,255.0f)),255);
}

#ifdef __METAL_VERSION__
#undef layer_pixel
#else
void main() {
    uvec2 p=gl_GlobalInvocationID.xy;
    uint width=256u*parameters.scale, height=384u*parameters.scale;
    if(p.x>=width || p.y>=height)return;
    uvec4 c=compose_pixel(p);
    pixels[p.y*width+p.x]=c.r|(c.g<<8)|(c.b<<16)|(c.a<<24);
}
#endif
