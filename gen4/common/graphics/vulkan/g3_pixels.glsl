/* SPDX-License-Identifier: MIT */
// Nintendo DS geometry and pixel rules from ds_graphics.metal.
uint vram_byte(uint address) { return (vram[address>>2]>>((address&3u)*8u))&255u; }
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
uvec3 rgb5(uint c) { return uvec3(c&31,(c>>5)&31,(c>>10)&31); }
int wrap(int x,int size,bool repeat,bool flip) {
    if(!repeat)return clamp(x,0,size-1);
    if(flip && ((x&size)!=0))return size-1-(x&(size-1));
    return x&(size-1);
}
vec4 texture_color(vec2 uv,Draw d) {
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
    if(format!=7)color=palword(palette+ci*2);
    return vec4(vec3(rgb5(color))/31.0f,float(alpha)/31.0f);
}
uvec3 expand5(uvec3 c) { return c*2u+uvec3(greaterThan(c,uvec3(0))); }
uvec4 unpack_attributes(Pixel p) { return uvec4(p.depth,p.attributes&63u,(p.attributes>>6)&127u,(p.attributes>>13)&15u); }
uint pack_attributes(uvec4 a) { return a.y|(a.z<<6)|(a.w<<13); }
uint pack_color(uvec3 c,uint a) { return c.r|(c.g<<6)|(c.b<<12)|(a<<18); }
uvec3 unpack_color(uint c) { return uvec3(c,c>>6,c>>12)&63u; }
