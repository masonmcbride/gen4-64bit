/* SPDX-License-Identifier: MIT
 * ARM7 command ownership and PCM handoff; synthesis stays in libntr. */
#include "native_audio.h"
#include <simulator/sim_audio.h>
#include <simulator/sim.h>
#include <nitro/snd/common/work.h>
#include <ntr_host.h>
#include <mutex>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
// The native mixer owns SDK sound state for the lifetime of the process.
SIM_config_type s_SIM_config = {};

void *win_snd_channel_bufs[32] = {0};
WIN_snd_channel_info win_snd_channels[32];
WIN_snd_channel_info win_sndi_channels[16] = {0};
WIN_snd_alarm_info win_snd_alarms[32] = {0};
SNDSharedWork *win_SNDi_SharedWork = nullptr;

extern "C" SIM_config_type *SIM_GetConfigPtr() {
    return &s_SIM_config;
}

namespace {std::mutex lock; int16_t pending[460];size_t pendingOffset=230; int masterVolume=127;}
#ifdef GEN4_AUDIO_CAPTURE

namespace {
struct CaptureUnit {
    uint8_t *buffer;
    u32 length;
    u32 position;
    u32 elapsed;
    bool pcm8;
    bool loop;
    bool running;
};

CaptureUnit capture[SND_CAPTURE_NUM];
SNDOutput output[2] = {SND_OUTPUT_MIXER, SND_OUTPUT_MIXER};

void updateCaptureStatus()
{
    if (SNDi_SharedWork) {
        SNDi_SharedWork->captureStatus = capture[0].running | (capture[1].running << 1);
    }
}

s32 selectOutput(SNDOutput route, s32 mixer, s32 channel1, s32 channel3)
{
    switch (route) {
    case SND_OUTPUT_MIXER: return mixer;
    case SND_OUTPUT_CHANNEL1: return channel1 >> 3;
    case SND_OUTPUT_CHANNEL3: return channel3 >> 3;
    case SND_OUTPUT_CHANNEL1_3: return (channel1 + channel3) >> 3;
    }
    abort();
}

void captureMixer(unsigned index, u32 cycles, s32 mixer)
{
    CaptureUnit &unit = capture[index];
    if (!unit.running) return;

    // Capture 0 and 1 share the original channel 1 and 3 timers.
    const u32 period = 0x10000u - s_SIM_sndtmr[1 + 2 * index];
    const int16_t sample = std::clamp(mixer >> 8, (s32)INT16_MIN, (s32)INT16_MAX);
    unit.elapsed += cycles;
    while (unit.elapsed >= period && unit.running) {
        unit.elapsed -= period;
        if (unit.pcm8) {
            unit.buffer[unit.position++] = static_cast<uint8_t>(sample >> 8);
        } else {
            std::memcpy(unit.buffer + unit.position, &sample, sizeof(sample));
            unit.position += sizeof(sample);
        }
        if (unit.position == unit.length) {
            unit.position = 0;
            unit.running = unit.loop;
            updateCaptureStatus();
        }
    }
}
}

u32 HG_SoundBypassChannels;

extern "C" void HG_SoundCaptureAndRoute(u32 cycles, s32 channel1, s32 channel3, s32 *left, s32 *right)
{
    captureMixer(0, cycles, *left);
    captureMixer(1, cycles, *right);
    *left = selectOutput(output[0], *left, channel1, channel3);
    *right = selectOutput(output[1], *right, channel1, channel3);
}

extern "C" void HG_SoundSetCaptureRunning(u32 mask, BOOL running)
{
    for (unsigned i = 0; i < SND_CAPTURE_NUM; ++i) {
        CaptureUnit &unit = capture[i];
        if (!(mask & (1u << i)) || unit.running == (running != FALSE)) continue;
        if (running && unit.buffer) {
            unit.position = 0;
            unit.elapsed = 0;
            unit.running = true;
        } else {
            unit.running = false;
        }
    }
    updateCaptureStatus();
}

#else
extern "C" void HG_SoundSetCaptureRunning(u32 mask, BOOL)
{
    if (mask) {
        fputs("Native sound capture is not implemented\n", stderr);
        abort();
    }
}
#endif
extern "C" void HG_SoundLock(){lock.lock();}
extern "C" void HG_SoundUnlock(){lock.unlock();}
extern "C" void HG_SoundInitialize()
{
    pendingOffset=230;
#ifdef GEN4_AUDIO_CAPTURE
    std::fill(std::begin(capture), std::end(capture), CaptureUnit{});
    output[0] = output[1] = SND_OUTPUT_MIXER;
    HG_SoundBypassChannels = 0;
#endif
    SIM_GetConfigPtr()->masterVolume=127;
    SND_ExChannelInit();SND_SeqInit();SIM_Audio_Init(44100);
}
extern "C" void HG_SoundRenderPCM(int16_t *stereo,size_t frames)
{
    // The device clock drives original 230-sample sequencer intervals. Graphics
    // stalls and window dragging cannot change the ARM7 sequencer's tempo.
    std::lock_guard<std::mutex> guard(lock);
    while(frames) {
        if(pendingOffset==230) {
            SIM_Audio_Callback(nullptr,(uint8_t *)pending,sizeof pending);
            if(SNDi_SharedWork){u16 status=0;for(int i=0;i<16;++i)if(SND_IsChannelActive7(i))status|=1<<i;SNDi_SharedWork->channelStatus=status;}
            for(auto &s:pending)s=(int32_t)s*masterVolume/127;
            pendingOffset=0;
        }
        size_t count=std::min(frames,230-pendingOffset);
        std::memcpy(stereo,pending+pendingOffset*2,count*4);
        stereo+=count*2;frames-=count;pendingOffset+=count;
    }
}
#define U(index,shift,bits) ((uint32_t)((command->arg[index]>>(shift))&((1ull<<(bits))-1)))
extern "C" void HG_SoundCommand(const SNDCommand *command)
{
    const auto *a=command->arg;
    switch(command->id) {
    case SND_COMMAND_START_SEQ:SND_StartSeq7(a[0],(void *)a[1],a[2],(SNDBankData *)a[3]);break;
    case SND_COMMAND_STOP_SEQ:SND_StopSeq7(a[0]);break;
    case SND_COMMAND_PREPARE_SEQ:SND_PrepareSeq7(a[0],(void *)a[1],a[2],(SNDBankData *)a[3]);break;
    case SND_COMMAND_START_PREPARED_SEQ:SND_StartPreparedSeq7(a[0]);break;
    case SND_COMMAND_PAUSE_SEQ:SND_PauseSeq7(a[0],a[1]);break;
    case SND_COMMAND_SKIP_SEQ:SND_SkipSeq7(a[0],a[1]);break;
    case SND_COMMAND_PLAYER_PARAM:SNDi_SetPlayerParam7(a[0],a[1],a[2],a[3]);break;
    case SND_COMMAND_TRACK_PARAM:SNDi_SetTrackParam7(U(0,0,24),a[1],a[2],a[3],U(0,24,8));break;
    case SND_COMMAND_MUTE_TRACK:SND_SetTrackMute7(a[0],a[1],(SNDSeqMute)a[2]);break;
    case SND_COMMAND_ALLOCATABLE_CHANNEL:SND_SetTrackAllocatableChannel7(a[0],a[1],a[2]);break;
    case SND_COMMAND_PLAYER_LOCAL_VAR:SNDi_SharedWork->player[a[0]].variable[a[1]]=(s16)a[2];break;
    case SND_COMMAND_PLAYER_GLOBAL_VAR:SNDi_SharedWork->globalVariable[a[0]]=(s16)a[1];break;
    case SND_COMMAND_CHANNEL_TIMER:for(int i=0;i<16;++i)if(a[0]&(1<<i))SND_SetChannelTimer7(i,a[1]);break;
    case SND_COMMAND_CHANNEL_VOLUME:for(int i=0;i<16;++i)if(a[0]&(1<<i))SND_SetChannelVolume7(i,a[1],(SNDChannelDataShift)a[2]);break;
    case SND_COMMAND_CHANNEL_PAN:for(int i=0;i<16;++i)if(a[0]&(1<<i))SND_SetChannelPan7(i,a[1]);break;
    case SND_COMMAND_SETUP_CHANNEL_PCM:SND_SetupChannelPcm7(U(0,0,16),(void *)a[1],(SNDWaveFormat)U(3,24,2),(SNDChannelLoop)U(3,26,2),U(3,0,16),U(2,0,22),U(2,24,7),(SNDChannelDataShift)U(2,22,2),U(0,16,16),U(3,16,7));break;
    case SND_COMMAND_SETUP_CHANNEL_PSG:SND_SetupChannelPsg7(a[0],(SNDDuty)a[3],U(1,0,7),(SNDChannelDataShift)U(1,8,2),U(2,8,16),U(2,0,7));break;
    case SND_COMMAND_SETUP_CHANNEL_NOISE:SND_SetupChannelNoise7(a[0],U(1,0,7),(SNDChannelDataShift)U(1,8,2),U(2,8,16),U(2,0,7));break;
#ifdef GEN4_AUDIO_CAPTURE
    case SND_COMMAND_SETUP_CAPTURE: {
        if (U(2,28,1) != SND_CAPTURE_IN_MIXER || U(2,27,1) != SND_CAPTURE_OUT_NORMAL) {
            fputs("Unsupported native sound capture routing\n", stderr);
            abort();
        }
        CaptureUnit &unit = capture[U(2,31,1)];
        u32 words = std::max(1u, U(1,0,16));
        unit = {(uint8_t *)a[0], words * 4, 0, 0, U(2,30,1) != 0, U(2,29,1) != 0, false};
        updateCaptureStatus();
        break;
    }
#endif
    case SND_COMMAND_MASTER_VOLUME:masterVolume=a[0];break;
    case SND_COMMAND_MASTER_PAN:SND_SetMasterPan7(a[0]);break;
    case SND_COMMAND_SURROUND_DECAY:SNDi_SetSurroundDecay7(a[0]);break;
    case SND_COMMAND_LOCK_CHANNEL:SND_LockChannel7(a[0],a[1]);break;
    case SND_COMMAND_UNLOCK_CHANNEL:SND_UnlockChannel7(a[0],a[1]);break;
    case SND_COMMAND_STOP_UNLOCKED_CHANNEL:SND_StopUnlockedChannel7(a[0],a[1]);break;
    case SND_COMMAND_INVALIDATE_SEQ:SND_InvalidateSeq7((void *)a[0],(void *)a[1]);break;
    case SND_COMMAND_INVALIDATE_BANK:SND_InvalidateBank7((void *)a[0],(void *)a[1]);break;
    case SND_COMMAND_INVALIDATE_WAVE:SND_InvalidateWave((void *)a[0],(void *)a[1]);break;
    case SND_COMMAND_READ_DRIVER_INFO: {
        auto *info=(SNDDriverInfo *)a[0];
        MI_CpuCopy32(&SNDi_Work,&info->work,sizeof SNDi_Work);info->workAddress=&SNDi_Work;
        for(int i=0;i<16;++i)info->chCtrl[i]=s_SIM_sndcnt[i];
        info->lockedChannels=SND_GetLockedChannel(0);break;
    }
    case SND_COMMAND_SHARED_WORK:SNDi_SharedWork=win_SNDi_SharedWork=(SNDSharedWork *)a[0];break;
    case SND_COMMAND_OUTPUT_SELECTOR:
#ifdef GEN4_AUDIO_CAPTURE
        output[0] = static_cast<SNDOutput>(a[0]);
        output[1] = static_cast<SNDOutput>(a[1]);
        HG_SoundBypassChannels = (a[2] == SND_CHANNEL_OUT_BYPASS ? 1u << 1 : 0)
                               | (a[3] == SND_CHANNEL_OUT_BYPASS ? 1u << 3 : 0);
        break;
#else
        // The original mixer implements normal stereo mixer output only.
        if(a[0]==SND_OUTPUT_MIXER && a[1]==SND_OUTPUT_MIXER && a[2]==SND_CHANNEL_OUT_MIXER && a[3]==SND_CHANNEL_OUT_MIXER)break;
        [[fallthrough]];
#endif
    default:fprintf(stderr,"Unsupported native sound command %u (%llu,%llu,%llu,%llu)\n",command->id,a[0],a[1],a[2],a[3]);abort();
    }
}
