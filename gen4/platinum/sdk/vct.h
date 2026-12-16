#pragma once
#include <vct/vct_internal.h>
typedef VctSession VCTSession;
#include <vct/vct_ssp_internal.h>
#include <vct/vct_audio_internal.h>
typedef int VCTMode, VCTEvent;
typedef struct { BOOL activity; int scale, limit, reserved; } VCTVADInfo;
typedef struct {
    VCTSession *session;
    u32 numSession;
    int mode;
    u8 aid;
    void *audioBuffer;
    u32 audioBufferSize;
    void (*callback)(u8, VCTEvent, VCTSession *, void *);
    void *userData;
} VCTConfig;
_Static_assert(sizeof(VCTConfig) == sizeof(InitArgs), "native voice configuration");
enum { VCT_AUDIO_FRAME_LENGTH = 68, VCT_MAX_CONFERENCE_CLIENT = 4, VCT_AUDIO_BUFFER_SIZE = 1144,
       VCT_DEFAULT_AUDIO_BUFFER_COUNT = 8, VCT_MODE_PHONE = 1, VCT_MODE_CONFERENCE = 3,
       VCT_STATE_INCOMING = 4, VCT_ERROR_NONE = 0 };
enum { VCT_REQUEST_INVITE, VCT_REQUEST_BYE, VCT_REQUEST_CANCEL };
enum { VCT_RESPONSE_OK, VCT_RESPONSE_BUSY_HERE = 3, VCT_RESPONSE_TERMINATED };
enum { VCT_EVENT_INCOMING = 1, VCT_EVENT_REJECT, VCT_EVENT_BUSY, VCT_EVENT_CANCEL,
       VCT_EVENT_CONNECTED = 7, VCT_EVENT_RESPONDBYE, VCT_EVENT_DISCONNECTED,
       VCT_EVENT_TIMEOUT = 11, VCT_EVENT_ABORT };
#define VCT_HandleData(id, data, size) VCT_HandleData(id, data, size, NULL)
#define VCT_Init(config) VCT_Init((InitArgs *)(config))
enum { VCT_CODEC_G711_ULAW = 1, VCT_CODEC_2BIT_ADPCM, VCT_CODEC_3BIT_ADPCM, VCT_CODEC_4BIT_ADPCM };
