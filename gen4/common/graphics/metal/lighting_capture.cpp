/* SPDX-License-Identifier: MIT */
#include "lighting_capture.h"
#include <array>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <cstdio>
#include <utility>

namespace {
struct Frame { std::array<HG_LightSurface,HG_LIGHT_SURFACES> surfaces; size_t count=0; };
Frame frames[2];
unsigned writing=0;
G3NativeMatrix lastProjection={};
HG_LightVector inverse[4];
uint32_t camera=0;
bool haveProjection=false,validProjection=false;
HG_LightVector rgb(const uint8_t *c) { return {c[0]/31.f,c[1]/31.f,c[2]/31.f,0}; }

bool invert_projection(const G3NativeMatrix *projection)
{
#if defined(__APPLE__)
    simd_float4x4 p;
    for(unsigned r=0;r<4;++r)for(unsigned c=0;c<4;++c)p.columns[r][c]=projection->m[r][c]/4096.f;
    float determinant=simd_determinant(p);
    if(!std::isfinite(determinant)||std::abs(determinant)<=1e-12f)return false;
    auto result=simd_inverse(p);
    for(unsigned i=0;i<4;++i)inverse[i]=result.columns[i];
#else
    // The DS rows become columns. Augment with identity and pivot each column.
    double rows[4][8]{};
    for(unsigned r=0;r<4;++r) {
        for(unsigned c=0;c<4;++c)rows[r][c]=projection->m[c][r]/4096.0;
        rows[r][r+4]=1.0;
    }
    double determinant=1.0;
    for(unsigned c=0;c<4;++c) {
        unsigned pivot=c;
        for(unsigned r=c+1;r<4;++r)
            if(std::abs(rows[r][c])>std::abs(rows[pivot][c]))pivot=r;
        if(rows[pivot][c]==0.0)return false;
        std::swap(rows[c],rows[pivot]);
        const double scale=rows[c][c];
        determinant*=scale;
        for(double &value:rows[c])value/=scale;
        for(unsigned r=0;r<4;++r) {
            if(r==c)continue;
            const double factor=rows[r][c];
            for(unsigned i=0;i<8;++i)rows[r][i]-=factor*rows[c][i];
        }
    }
    if(!std::isfinite(determinant)||std::abs(determinant)<=1e-12)return false;
    for(unsigned c=0;c<4;++c)
        for(unsigned r=0;r<4;++r)
            inverse[c][r]=static_cast<float>(rows[r][c+4]);
#endif
    return true;
}
}
bool HG_LightingEnabled() {
    static const bool enabled=[] {
        const char *v=std::getenv("HEARTGOLD_LIGHTING");
        if(!v || !std::strcmp(v,"original"))return false;
        if(!std::strcmp(v,"raytraced"))return true;
        std::fprintf(stderr,"HEARTGOLD_LIGHTING must be original or raytraced\n");
        std::abort();
    }();
    return enabled;
}
void HG_LightingReset() {
    frames[0].count=frames[1].count=0;writing=0;camera=0;haveProjection=false;
}
uint32_t HG_LightingCapture(const G3NativeMatrix *projection,const G3NativeLighting *lights,
    const int32_t (*clip)[4],const int32_t (*uv)[2],const int32_t (*color)[3],
    unsigned count,uint32_t polygon,uint32_t texture,uint32_t palette,uint32_t control) {
    if(!HG_LightingEnabled())return 0;
    if(count<3 || count>4)return 0;
    Frame &frame=frames[writing];
    // Reject the entire enhanced frame on overflow; never present an incomplete
    // occluder set as if it were a valid lighting solution.
    if(frame.count>=HG_LIGHT_SURFACES) { frame.count=HG_LIGHT_SURFACES+1;return 0; }
    if(!haveProjection || std::memcmp(&lastProjection,projection,sizeof(*projection))) {
        lastProjection=*projection;haveProjection=true;++camera;
        validProjection=invert_projection(projection);
    }
    HG_LightSurface &s=frame.surfaces[frame.count];s={};
    s.flags[0]=polygon&15;s.flags[1]=polygon;s.flags[2]=texture;
    s.flags[3]=palette;s.flags[4]=control;s.flags[5]=camera;s.flags[6]=count;
    bool valid=validProjection;
    if(valid)for(unsigned i=0;i<4;++i)s.inverseProjection[i]=inverse[i];
    for(unsigned i=0;i<4;++i) {
        s.direction[i]={lights->direction[i][0]/512.f,lights->direction[i][1]/512.f,lights->direction[i][2]/512.f,0};
        s.lightColor[i]=rgb(lights->color[i]);
    }
    s.diffuse=rgb(lights->diffuse);s.ambient=rgb(lights->ambient);
    s.specular=rgb(lights->specular);s.emission=rgb(lights->emission);
    for(unsigned i=0;i<count;++i) {
        HG_LightVector p={clip[i][0]/4096.f,clip[i][1]/4096.f,clip[i][2]/4096.f,clip[i][3]/4096.f};
        if(validProjection) {
#if defined(__APPLE__)
            simd_float4x4 matrix = {inverse[0], inverse[1], inverse[2], inverse[3]};
            p=simd_mul(matrix,p);
#else
            p=inverse[0]*p.x+inverse[1]*p.y+inverse[2]*p.z+inverse[3]*p.w;
#endif
            if(!std::isfinite(p.w)||std::abs(p.w)<1e-8f)valid=false;
            else p/=p.w;
        }
        for(unsigned c=0;c<3;++c)if(!std::isfinite(p[c]))valid=false;
        s.position[i]=p;
        s.texcoord[i]={uv[i][0]/16.f,uv[i][1]/16.f,0,0};
        s.color[i]={color[i][0]/31.f,color[i][1]/31.f,color[i][2]/31.f,1};
    }
    s.flags[7]=valid;
    return uint32_t(++frame.count); // zero remains the untagged vertex sentinel
}
void HG_LightingSwap() {
    writing^=1;frames[writing].count=0;haveProjection=false;camera=0;
}
const HG_LightSurface *HG_LightingPending(size_t *count) {
    const Frame &f=frames[writing^1];
    *count=HG_LightingEnabled()?f.count:0;
    return *count&&*count<=HG_LIGHT_SURFACES?f.surfaces.data():nullptr;
}
