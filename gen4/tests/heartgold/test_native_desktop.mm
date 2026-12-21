/* Exercise real Cocoa event delivery and the native stereo output queue. */
#import <AppKit/AppKit.h>
#import <GameController/GameController.h>
#include <ntr_host.h>
#include "../../common/graphics/graphics_memory.h"
#import <QuartzCore/CAMetalLayer.h>
#include "../../heartgold/os/trainer_input.h"
#include <cassert>
#include <cstring>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <vector>
#include <mutex>
#include <condition_variable>
#include <chrono>
static std::mutex audioLock;
static std::condition_variable audioAdvanced;
static uint64_t audioFrames;
static void tone(int16_t *samples,size_t frames)
{
    {
        std::lock_guard<std::mutex> guard(audioLock);
        for(size_t i=0;i<frames;++i)
            samples[i*2]=samples[i*2+1]=(int16_t)(1000*sin((audioFrames+i)*6.283185307179586*440/44100));
        audioFrames+=frames;
    }
    audioAdvanced.notify_one();
}
extern int HG_RuntimeInitializeWithControllerSource(
    HG_PCMRender render,
    NSNotificationCenter *notifications,
    NSArray<GCController *> *(^enumerate)(void));

static NSWindow *fixtureWindow;

static void focusWindow(NSWindow *window)
{
    [NSApp activateIgnoringOtherApps:YES];
    [window makeKeyAndOrderFront:nil];

    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:2.0];

    while (!window.isKeyWindow || !NSApp.isActive) {
        if ([deadline timeIntervalSinceNow] <= 0)
            break;

        NSEvent *event = [NSApp
            nextEventMatchingMask:NSEventMaskAny
            untilDate:deadline
            inMode:NSDefaultRunLoopMode
            dequeue:YES];

        if (event)
            [NSApp sendEvent:event];

        [NSApp updateWindows];
    }

    assert(NSApp.isActive);
    assert(window.isKeyWindow);
}

static uint16_t poll(uint16_t *x,uint16_t *y,int *touch){return HG_RuntimePollInput(x,y,touch);}
static void key(NSEventType type,unsigned code,NSTimeInterval timestamp=0)
{
    NSEvent *event=[NSEvent keyEventWithType:type location:NSZeroPoint modifierFlags:0 timestamp:timestamp windowNumber:fixtureWindow.windowNumber context:nil characters:@"" charactersIgnoringModifiers:@"" isARepeat:NO keyCode:code];
    [NSApp postEvent:event atStart:NO];
}
static void mouse(NSEventType type,double x,double y)
{
    NSView *view=fixtureWindow.contentView;
    double scale=std::min(view.bounds.size.width/256.,view.bounds.size.height/384.);
    NSPoint p=NSMakePoint((view.bounds.size.width-256*scale)/2+(x+0.5)*scale,(view.bounds.size.height-384*scale)/2+(y+192.5)*scale);
    p=[view convertPoint:p toView:nil];
    NSEvent *event=[NSEvent mouseEventWithType:type location:p modifierFlags:0 timestamp:0 windowNumber:fixtureWindow.windowNumber context:nil eventNumber:0 clickCount:1 pressure:1];
    [NSApp postEvent:event atStart:NO];
}
namespace trainer {
static uint32_t location=78;
static struct {uint32_t x,z;} object={414,168};
static struct {void *object;} avatar={&object};
static struct {void *location,*avatar;} field={&location,&avatar};
static uint32_t stats[13]={100,100,0,20,0,0,252,0,0,0,0,0,123};
static bool busy=false;
static uint32_t get(void *,int field,void *){assert(field>=0&&field<13);return stats[field];}
static int task(void *){return busy;}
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
    NSString *file = [NSFileManager.defaultManager.currentDirectoryPath stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
    NSData *data=[NSJSONSerialization dataWithJSONObject:config options:0 error:NULL];
    assert([data writeToFile:file atomically:YES]);
    assert(HG_TrainerConfigure(file.UTF8String)==0);
    assert([[NSFileManager defaultManager] removeItemAtPath:file error:NULL]);
}
static void check_route()
{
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
    puts("PASS: native A pulses, outbound/heal/return, task completion, tree facing, EV stop, identity, manual override and divergence");
}
} // namespace trainer

int main(int argc,char **argv)
{
    @autoreleasepool {
        if (argc == 2 && !std::strcmp(argv[1], "--trainer")) {
            trainer::check_route();
            return 0;
        }
        NSNotificationCenter *controllerEvents =
            [[NSNotificationCenter alloc] init];

        // Only this process's zero-timestamp fixtures should reach the test window.
        // A player typing or clicking while CTest has focus can otherwise change the mask.
        const NSEventMask input = NSEventMaskKeyDown | NSEventMaskKeyUp |
            NSEventMaskLeftMouseDown | NSEventMaskLeftMouseDragged | NSEventMaskLeftMouseUp;
        id monitor = [NSEvent addLocalMonitorForEventsMatchingMask:input handler:^NSEvent *(NSEvent *event) {
            return event.timestamp == 0 ? event : nil;
        }];
        assert(HG_RuntimeInitializeWithControllerSource(
            tone, controllerEvents,
            ^NSArray<GCController *> *(void) {
                return @[];
            }));
        for(NSWindow *candidate in NSApp.windows)
            if([candidate.title hasPrefix:@"HeartGold"])fixtureWindow=candidate;
        assert(fixtureWindow && fixtureWindow.visible);
        {
            std::unique_lock<std::mutex> guard(audioLock);
            uint64_t before=audioFrames;
            // Device consumption must advance without any game/render frames.
            assert(audioAdvanced.wait_for(guard,std::chrono::seconds(1),[&]{return audioFrames>before;}));
        }
        std::vector<uint8_t> initial(256*384*4,255);
        for(int i=0;i<3;++i)HG_RuntimePresent(initial.data());
        focusWindow(fixtureWindow);
        uint16_t x,y;int touch;
        key(NSEventTypeKeyDown,6,1.0);  // Ignore non-fixture input.
        assert(poll(&x,&y,&touch)==0 && !touch);
        // Exercise the production hot-plug path using Apple's writable
        // controller snapshot, including a press between two game frames.
        GCController *controller=[GCController controllerWithExtendedGamepad];
        GCExtendedGamepad *pad=controller.extendedGamepad;
        [controllerEvents postNotificationName:GCControllerDidConnectNotification object:controller];
        [pad.buttonA setValue:1];assert(poll(&x,&y,&touch)==1);
        key(NSEventTypeKeyDown,36);assert(poll(&x,&y,&touch)==9);
        key(NSEventTypeKeyUp,36);[pad.buttonA setValue:0];assert(poll(&x,&y,&touch)==0);
        [pad.buttonB setValue:1];[pad.buttonY setValue:1];[pad.buttonX setValue:1];
        assert(poll(&x,&y,&touch)==(2|1024|2048));
        [pad.buttonB setValue:0];[pad.buttonY setValue:0];[pad.buttonX setValue:0];
        [pad.leftThumbstick setValueForXAxis:0.2f yAxis:-0.2f];assert(poll(&x,&y,&touch)==0);
        [pad.leftThumbstick setValueForXAxis:-0.8f yAxis:0.8f];assert(poll(&x,&y,&touch)==(32|64));
        [pad.leftThumbstick setValueForXAxis:0 yAxis:0];assert(poll(&x,&y,&touch)==0);
        [pad.dpad setValueForXAxis:1 yAxis:-1];assert(poll(&x,&y,&touch)==(16|128));
        [pad.dpad setValueForXAxis:0 yAxis:0];assert(poll(&x,&y,&touch)==0);
        [pad.leftShoulder setValue:1];[pad.rightShoulder setValue:1];[pad.buttonMenu setValue:1];
        assert(poll(&x,&y,&touch)==(512|256|8));
        [pad.leftShoulder setValue:0];[pad.rightShoulder setValue:0];[pad.buttonMenu setValue:0];
        assert(poll(&x,&y,&touch)==0);
        [pad.buttonA setValue:1];
        // Snapshot setters update state without emitting hardware callbacks.
        // Deliver the registered callback, including a delayed down event
        // whose live button state has already advanced to released.
        GCControllerButtonValueChangedHandler pressed=pad.buttonA.pressedChangedHandler;
        assert(pressed);
        [pad.buttonA setValue:0];
        pressed(pad.buttonA,1,YES);pressed(pad.buttonA,0,NO);
        assert(poll(&x,&y,&touch)==1);assert(poll(&x,&y,&touch)==0);
        [pad.buttonA setValue:1];assert(poll(&x,&y,&touch)==1);
        NSWindow *otherWindow = [[NSWindow alloc]
            initWithContentRect:NSMakeRect(0,0,100,100)
            styleMask:NSWindowStyleMaskTitled
            backing:NSBackingStoreBuffered
            defer:NO];

        focusWindow(otherWindow);
        assert(!fixtureWindow.isKeyWindow);
        assert(poll(&x,&y,&touch)==0);
        [pad.buttonA setValue:0];
        focusWindow(fixtureWindow);
        [otherWindow orderOut:nil];
        assert(fixtureWindow.isKeyWindow);
        assert(poll(&x,&y,&touch)==0);
        [pad.buttonA setValue:1];assert(poll(&x,&y,&touch)==1);
        [controllerEvents postNotificationName:GCControllerDidDisconnectNotification object:controller];
        pressed(pad.buttonA,1,YES); // a queued callback from the removed pad
        assert(poll(&x,&y,&touch)==0);
        [pad.buttonA setValue:0];
        [controllerEvents postNotificationName:GCControllerDidConnectNotification object:controller];
        pressed(pad.buttonA,1,YES); // previous connection
        [pad.buttonB setValue:1];

        uint16_t reconnected=poll(&x,&y,&touch);
        if(reconnected!=2)
            fprintf(stderr,
                "Reconnect: mask=%#x expected=2 key=%d A=%d B=%d\n",
                (unsigned)reconnected,
                (int)fixtureWindow.isKeyWindow,
                (int)pad.buttonA.pressed,
                (int)pad.buttonB.pressed);
        assert(reconnected==2);
        [controllerEvents postNotificationName:GCControllerDidDisconnectNotification object:controller];
        assert(poll(&x,&y,&touch)==0);
        // Route playback yields to the first physical input in the desktop poll.
        trainer::configure();
        assert(poll(&x,&y,&touch)==64 && HG_TrainerPhase()==1);
        // Start and A arrive through Cocoa, including a held key across frames.
        key(NSEventTypeKeyDown,36);assert(poll(&x,&y,&touch)==8);
        assert(HG_TrainerPhase()==0);
        key(NSEventTypeKeyDown,6);assert(poll(&x,&y,&touch)==9);
        assert(poll(&x,&y,&touch)==9);
        key(NSEventTypeKeyUp,36);assert(poll(&x,&y,&touch)==1);
        key(NSEventTypeKeyUp,6);assert(poll(&x,&y,&touch)==0);
        // Measure queued Cocoa delivery through the real input path. This
        // excludes device transport, frame scheduling and display latency.
        std::vector<double> inputLatency;
        for(unsigned i=0;i<64;++i) {
            const auto start=std::chrono::steady_clock::now();
            key(NSEventTypeKeyDown,6);
            assert(poll(&x,&y,&touch)==1);
            inputLatency.push_back(std::chrono::duration<double,std::milli>(
                std::chrono::steady_clock::now()-start).count());
            key(NSEventTypeKeyUp,6);
            assert(poll(&x,&y,&touch)==0);
        }
        std::sort(inputLatency.begin(),inputLatency.end());
        printf("INPUT_DELIVERY samples=64 median_ms=%.3f p95_ms=%.3f max_ms=%.3f (queued Cocoa event to poll return)\n",
            inputLatency[32],inputLatency[60],inputLatency.back());
        // Both events may arrive during a slow frame or synchronous map load.
        key(NSEventTypeKeyDown,1);key(NSEventTypeKeyUp,1); // S: DS X / menu
        assert(poll(&x,&y,&touch)==1024);
        assert(poll(&x,&y,&touch)==0);
        mouse(NSEventTypeLeftMouseDown,100,80);poll(&x,&y,&touch);assert(touch && x==100 && y==80);
        mouse(NSEventTypeLeftMouseDragged,255,191);poll(&x,&y,&touch);assert(touch && x==255 && y==191);
        mouse(NSEventTypeLeftMouseUp,255,191);poll(&x,&y,&touch);assert(!touch);
        mouse(NSEventTypeLeftMouseDown,20,-100);poll(&x,&y,&touch);assert(!touch);
        std::vector<uint8_t> rgba(256*384*4,255);
        for(int i=0;i<256*384;++i){rgba[i*4]=i/256<192?255:0;rgba[i*4+1]=0;rgba[i*4+2]=i/256<192?0:255;}
        for(int i=0;i<8;++i)HG_RuntimePresent(rgba.data());
        // Verify the actual Cocoa drawing path, not just the source buffer.
        NSView *view=fixtureWindow.contentView;
        NSBitmapImageRep *paint=[view bitmapImageRepForCachingDisplayInRect:view.bounds];
        [view cacheDisplayInRect:view.bounds toBitmapImageRep:paint];
        NSColor *top=[[paint colorAtX:paint.pixelsWide/2 y:paint.pixelsHigh/4] colorUsingColorSpace:NSColorSpace.deviceRGBColorSpace];
        NSColor *bottom=[[paint colorAtX:paint.pixelsWide/2 y:paint.pixelsHigh*3/4] colorUsingColorSpace:NSColorSpace.deviceRGBColorSpace];
        fprintf(stderr,"paint %ldx%ld top %.3f %.3f %.3f bottom %.3f %.3f %.3f\n",(long)paint.pixelsWide,(long)paint.pixelsHigh,top.redComponent,top.greenComponent,top.blueComponent,bottom.redComponent,bottom.greenComponent,bottom.blueComponent);
        if(argc>1)[[paint representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:[NSString stringWithUTF8String:argv[1]] atomically:YES];
        assert(top.redComponent>top.blueComponent+0.6 && top.redComponent>top.greenComponent+0.5);
        assert(bottom.blueComponent>bottom.redComponent+0.6 && bottom.blueComponent>bottom.greenComponent+0.5);
        // The real game path hosts CAMetalLayer and presents the shared texture.
        alignas(16384) static uint8_t layerStorage[18][256*384*4];
        const uint8_t *layers[18];for(unsigned i=0;i<18;++i)layers[i]=layerStorage[i];
        for(unsigned i=0;i<256*384;++i){layerStorage[0][i*4]=255;layerStorage[0][i*4+3]=255;layerStorage[4][i*4+2]=255;layerStorage[4][i*4+3]=255;}
        for(unsigned i=0;i<4;++i) {
            auto *lines=HG_G2BeginFrame(layers);assert(lines);
            for(unsigned y=0;y<192;++y){lines[y]={};lines[y].power=1<<15;for(auto &e:lines[y].engine)e.display=(1<<16)|(1<<8);}
            assert(HG_G2EndFrame(1));
        }
        assert([view.layer isKindOfClass:CAMetalLayer.class]);
        auto stable=HG_GraphicsGetMemoryStats();assert(stable.presented_frames==4);
        [fixtureWindow setContentSize:NSMakeSize(600,900)];
        assert(HG_G2BeginFrame(layers));assert(HG_G2EndFrame(1));
        auto resized=HG_GraphicsGetMemoryStats();
        assert(stable.buffers==resized.buffers && stable.textures==resized.textures && stable.shared_views==resized.shared_views);
        CAMetalLayer *surface=(CAMetalLayer *)view.layer;
        CGColorSpaceRef expectedColors=CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        assert(surface.colorspace && CFEqual(surface.colorspace,expectedColors));
        CGColorSpaceRelease(expectedColors);
        assert(surface.drawableSize.width==view.bounds.size.width*fixtureWindow.backingScaleFactor);
        // Losing focus must release held keys and touch.
        key(NSEventTypeKeyDown,6);assert(poll(&x,&y,&touch)==1);
        [fixtureWindow.delegate windowDidResignKey:[NSNotification notificationWithName:NSWindowDidResignKeyNotification object:fixtureWindow]];
        assert(poll(&x,&y,&touch)==0 && !touch);
        // Exercise the same close action as the window's red button.
        [NSEvent removeMonitor:monitor];
        [fixtureWindow performClose:nil];
        assert(!view.window.visible);
        puts("PASS native window, Cocoa keyboard and touch events, focus reset, stereo audio queue");
        fflush(stdout);
        HG_RuntimePollInput(&x,&y,&touch); // closes the process through the real runtime path
        assert(false && "closed runtime must exit");
    }
}
