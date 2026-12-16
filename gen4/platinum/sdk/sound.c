#include <nnsys.h>
#include <nitro/snd/common/work.h>
#include <nitro/snd/common/capture.h>

u32 NNS_SndPlayerGetTick(NNSSndHandle *handle)
{
    return handle && handle->player ? SND_GetPlayerTickCounter(handle->player->playerNo) : 0;
}

static struct {
    PlatinumFilter run;
    void *argument;
    u32 bytes;
    int format;
} filter;

static void filter_block(void *context)
{
    SndCaptureState *state = context;
    if (!state->isActive || state->type != 1) return;
    filter.run((u8 *)state->bufferL + state->pos, (u8 *)state->bufferR + state->pos,
               filter.bytes, filter.format, filter.argument);
    state->pos = (state->pos + filter.bytes) % state->bufSize;
}

static BOOL capture(void *buffer, u32 size, int format, int rate, int volume,
                    int divisions, PlatinumFilter callback, void *argument)
{
    SndCaptureState *state = &gSndCaptureState;
    const u32 channels = (1 << 1) | (1 << 3);
    u32 bytes = size / 2;
    if (!buffer || !bytes || (size & 63) || rate <= 0 || divisions <= 0 || bytes % divisions)
        return FALSE;
    if (state->isActive) NNSi_SndCaptureStop();
    if ((gSndResourceMgr.lockedCaptures & 3) || !NNS_SndLockChannel(channels)) return FALSE;
    int alarm = callback ? NNS_SndAllocAlarm() : -1;
    if (callback && alarm < 0) {
        NNS_SndUnlockChannel(channels);
        return FALSE;
    }
    gSndResourceMgr.lockedCaptures |= 3;
    MI_CpuFill8(buffer, 0, size);
    *state = (SndCaptureState){
        .type = callback != NULL, .bufferL = buffer, .bufferR = (u8 *)buffer + bytes,
        .bufSize = bytes, .volume = volume, .chBitFlag = channels, .lockedChBitFlag = channels,
        .capBitFlag = 3, .alarmNo = alarm,
    };
    NNSi_SndFaderInit(&state->fader);
    NNSi_SndFaderSet(&state->fader, volume << 8, 0);
    int timer = SND_TIMER_CLOCK / rate;
    if (callback) timer = (timer + 16) & ~31;
    BOOL pcm16 = format == NNS_SND_CAPTURE_FORMAT_PCM16;
    for (int channel = 0; channel < 2; channel++) {
        void *dest = channel ? state->bufferR : state->bufferL;
        SND_SetupChannelPcm(1 + 2 * channel, pcm16, dest, 1, 0, bytes / 4, volume,
                            0, timer, channel ? 127 : 0);
        SND_SetupCapture(channel, format, dest, bytes / 4, TRUE, SND_CAPTURE_IN_MIXER, SND_CAPTURE_OUT_NORMAL);
    }
    if (callback) {
        filter.run = callback;
        filter.argument = argument;
        filter.bytes = bytes / divisions;
        filter.format = format;
        unsigned ticks = timer >> 5;
        unsigned period = ticks * (filter.bytes >> pcm16);
        SND_SetupAlarm(alarm, period + ticks * (32 >> pcm16), period, filter_block, state);
        SND_SetOutputSelector(1, 2, 1, 1);
    }
    state->isActive = TRUE;
    SND_StartTimer(channels, 3, callback ? 1U << alarm : 0, 0);
    return TRUE;
}

BOOL NNS_SndCaptureStartReverb(void *buffer, u32 size, int format, int rate, int volume)
{
    return capture(buffer, size, format, rate, volume, 1, NULL, NULL);
}

void NNS_SndCaptureSetReverbVolume(int volume, int frames)
{
    SndCaptureState *state = &gSndCaptureState;
    if (state->isActive && !state->type)
        NNSi_SndFaderSet(&state->fader, volume << 8, frames);
}

BOOL NNS_SndCaptureStartEffect(void *buffer, u32 size, int format, int rate, int divisions,
                               PlatinumFilter callback, void *argument)
{
    return callback && capture(buffer, size, format, rate, 127, divisions, callback, argument);
}

void NNS_SndCaptureStopEffect(void)
{
    if (gSndCaptureState.isActive && gSndCaptureState.type == 1) NNSi_SndCaptureStop();
}
