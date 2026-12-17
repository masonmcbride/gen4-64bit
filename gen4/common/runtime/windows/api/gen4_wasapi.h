/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>

/* The unused COM slots preserve the published vtable indices. */
#pragma pack(push, 1)
typedef struct {
    WORD wFormatTag, nChannels;
    DWORD nSamplesPerSec, nAvgBytesPerSec;
    WORD nBlockAlign, wBitsPerSample, cbSize;
} WAVEFORMATEX;
#pragma pack(pop)
enum {
    COINIT_APARTMENTTHREADED = 2, CLSCTX_INPROC_SERVER = 1,
    COWAIT_DISPATCH_CALLS = 8, COWAIT_DISPATCH_WINDOW_MESSAGES = 16,
    eRender = 0, eConsole = 0, WAVE_FORMAT_PCM = 1, AUDCLNT_SHAREMODE_SHARED = 0,
    AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x40000, AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x8000000,
    AUDCLNT_BUFFERFLAGS_SILENT = 2
};
#define AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM 0x80000000u
#define GEN4_COM_INTERFACE(type) typedef struct type { const struct type##Vtbl *lpVtbl; } type; \
    struct type##Vtbl
#define GEN4_IUNKNOWN(type) void *unknown[2]; ULONG (WINAPI *Release)(type *)
GEN4_COM_INTERFACE(IMMDevice) {
    GEN4_IUNKNOWN(IMMDevice);
    HRESULT (WINAPI *Activate)(IMMDevice *, const GUID *, DWORD, void *, void **);
};
GEN4_COM_INTERFACE(IMMDeviceEnumerator) {
    GEN4_IUNKNOWN(IMMDeviceEnumerator);
    void *enumerate;
    HRESULT (WINAPI *GetDefaultAudioEndpoint)(IMMDeviceEnumerator *, int, int, IMMDevice **);
};
GEN4_COM_INTERFACE(IAudioClient) {
    GEN4_IUNKNOWN(IAudioClient);
    HRESULT (WINAPI *Initialize)(IAudioClient *, int, DWORD, int64_t, int64_t, const WAVEFORMATEX *, const GUID *);
    HRESULT (WINAPI *GetBufferSize)(IAudioClient *, UINT32 *);
    void *latency;
    HRESULT (WINAPI *GetCurrentPadding)(IAudioClient *, UINT32 *);
    void *format[3];
    HRESULT (WINAPI *Start)(IAudioClient *);
    HRESULT (WINAPI *Stop)(IAudioClient *);
    void *reset;
    HRESULT (WINAPI *SetEventHandle)(IAudioClient *, HANDLE);
    HRESULT (WINAPI *GetService)(IAudioClient *, const GUID *, void **);
};
GEN4_COM_INTERFACE(IAudioRenderClient) {
    GEN4_IUNKNOWN(IAudioRenderClient);
    HRESULT (WINAPI *GetBuffer)(IAudioRenderClient *, UINT32, BYTE **);
    HRESULT (WINAPI *ReleaseBuffer)(IAudioRenderClient *, UINT32, DWORD);
};
#undef GEN4_COM_INTERFACE
#undef GEN4_IUNKNOWN
#define IMMDeviceEnumerator_GetDefaultAudioEndpoint(p,...) (p)->lpVtbl->GetDefaultAudioEndpoint(p,__VA_ARGS__)
#define IMMDevice_Activate(p,...) (p)->lpVtbl->Activate(p,__VA_ARGS__)
#define IAudioClient_Initialize(p,...) (p)->lpVtbl->Initialize(p,__VA_ARGS__)
#define IAudioClient_SetEventHandle(p,h) (p)->lpVtbl->SetEventHandle(p,h)
#define IAudioClient_GetService(p,...) (p)->lpVtbl->GetService(p,__VA_ARGS__)
#define IAudioClient_GetBufferSize(p,n) (p)->lpVtbl->GetBufferSize(p,n)
#define IAudioClient_GetCurrentPadding(p,n) (p)->lpVtbl->GetCurrentPadding(p,n)
#define IAudioClient_Start(p) (p)->lpVtbl->Start(p)
#define IAudioClient_Stop(p) (p)->lpVtbl->Stop(p)
#define IAudioRenderClient_GetBuffer(p,...) (p)->lpVtbl->GetBuffer(p,__VA_ARGS__)
#define IAudioRenderClient_ReleaseBuffer(p,...) (p)->lpVtbl->ReleaseBuffer(p,__VA_ARGS__)
#define IAudioRenderClient_Release(p) (p)->lpVtbl->Release(p)
#define IAudioClient_Release(p) (p)->lpVtbl->Release(p)
#define IMMDevice_Release(p) (p)->lpVtbl->Release(p)
#define IMMDeviceEnumerator_Release(p) (p)->lpVtbl->Release(p)

GEN4_IMPORT(ole32, HRESULT, CoInitializeEx, void *, DWORD);
GEN4_IMPORT(ole32, HRESULT, CoCreateInstance, const GUID *, void *, DWORD, const GUID *, void **);
GEN4_IMPORT(ole32, void, CoUninitialize, void);
GEN4_IMPORT(ole32, HRESULT, CoWaitForMultipleHandles, DWORD, DWORD, ULONG, HANDLE *, DWORD *);
GEN4_IMPORT(avrt, HANDLE, AvSetMmThreadCharacteristicsW, LPCWSTR, DWORD *);
GEN4_IMPORT(avrt, BOOL, AvRevertMmThreadCharacteristics, HANDLE);
