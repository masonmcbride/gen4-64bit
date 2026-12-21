/* SPDX-License-Identifier: MIT
 * macOS presentation, input and PCM consumption. Nintendo execution remains on
 * the main thread; the device callback drives the original ARM7 PCM source. */
#import <AppKit/AppKit.h>
#import <AudioToolbox/AudioToolbox.h>
#import <GameController/GameController.h>
#include "../desktop.h"
#include <ntr_host.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <time.h>

@interface HGScreen : NSView <NSWindowDelegate>
@property NSBitmapImageRep *bitmap;
@property CAMetalLayer *metalSurface;
@property unsigned short buttons;
@property unsigned short pendingButtons;
@property GCController *controller;
@property uint64_t controllerGeneration;
@property unsigned short controllerButtons;
@property unsigned short pendingControllerButtons;
@property unsigned short touchX;
@property unsigned short touchY;
@property BOOL touching;
- (void)useController:(GCController *)controller;
- (void)updateController;
@end
static std::array<GCControllerButtonInput *, HG_BUTTON_COUNT> controllerKeys(GCExtendedGamepad *pad)
{
    return {pad.buttonA, pad.buttonB, pad.buttonOptions, pad.buttonMenu,
            pad.dpad.right, pad.dpad.left, pad.dpad.up, pad.dpad.down,
            pad.rightShoulder, pad.leftShoulder, pad.buttonY, pad.buttonX};
}

static void watchGamepadButtons(HGScreen *target,GCExtendedGamepad *pad)
{
    if (!pad) return;
    auto inputs = controllerKeys(pad);
    __weak HGScreen *view=target;
    __weak GCExtendedGamepad *watched=pad;
    const uint64_t generation=target.controllerGeneration;
    for (unsigned i = 0; i < inputs.size(); ++i) {
        if(!target){inputs[i].pressedChangedHandler=nil;continue;}
        unsigned short mask = 1u << i;
        inputs[i].pressedChangedHandler=^(GCControllerButtonInput *,float,BOOL pressed) {
            HGScreen *current=view;
            if(pressed && current.window.isKeyWindow &&
               current.controllerGeneration==generation &&
               current.controller.extendedGamepad==watched)
                current.pendingControllerButtons|=mask;
        };
    }
}
static unsigned short gamepadButtons(GCExtendedGamepad *pad)
{
    if (!pad) return 0;
    auto inputs = controllerKeys(pad);
    uint16_t bits = HG_StickMask(pad.leftThumbstick.xAxis.value, pad.leftThumbstick.yAxis.value);
    for (unsigned i = 0; i < inputs.size(); ++i)
        if (inputs[i].pressed) bits |= 1u << i;
    return bits;
}

static unsigned short button(unsigned short key)
{
    // Z, X, Tab, Return, arrow keys, E, Q, S, A.
    static const uint16_t keys[HG_BUTTON_COUNT] = {6, 7, 48, 36, 124, 123, 126, 125, 14, 12, 1, 0};
    return HG_KeyMask(key, keys);
}

@implementation HGScreen
- (BOOL)isFlipped { return YES; }
- (BOOL)acceptsFirstResponder { return YES; }
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }
- (void)keyDown:(NSEvent *)event {
    if ((event.modifierFlags & NSEventModifierFlagCommand) &&
        gameInput.command && gameInput.command(event.keyCode)) return;
    unsigned short pressed=button(event.keyCode);
    self.pendingButtons |= pressed & ~self.buttons;
    self.buttons |= pressed;
}
- (void)keyUp:(NSEvent *)event { self.buttons &= ~button(event.keyCode); }
- (void)windowDidResignKey:(NSNotification *)note {
    self.buttons=0;self.pendingButtons=0;self.touching=NO;
    self.controllerButtons=0;self.pendingControllerButtons=0;
}
- (void)updateController {
    if(!self.window.isKeyWindow){self.controllerButtons=0;self.pendingControllerButtons=0;return;}
    unsigned short pressed=gamepadButtons(self.controller.extendedGamepad);
    self.pendingControllerButtons|=pressed & ~self.controllerButtons;
    self.controllerButtons=pressed;
}
- (void)useController:(GCController *)controller {
    ++self.controllerGeneration;
    watchGamepadButtons(nil,self.controller.extendedGamepad);
    self.controller.extendedGamepad.valueChangedHandler=nil;
    self.controller=controller;
    self.controllerButtons=0;self.pendingControllerButtons=0;
    if(!controller)return;
    controller.handlerQueue=dispatch_get_main_queue();
    __weak HGScreen *view=self;
    const uint64_t generation=self.controllerGeneration;
    controller.extendedGamepad.valueChangedHandler=^(GCExtendedGamepad *pad,GCControllerElement *) {
        HGScreen *current=view;
        if(current.controllerGeneration==generation &&
           current.controller.extendedGamepad==pad)
            [current updateController];
    };
    watchGamepadButtons(self,controller.extendedGamepad);
    [self updateController];
}
- (void)mouseDown:(NSEvent *)event { [self mouseDragged:event]; }
- (void)mouseDragged:(NSEvent *)event {
    NSPoint p=[self convertPoint:event.locationInWindow fromView:nil];
    double scale=std::min(self.bounds.size.width/256.,self.bounds.size.height/384.);
    double x=(p.x-(self.bounds.size.width-256*scale)/2)/scale;
    double y=(p.y-(self.bounds.size.height-384*scale)/2)/scale-192;
    self.touching=x>=0 && x<256 && y>=0 && y<192;
    if(self.touching){self.touchX=x;self.touchY=y;}
}
- (void)mouseUp:(NSEvent *)event { self.touching=NO; }
- (void)drawRect:(NSRect)dirty {
    if(self.metalSurface)return;
    [[NSColor blackColor] setFill];NSRectFill(self.bounds);
    if(!self.bitmap)return;
    double scale=std::min(self.bounds.size.width/256.,self.bounds.size.height/384.);
    NSRect dest=NSMakeRect((self.bounds.size.width-256*scale)/2,(self.bounds.size.height-384*scale)/2,256*scale,384*scale);
    NSGraphicsContext.currentContext.imageInterpolation=NSImageInterpolationNone;
    [self.bitmap drawInRect:dest fromRect:NSMakeRect(0,0,256,384) operation:NSCompositingOperationCopy fraction:1 respectFlipped:YES hints:nil];
}
@end
namespace {
#include "GameIcon.inc"
HGScreen *screen; NSWindow *window; bool active;
id controllerConnected,controllerDisconnected;
NSNotificationCenter *controllerNotifications;
NSArray<GCController *> *(^controllerEnumeration)(void);
AudioQueueRef audio;
std::mutex captureLock;
HG_PCMRender pcmRender;
uint64_t frames,pcmFrames,nonzeroSamples;
double deadline, nextPreview;
bool fastForward;
const char *capture;
FILE *wav;
double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
void record(const int16_t *samples,size_t count)
{
    std::lock_guard<std::mutex> guard(captureLock);
    if(wav)fwrite(samples,4,count,wav);
    pcmFrames+=count;for(size_t i=0;i<count*2;++i)nonzeroSamples+=samples[i]!=0;
}
void consume(void *,AudioQueueRef queue,AudioQueueBufferRef buffer)
{
    auto *out=(int16_t *)buffer->mAudioData;size_t count=buffer->mAudioDataBytesCapacity/2;
    pcmRender(out,count/2);
    record(out,count/2);
    buffer->mAudioDataByteSize=(UInt32)(count*2);
    AudioQueueEnqueueBuffer(queue,buffer,0,nullptr);
}
void pump(NSDate *until)
{
    NSEvent *event;
    while((event=[NSApp nextEventMatchingMask:NSEventMaskAny untilDate:until inMode:NSDefaultRunLoopMode dequeue:YES])) {
        [NSApp sendEvent:event];
        until=[NSDate distantPast];
    }
    [NSApp updateWindows];
}
void wavHeader(FILE *f,uint32_t bytes)
{
    uint32_t header[11]={0x46464952,bytes+36,0x45564157,0x20746d66,16,0x00020001,44100,44100*4,0x00100004,0x61746164,bytes};
    rewind(f);fwrite(header,1,sizeof header,f);
}
}
int HG_RuntimeInitializeWithControllerSource(
    HG_PCMRender render,
    NSNotificationCenter *notifications,
    NSArray<GCController *> *(^enumerate)(void))
{
    @autoreleasepool {
        if(active)return 1;
        if(!render || ![NSThread isMainThread])return 0;
        HG_StartupMark("desktop_begin");
        pcmRender=render;
        [NSApplication sharedApplication];
        // Finder and run_cmd use the bundle icon. Keep the embedded fallback
        // for tools that start the build-tree executable directly.
        if (!NSBundle.mainBundle.bundleIdentifier) {
            NSData *icon = [NSData dataWithBytesNoCopy:gameIcon length:gameIcon_len freeWhenDone:NO];
            NSApp.applicationIconImage = [[NSImage alloc] initWithData:icon];
        }
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        screen=[[HGScreen alloc] initWithFrame:NSMakeRect(0,0,512,768)];

        window=[[NSWindow alloc] initWithContentRect:screen.frame styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable|NSWindowStyleMaskResizable backing:NSBackingStoreBuffered defer:NO];
        window.releasedWhenClosed=NO;
        window.title=@GAME_TITLE " — Z/X: A/B · Return: Start · arrows: D-pad";
        window.contentView=screen;window.delegate=screen;
        window.contentAspectRatio=NSMakeSize(256,384);
        [window center];[window makeKeyAndOrderFront:nil];[window makeFirstResponder:screen];
        [NSApp finishLaunching];[NSApp activateIgnoringOtherApps:YES];
        HG_StartupMark("window_ready");
        controllerNotifications=notifications;
        controllerEnumeration=enumerate;
        controllerConnected=[notifications addObserverForName:GCControllerDidConnectNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *note) {
            GCController *controller=note.object;
            if(!screen.controller && controller.extendedGamepad)[screen useController:controller];
        }];
        controllerDisconnected=[notifications addObserverForName:GCControllerDidDisconnectNotification object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *note) {
            if(screen.controller!=note.object)return;
            [screen useController:nil];
            for(GCController *controller in controllerEnumeration())
                if(controller!=note.object && controller.extendedGamepad){[screen useController:controller];break;}
        }];
        for(GCController *controller in controllerEnumeration())
            if(controller.extendedGamepad){[screen useController:controller];break;}
        capture=getenv("HEARTGOLD_CAPTURE_DIR");
        if(capture){char path[4096];snprintf(path,sizeof path,"%s/audio.wav",capture);wav=fopen(path,"wb+");if(!wav){perror(path);HG_RuntimeShutdown();return 0;}wavHeader(wav,0);}
        AudioStreamBasicDescription format={};
        HG_StartupMark("controllers_ready");
        format.mSampleRate=44100;format.mFormatID=kAudioFormatLinearPCM;
        format.mFormatFlags=kLinearPCMFormatFlagIsSignedInteger|kLinearPCMFormatFlagIsPacked;
        format.mBytesPerPacket=4;format.mFramesPerPacket=1;format.mBytesPerFrame=4;format.mChannelsPerFrame=2;format.mBitsPerChannel=16;
        OSStatus error=AudioQueueNewOutput(&format,consume,nullptr,nullptr,nullptr,0,&audio);
        if(error){fprintf(stderr,GAME_TITLE " AudioQueue initialization failed: %d\n",(int)error);HG_RuntimeShutdown();return 0;}
        const char *mute=getenv("GEN4_MUTE");
        error=AudioQueueSetParameter(audio,kAudioQueueParam_Volume,mute && !strcmp(mute,"1") ? 0.f : 0.25f);
        if(error){fprintf(stderr,GAME_TITLE " AudioQueue volume failed: %d\n",(int)error);HG_RuntimeShutdown();return 0;}
        for(int i=0;i<3;++i){AudioQueueBufferRef buffer;error=AudioQueueAllocateBuffer(audio,2048,&buffer);if(error){HG_RuntimeShutdown();return 0;}consume(nullptr,audio,buffer);}
        error=AudioQueueStart(audio,nullptr);
        if(error){fprintf(stderr,GAME_TITLE " AudioQueue start failed: %d\n",(int)error);HG_RuntimeShutdown();return 0;}
        deadline=now();active=true;atexit(HG_RuntimeShutdown);
        fprintf(stderr,GAME_TITLE " desktop ready: two 256x192 screens, stereo 44100 Hz, keyboard/touch/controller input\n");
        return 1;
    }
}
extern "C" int HG_RuntimeInitialize(HG_PCMRender render)
{
    return HG_RuntimeInitializeWithControllerSource(
        render,
        NSNotificationCenter.defaultCenter,
        ^NSArray<GCController *> *(void) {
            return GCController.controllers;
        });
}
extern "C" int HG_RuntimeActive(){return active;}
extern "C" void HG_RuntimeShutdown()
{
    if(!active && !audio && !window && !wav)return;active=false;
    [screen useController:nil];
    if(controllerConnected)[controllerNotifications removeObserver:controllerConnected];
    if(controllerDisconnected)[controllerNotifications removeObserver:controllerDisconnected];
    controllerConnected=nil;controllerDisconnected=nil;
    controllerNotifications=nil;
    controllerEnumeration=nil;
    if(audio){AudioQueueStop(audio,true);AudioQueueDispose(audio,true);audio=nullptr;}
    if(wav){wavHeader(wav,(uint32_t)(pcmFrames*4));fclose(wav);wav=nullptr;}
    [window close];window=nil;screen=nil;
    fprintf(stderr,GAME_TITLE " desktop: %llu frames, %llu stereo samples, %llu nonzero sample values\n",frames,pcmFrames,nonzeroSamples);
}
extern "C" uint16_t HG_RuntimePollInput(uint16_t *x,uint16_t *y,int *touch)
{
    @autoreleasepool {
        pump([NSDate distantPast]);
        if(!window.visible)exit(0);
        *x=screen.touchX;*y=screen.touchY;*touch=screen.touching;
        // Retain a short press even when down/up both arrive between frames.
        [screen updateController];
        uint16_t buttons=screen.buttons|screen.pendingButtons|screen.controllerButtons|screen.pendingControllerButtons;
        screen.pendingButtons=0;
        screen.pendingControllerButtons=0;
        return gameInput.filter ? gameInput.filter(buttons, *touch) : buttons;
    }
}
extern "C" void HG_RuntimePresent(const uint8_t *rgba)
{
    @autoreleasepool {
        if(!screen.bitmap)screen.bitmap=[[NSBitmapImageRep alloc] initWithBitmapDataPlanes:nullptr pixelsWide:256 pixelsHigh:384 bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bytesPerRow:1024 bitsPerPixel:32];
        memcpy(screen.bitmap.bitmapData,rgba,256*384*4);screen.needsDisplay=YES;
        [screen displayIfNeeded];
        HG_RuntimeFinishMetalFrame(rgba);
    }
}
extern "C" void HG_RuntimeSetFastForward(int enabled)
{
    if (fastForward == (enabled != 0)) return;
    fastForward = enabled != 0;
    deadline = nextPreview = now();
    const char *mute = getenv("GEN4_MUTE");
    if (audio) AudioQueueSetParameter(audio, kAudioQueueParam_Volume,
                                      fastForward || (mute && !strcmp(mute, "1")) ? 0.f : 0.25f);
}

extern "C" void HG_RuntimeFinishMetalFrame(const uint8_t *rgba)
{
    @autoreleasepool {
        if(capture && rgba && frames%30==0) {
            char path[4096];snprintf(path,sizeof path,"%s/frame-%06llu.ppm",capture,frames);
            if(FILE *f=fopen(path,"wb")){fprintf(f,"P6\n256 384\n255\n");for(size_t i=0;i<256*384;++i)fwrite(rgba+i*4,1,3,f);fclose(f);}
            std::lock_guard<std::mutex> guard(captureLock);
            if(wav){long pos=ftell(wav);wavHeader(wav,(uint32_t)(pcmFrames*4));fseek(wav,pos,SEEK_SET);fflush(wav);}
        }
        ++frames;
        if (fastForward) return;
        // Nintendo DS frame: 263 scanlines x 2130 CPU clocks at 33,513,982 Hz.
        deadline+=560190./33513982.;
        double remaining=deadline-now();
        while(remaining>0) {pump([NSDate dateWithTimeIntervalSinceNow:remaining]);remaining=deadline-now();}
        if(now()-deadline>0.1)deadline=now();
    }
}

id<CAMetalDrawable> HG_RuntimeNextMetalDrawable(id<MTLDevice> device)
{
    if(!active || !device || ![NSThread isMainThread] || !window.visible)return nil;
    // Keep every game tick and native framebuffer. Only limit Dock/window presentation.
    if (fastForward) {
        double time = now();
        if (time < nextPreview) return nil;
        nextPreview = time + 1.0 / 30;
    }
    if(!screen.metalSurface) {
        CAMetalLayer *surface=[CAMetalLayer layer];
        surface.device=device;surface.pixelFormat=MTLPixelFormatBGRA8Unorm;
        // Shader output already contains display-encoded RGB bytes. Tag them
        // for ColorSync rather than treating them as native display colors.
        CGColorSpaceRef colors=CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        surface.colorspace=colors;CGColorSpaceRelease(colors);
        surface.framebufferOnly=YES;surface.opaque=YES;surface.maximumDrawableCount=3;
        surface.allowsNextDrawableTimeout=YES;
        screen.metalSurface=surface;
        screen.layer=surface;screen.wantsLayer=YES;
        screen.bitmap=nil;
    }
    CAMetalLayer *surface=screen.metalSurface;
    CGFloat scale=window.backingScaleFactor;
    surface.contentsScale=scale;surface.frame=screen.bounds;
    CGSize size=CGSizeMake(screen.bounds.size.width*scale,screen.bounds.size.height*scale);
    if(!CGSizeEqualToSize(surface.drawableSize,size))surface.drawableSize=size;
    if(size.width<1 || size.height<1)return nil;
    id<CAMetalDrawable> drawable=[surface nextDrawable];
    static std::atomic<bool> presented{false};
    if(drawable && HG_StartupTracing() && !presented.load()) {
        [drawable addPresentedHandler:^(id<MTLDrawable> displayed) {
            if(displayed.presentedTime>0 && !presented.exchange(true))
                HG_StartupPresented(displayed.presentedTime);
        }];
    }
    return drawable;
}
