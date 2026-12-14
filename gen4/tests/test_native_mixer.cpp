/* Original PCM/PSG mixer and native ARM7 registers, including >4GiB data. */
#include <nitro.h>
#include <simulator/sim_audio.h>
#include "../common/runtime/runtime.h"
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
alignas(4) static int16_t wave[64];

#ifdef GEN4_AUDIO_CAPTURE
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

#endif

int main()
{
    HG_SoundInitialize();
    assert((uintptr_t)wave>UINT32_MAX);
    for(int i=0;i<64;++i)wave[i]=i<32?12000:-12000;
    SND_SetupChannelPcm7(0,wave,SND_WAVE_FORMAT_PCM16,SND_CHANNEL_LOOP_REPEAT,0,sizeof(wave)/4,127,SND_CHANNEL_DATASHIFT_NONE,512,0);
    assert(s_SIM_sndsad[0]==(uint8_t *)wave);
    SND_StartChannel7(0);assert(SND_IsChannelActive7(0));
    uint64_t left=0,right=0;int16_t samples[460];
    for(int block=0;block<20;++block){SIM_Audio_Callback(nullptr,(uint8_t *)samples,sizeof samples);for(int i=0;i<230;++i){left+=abs(samples[i*2]);right+=abs(samples[i*2+1]);}}
    assert(left>100000 && right==0);
    // These previously touched literal ARM7 addresses despite SDK_PORT.
    SND_SetChannelTimer7(0,600);assert(s_SIM_sndtmr[0]==65536-600);
    SND_SetChannelVolume7(0,80,SND_CHANNEL_DATASHIFT_1BIT);assert((s_SIM_sndcnt[0]&0x37f)==0x150);
    SND_SetMasterPan7(64);assert(((s_SIM_sndcnt[0]>>16)&127)==64);
    SNDi_SetSurroundDecay7(1000);SND_SetChannelPan7(0,120);
    SND_SetMasterPan7(-1);assert(((s_SIM_sndcnt[0]>>16)&127)==120);
    SND_StopChannel7(0,0);assert(!SND_IsChannelActive7(0));
#ifdef GEN4_AUDIO_CAPTURE
    test_capture();
#endif
    puts("PASS original PCM mixer, stereo pan, native channel registers, full-width PCM pointer");
}
