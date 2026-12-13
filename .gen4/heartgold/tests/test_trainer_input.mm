#import <Foundation/Foundation.h>
#include "../hardware_drivers/os/trainer_input.h"
#include <cassert>
#include <cstdio>

static uint32_t location=78;
static struct {uint32_t x,z;} object={414,168};
static struct {void *object;} avatar={&object};
static struct {void *location,*avatar;} field={&location,&avatar};
static uint32_t stats[13]={100,100,0,20,0,0,252,0,0,0,0,0,123};
static bool busy=false;
static uint32_t get(void *,int field,void *){assert(field>=0&&field<13);return stats[field];}
static int task(void *){return busy;}
static NSString *file;
static NSDictionary *step(unsigned map,unsigned x,unsigned z,unsigned key){return @{@"p":@[@(map),@(x),@(z)],@"key":@(key)};}
static void configure() {
    location=78;object={414,168};stats[0]=100;stats[3]=20;stats[4]=0;stats[12]=123;busy=false;
    NSDictionary *config=@{
      @"fs":@((uintptr_t)&field),@"mon":@((uintptr_t)stats),@"getter":@((uintptr_t)get),@"task":@((uintptr_t)task),
      @"layout":@[@0,@8,@0,@0,@4],@"fields":@[@0,@1,@2,@3],@"evs":@[@4,@5,@6,@7,@8,@9],
      @"item":@10,@"pokerus":@11,@"personality":@12,@"identity":@123,
      @"config":@{@"tree":@{@"p":@[@78,@414,@168],@"facing":@64},@"heal_facing":@64,
        @"routes":@{@"heal":@[step(78,414,168,16),step(78,415,168,64),step(81,8,13,0)],
                    @"return":@[step(81,8,13,128),step(78,415,168,32),step(78,414,168,0)]}}};
    NSData *data=[NSJSONSerialization dataWithJSONObject:config options:0 error:NULL];
    assert([data writeToFile:file atomically:YES]);
    assert(HG_TrainerConfigure(file.UTF8String)==0);
}
int main() { @autoreleasepool {
    file=[NSTemporaryDirectory() stringByAppendingPathComponent:[[NSUUID UUID].UUIDString stringByAppendingString:@".json"]];
    configure();
    for(int i=1;i<=19;++i)assert(HG_TrainerPollInput(0)==(i<=12?64:i==19?1:0));
    assert(HG_TrainerSetMode(2)==0);
    for(int i=1;i<=13;++i)assert(HG_TrainerPollInput(0)==(i%12==1?1:0));
    assert(HG_TrainerSetMode(1)==0);
    stats[3]=0;
    assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==3);
    assert(HG_TrainerSetMode(2)==-1); // Reject encounters on the healing path.
    assert(HG_TrainerPollInput(0)==16);
    object.x=415;assert(HG_TrainerPollInput(0)==64);
    busy=true;assert(HG_TrainerPollInput(0)==0); // Warp task must finish first.
    busy=false;location=81;object={8,13};
    assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==4);
    for(int i=0;i<12;++i)assert(HG_TrainerPollInput(0)==64);
    stats[3]=20;busy=true;
    for(int i=0;i<150;++i)HG_TrainerPollInput(0);
    assert(HG_TrainerPhase()==4); // Full PP does not mean nurse dialogue ended.
    busy=false;assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==5);
    assert(HG_TrainerPollInput(0)==128);
    location=78;object={415,168};assert(HG_TrainerPollInput(0)==32);
    object={414,168};assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==1);
    assert(HG_TrainerPollInput(0)==64); // Face the tree again before A.
    configure();stats[4]=252;
    assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==0);
    assert(HG_TrainerSetMode(1)==-1);
    configure();stats[12]=124;
    assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==0);
    configure();assert(HG_TrainerPollInput(2)==2&&HG_TrainerPhase()==0);
    configure();stats[3]=0;HG_TrainerPollInput(0);object={1,1};
    assert(HG_TrainerPollInput(0)==0&&HG_TrainerPhase()==0);
    assert(HG_TrainerConfigure("/no-such-trainer-config")==-1);
    [[NSFileManager defaultManager] removeItemAtPath:file error:NULL];
    puts("PASS: native A pulses, outbound/heal/return, task completion, tree facing, EV stop, identity, manual override and divergence");
} }
