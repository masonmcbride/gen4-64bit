/* Original PCM/PSG mixer and native ARM7 registers, including >4GiB data. */
#include <nitro.h>
#include <simulator/sim_audio.h>
#include "../common/audio/native_audio.h"
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
using AudioBlock = int16_t[460];

static void render(AudioBlock &pcm)
{
    SIM_Audio_Callback(nullptr, reinterpret_cast<uint8_t *>(pcm), sizeof pcm);
}

#ifdef GEN4_TEST_MIXER_TIMING
// Observe sub-frame transitions in the generated enhanced renderer.
#include <blip_buf.h>
#include <vector>
static std::vector<unsigned> transitions;
static unsigned frameBase, previousTime;
static void observe(blip_t *buffer, unsigned time, int delta) {
    if (time < previousTime) frameBase += 65536;
    previousTime = time;
    transitions.push_back(frameBase + time);
    blip_add_delta(buffer, time, delta);
}
#define blip_add_delta observe
#include "gen4_mixer.cpp"
#undef blip_add_delta
int main() {
    SND_ExChannelInit(); SND_SeqInit(); SIM_Audio_Init(44100);
    SIM_GetConfigPtr()->masterVolume = 127;
    // 257-clock steps deliberately do not align with the old 512-clock grid.
    SND_SetupChannelPsg7(8, (SNDDuty)0, 127, SND_CHANNEL_DATASHIFT_NONE, 257, 0);
    SND_StartChannel7(8);
    AudioBlock pcm;
    for (int block = 0; block < 8; ++block)
        render(pcm);
    assert(transitions.size() > 100);
    bool subgrid = false, crossedFrame = false;
    for (unsigned time : transitions) {
        assert(time % 257 == 0);
        subgrid |= time % 512 != 0;
        crossedFrame |= time > 65536;
    }
    assert(subgrid && crossedFrame);
    SND_StopChannel7(8, 0);
}
#else
alignas(4) static int16_t wave[64];

static void test_capture()
{
    alignas(4) int16_t recorded[4] = {0, 0, 123, 456};
    static SNDSharedWork work;
    SNDCommand command{};
    command.id = SND_COMMAND_SHARED_WORK;
    command.arg[0] = reinterpret_cast<uintptr_t>(&work);
    HG_SoundCommand(&command);
    SND_SetChannelTimer7(SND_CAPTURE_0_OUT_CHANNEL, 1024);

    command.id = SND_COMMAND_SETUP_CAPTURE;
    command.arg[0] = reinterpret_cast<uintptr_t>(recorded);
    command.arg[1] = 1;
    command.arg[2] = 0;
    HG_SoundCommand(&command);
    HG_SoundSetCaptureRunning(1, TRUE);
    assert(work.captureStatus == 1);

    s32 left = 128 * 256;
    s32 right = 256 * 256;
    HG_SoundCaptureAndRoute(512, 0, 0, &left, &right);
    assert(recorded[0] == 0);
    HG_SoundCaptureAndRoute(512, 0, 0, &left, &right);
    assert(recorded[0] == 128 && work.captureStatus == 1);
    left = -256 * 256;
    HG_SoundCaptureAndRoute(1024, 0, 0, &left, &right);
    assert(recorded[1] == -256 && work.captureStatus == 0);
    assert(recorded[2] == 123 && recorded[3] == 456);

    command.id = SND_COMMAND_OUTPUT_SELECTOR;
    command.arg[0] = SND_OUTPUT_CHANNEL1;
    command.arg[1] = SND_OUTPUT_CHANNEL3;
    command.arg[2] = SND_CHANNEL_OUT_BYPASS;
    command.arg[3] = SND_CHANNEL_OUT_BYPASS;
    HG_SoundCommand(&command);
    HG_SoundCaptureAndRoute(512, 1024, -2048, &left, &right);
    assert(left == 128 && right == -256);
    assert(HG_SoundBypassChannels == ((1u << 1) | (1u << 3)));
}

// A linked command list completes once. Stopping joins the one-shot alarm.
static void test_timer_queue()
{
    SIM_pxiInit();
    static SNDSharedWork work;
    int calls = 0;
    SNDCommand shared{}, alarm{}, start{}, stop{};
    shared.id = SND_COMMAND_SHARED_WORK;
    shared.arg[0] = reinterpret_cast<uintptr_t>(&work);
    shared.next = &alarm;
    alarm.id = SND_COMMAND_SETUP_ALARM;
    alarm.arg[3] = SNDi_SetAlarmHandler(0, [](void *p) { ++*static_cast<int *>(p); }, &calls);
    alarm.next = &start;
    start.id = SND_COMMAND_START_TIMER;
    stop.id = SND_COMMAND_STOP_TIMER;
    start.arg[0] = stop.arg[0] = 1;
    start.arg[2] = stop.arg[2] = 1;
    auto send = [](SNDCommand *command) {
        assert(PXI_SendWordByFifo(PXI_FIFO_TAG_SOUND, reinterpret_cast<uPtr>(command), FALSE) == 0);
        SIM_procPXI();
    };
    send(&shared);
    assert(work.finishCommandTag == 1 && SND_IsChannelActive7(0));
    send(&stop);
    assert(work.finishCommandTag == 2 && !SND_IsChannelActive7(0) && calls == 1);
    SNDi_SetAlarmHandler(0, nullptr, nullptr);
}

int main()
{
    HG_SoundInitialize();
    assert((uintptr_t)wave>UINT32_MAX);
    for(int i=0;i<64;++i)wave[i]=i<32?12000:-12000;
    SND_SetupChannelPcm7(0,wave,SND_WAVE_FORMAT_PCM16,SND_CHANNEL_LOOP_REPEAT,0,sizeof(wave)/4,127,SND_CHANNEL_DATASHIFT_NONE,512,0);
    assert(s_SIM_sndsad[0]==(uint8_t *)wave);
    SND_StartChannel7(0);assert(SND_IsChannelActive7(0));
    uint64_t left = 0, right = 0;
    AudioBlock samples;
    for (int block = 0; block < 20; ++block) {
        render(samples);
        for (int i = 0; i < 460; i += 2) {
            left += abs(samples[i]);
            right += abs(samples[i + 1]);
        }
    }
    assert(left>100000 && right==0);
    // These previously touched literal ARM7 addresses despite SDK_PORT.
    SND_SetChannelTimer7(0,600);assert(s_SIM_sndtmr[0]==65536-600);
    SND_SetChannelVolume7(0,80,SND_CHANNEL_DATASHIFT_1BIT);assert((s_SIM_sndcnt[0]&0x37f)==0x150);
    SND_SetMasterPan7(64);assert(((s_SIM_sndcnt[0]>>16)&127)==64);
    SNDi_SetSurroundDecay7(1000);SND_SetChannelPan7(0,120);
    SND_SetMasterPan7(-1);assert(((s_SIM_sndcnt[0]>>16)&127)==120);
    SND_StopChannel7(0,0);assert(!SND_IsChannelActive7(0));
    test_timer_queue();
    test_capture();
    puts("PASS original PCM mixer, stereo pan, native channel registers, full-width PCM pointer");
}
#endif
