// Exercise the generated renderer against real SDK channels and blip_buf.
#include <nitro.h>
#include <simulator/sim_audio.h>
#include <blip_buf.h>
#include <cassert>
#include <cstdint>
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
#include "sim_audio_enhanced.cpp"
#undef blip_add_delta
int main() {
    SND_ExChannelInit(); SND_SeqInit(); SIM_Audio_Init(44100);
    SIM_GetConfigPtr()->masterVolume = 127;
    // 257-clock steps deliberately do not align with the old 512-clock grid.
    SND_SetupChannelPsg7(8, (SNDDuty)0, 127, SND_CHANNEL_DATASHIFT_NONE, 257, 0);
    SND_StartChannel7(8);
    int16_t pcm[460];
    for (int block = 0; block < 8; ++block)
        SIM_Audio_Callback(nullptr, (uint8_t *)pcm, sizeof pcm);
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
