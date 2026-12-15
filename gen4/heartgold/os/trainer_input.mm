#import <Foundation/Foundation.h>
#include "trainer_input.h"
#include "unicode_text.h"
#include "desktop.h"
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <array>
#include <vector>
#include <string>
#include <cstdio>

static bool nameCommand(uint16_t key)
{
    if (!HG_NameActive()) return false;
    switch (key) {
    case 32: HG_NameEdit(); return true;
    case 9: HG_NamePaste(); return true;
    default: return false;
    }
}

// Desktop-only test executables don't link the game engine.
extern "C" __attribute__((weak)) uint16_t HG_EVInput(uint16_t buttons, int)
{
    return buttons;
}
static uint16_t filterInput(uint16_t buttons, bool touch)
{
    if (HG_TrainerPhase()) {
        if (touch) HG_TrainerSetMode(0);
        return HG_TrainerPollInput(buttons);
    }
    return HG_EVInput(buttons, touch);
}

const HG_DesktopInput gameInput = {nameCommand, filterInput};

namespace {
struct Tile { uint32_t map,x,z; bool operator==(const Tile &b)const{return map==b.map&&x==b.x&&z==b.z;} };
struct Step { Tile tile; uint16_t key; };
struct Controller {
    int phase=0;
    uintptr_t fs=0,mon=0;
    uint32_t (*get)(void *,int,void *)=nullptr;
    int (*task)(void *)=nullptr;
    std::array<int,4> fields{}; // HP, max HP, status, DragonBreath PP
    std::array<int,6> evs{};
    int item=0,pokerus=0,personality=0;
    uint32_t identity=0;
    size_t location=0,avatar=0,object=0,x=0,z=0;
    Tile tree{};
    uint16_t treeFacing=0,nurseFacing=0;
    std::vector<Step> out,back;
    size_t index=0;
    unsigned ticks=0,stalled=0,lastCheck=0;
    std::string status="stopped";
} c;
template<class T> bool read(uintptr_t p,T &v) {
    mach_vm_size_t got=0;
    return p && mach_vm_read_overwrite(mach_task_self(),p,sizeof(v),
        (mach_vm_address_t)&v,&got)==KERN_SUCCESS && got==sizeof(v);
}
bool position(Tile &p) {
    uintptr_t loc=0,av=0,obj=0;
    return read(c.fs+c.location,loc)&&read(c.fs+c.avatar,av)&&
        read(av+c.object,obj)&&read(loc,p.map)&&read(obj+c.x,p.x)&&read(obj+c.z,p.z)&&
        p.map<4096&&p.x<65536&&p.z<65536;
}
uint32_t mon(int field){return c.get((void *)c.mon,field,nullptr);}
uint16_t stop(const char *why) {
    c.phase=0;c.status=why;
    fprintf(stderr,"[trainer] %s\n",why);
    return 0;
}
bool direction(int key){return key==16||key==32||key==64||key==128;}
bool tile(NSArray *a,Tile &t) {
    if(![a isKindOfClass:[NSArray class]]||a.count!=3)return false;
    for(id v in a)if(![v isKindOfClass:[NSNumber class]]||[v longLongValue]<0)return false;
    t={(uint32_t)[a[0] unsignedIntValue],(uint32_t)[a[1] unsignedIntValue],(uint32_t)[a[2] unsignedIntValue]};
    return t.map<4096&&t.x<65536&&t.z<65536;
}
bool path(NSArray *rows,std::vector<Step> &out) {
    if(![rows isKindOfClass:[NSArray class]]||rows.count<2||rows.count>4096)return false;
    for(id row in rows) {
        if(![row isKindOfClass:[NSDictionary class]])return false;
        Step s{};if(!tile(row[@"p"],s.tile))return false;
        int k=[row[@"key"] intValue];if(k!=0&&!direction(k))return false;
        s.key=k;out.push_back(s);
    }
    if(out.back().key)return false;
    for(size_t i=0;i+1<out.size();++i) {
        auto &a=out[i];auto &b=out[i+1];
        if(!direction(a.key))return false;
        if(a.tile.map==b.tile.map) {
            int dx=(int)b.tile.x-(int)a.tile.x,dz=(int)b.tile.z-(int)a.tile.z;
            int key=dx==1&&dz==0?16:dx==-1&&dz==0?32:dx==0&&dz==-1?64:dx==0&&dz==1?128:0;
            if(key!=a.key)return false;
        }
    }
    return true;
}
bool healingNeeded(){return mon(c.fields[0])*4<mon(c.fields[1])*3||mon(c.fields[2])||mon(c.fields[3])<3;}
}

extern "C" __attribute__((used)) int HG_TrainerConfigure(const char *pathName) {
    c=Controller{};
    @autoreleasepool {
        if(!pathName)return -1;
        NSData *data=[NSData dataWithContentsOfFile:[NSString stringWithUTF8String:pathName]];
        NSDictionary *d=data?[NSJSONSerialization JSONObjectWithData:data options:0 error:nil]:nil;
        if(![d isKindOfClass:[NSDictionary class]])return -1;
        c.fs=[d[@"fs"] unsignedLongLongValue];c.mon=[d[@"mon"] unsignedLongLongValue];
        c.get=(decltype(c.get))[d[@"getter"] unsignedLongLongValue];
        c.task=(decltype(c.task))[d[@"task"] unsignedLongLongValue];
        NSArray *layout=d[@"layout"],*fields=d[@"fields"],*evs=d[@"evs"];
        if(![layout isKindOfClass:[NSArray class]]||layout.count!=5||
           ![fields isKindOfClass:[NSArray class]]||fields.count!=4||
           ![evs isKindOfClass:[NSArray class]]||evs.count!=6||!c.fs||!c.mon||!c.get||!c.task)return -1;
        size_t *offsets[]={&c.location,&c.avatar,&c.object,&c.x,&c.z};
        for(int i=0;i<5;++i){*offsets[i]=[layout[i] unsignedLongValue];if(*offsets[i]>4096)return -1;}
        for(int i=0;i<4;++i)c.fields[i]=[fields[i] intValue];
        for(int i=0;i<6;++i)c.evs[i]=[evs[i] intValue];
        c.item=[d[@"item"] intValue];c.pokerus=[d[@"pokerus"] intValue];
        c.personality=[d[@"personality"] intValue];c.identity=[d[@"identity"] unsignedIntValue];
        NSDictionary *config=d[@"config"];
        if(![config isKindOfClass:[NSDictionary class]]||!tile(config[@"tree"][@"p"],c.tree))return -1;
        c.treeFacing=[config[@"tree"][@"facing"] intValue];
        c.nurseFacing=[config[@"heal_facing"] intValue];
        if(c.tree.map!=78||!direction(c.treeFacing))return -1;
        id routes=config[@"routes"];
        if(routes[@"heal"]||routes[@"return"]) {
            if(!direction(c.nurseFacing)||!path(routes[@"heal"],c.out)||!path(routes[@"return"],c.back)||
               !(c.out.front().tile==c.tree)||!(c.back.back().tile==c.tree)||
               !(c.out.back().tile==c.back.front().tile))return -1;
        }
        Tile p{};
        if(!position(p)||!(p==c.tree))return -1;
        c.phase=1;c.status="Headbutting tree";
        return 0;
    }
}
extern "C" __attribute__((used)) int HG_TrainerSetMode(int mode) {
    if(mode==0){stop("stopped by command");return 0;}
    if(!c.get||!c.fs||!c.phase)return -1;
    if(mode==2&&c.phase!=1)return -1; // No approved encounters while travelling.
    if(mode!=1&&mode!=2)return -1;
    c.phase=mode;c.ticks=0;c.stalled=0;
    c.status=mode==1?"Headbutting tree":"Battle A pulses";
    return 0;
}
extern "C" __attribute__((used)) int HG_TrainerPhase(){return c.phase;}
extern "C" __attribute__((used)) const char *HG_TrainerStatus(){return c.status.c_str();}
extern "C" uint16_t HG_TrainerPollInput(uint16_t physical) {
    if(!c.phase)return physical;
    if(physical){stop("manual input; automation stopped");return physical;}
    ++c.ticks;
    if(c.ticks>(c.phase==2?12000u:36000u))return stop("input timeout; inspect game");
    if(c.phase==2)return c.ticks%12==1?1:0;
    if(c.task((void *)c.fs)) {
        // Let warp and Headbutt scripts finish normally. Only nurse/tree
        // dialogue receives A; never walk during a script task.
        return (c.phase==1||c.phase==4)&&c.ticks%18==1?1:0;
    }
    Tile p{};
    if(!position(p))return stop("invalid position; inspect game");
    if(c.phase==1) {
        if(!(p==c.tree))return stop("left the recorded tree tile");
        if(c.ticks==1||c.ticks%60==0) {
            if(mon(c.personality)!=c.identity)return stop("Giratina changed; inspect party");
            unsigned hp=mon(c.evs[0]),total=0;for(int field:c.evs)total+=mon(field);
            if(hp>=252)return stop("HP training complete: 252 EV target reached");
            unsigned held=mon(c.item),gain=held==294?5:1;
            if(held>=289&&held<294)return stop("remove the non-HP Power item");
            if(held==215)gain*=2;if(mon(c.pokerus))gain*=2;
            if(hp+gain>252||total+gain>510)return stop("next KO exceeds EV budget");
            if(healingNeeded()) {
                if(c.out.empty())return stop("healing needed; record a round trip first");
                c.phase=3;c.index=0;c.stalled=0;c.ticks=0;c.status="Walking to Nurse Joy";
                return 0;
            }
        }
        return c.ticks<=12?c.treeFacing:(c.ticks%18==1?1:0);
    }
    if(c.phase==4) {
        if(!(p==c.out.back().tile))return stop("left the nurse tile before healing");
        if(c.ticks>=120&&c.ticks-c.lastCheck>=30) {
            c.lastCheck=c.ticks;
            if(mon(c.fields[0])==mon(c.fields[1])&&!healingNeeded()) {
                c.phase=5;c.index=0;c.ticks=0;c.stalled=0;c.status="Returning to tree";return 0;
            }
        }
        return c.ticks<=12?c.nurseFacing:(c.ticks%18==1?1:0);
    }
    auto &route=c.phase==3?c.out:c.back;
    if(c.index>=route.size())return stop("invalid route index");
    if(!(p==route[c.index].tile)) {
        if(c.index+1>=route.size()||!(p==route[c.index+1].tile))return stop("route diverged; inspect game");
        ++c.index;c.stalled=0;
    }
    if(c.index+1==route.size()) {
        c.phase=c.phase==3?4:1;c.ticks=0;c.stalled=0;c.lastCheck=0;
        c.status=c.phase==4?"Healing at Nurse Joy":"Headbutting tree";return 0;
    }
    if(++c.stalled>240)return stop("route blocked; inspect game");
    return route[c.index].key;
}
