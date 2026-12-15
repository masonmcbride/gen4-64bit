#ifndef TEST_SOUND_STORAGE
#include <nitro.h>
#endif
#include <nnsys/snd_arc_strm_internal.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "failed: %s\n", #x); return 1; } } while (0)

#ifdef TEST_SOUND_STORAGE
#include <vct/vct_session.h>
/* Verify optimized C ownership views before testing exported labels separately. */
static int c_views(void) {
    CHECK(&gSndMainPreSleepCallback == &gSndMainState.preSleep);
    CHECK(&gSndMainPostSleepCallback == &gSndMainState.postSleep);
    for (int i = 0; i < SND_PLAYER_NUM; ++i) {
        gSndPlayerInfoNumPlaying[i].value = i + 1;
        CHECK(gSndPlayerInfo[i].playerList.numObjects == i + 1);
        gSndPlayerInfoPlayableSeqCount[i].value = i + 2;
        CHECK(gSndPlayerInfo[i].playableSeqCount == i + 2);
        gSndPlayerInfoAllocChBitFlag[i].value = i + 3;
        CHECK(gSndPlayerInfo[i].allocChBitFlag == i + 3);
        gSndPlayerInfoVolume[i].value = i + 4;
        CHECK(gSndPlayerInfo[i].volume == i + 4);
    }
    return 0;
}
/* Use exported symbols with opaque addresses: the compiler cannot infer
 * ownership from distinct extern declarations after the macros are removed. */
#undef gSndMainPreSleepCallback
#undef gSndMainPostSleepCallback
#undef gSndPlayerInfoNumPlaying
#undef gSndPlayerInfoPlayableSeqCount
#undef gSndPlayerInfoAllocChBitFlag
#undef gSndPlayerInfoVolume
#undef gSndCaptureMsgQueue
#undef gSndCaptureState
__attribute__((noinline)) static void *address(const void *p) {
    __asm__ volatile("" : "+r"(p) : : "memory");
    return (void *)p;
}
static int zero(const void *p, size_t n) {
    const unsigned char *b = p;
    while (n--) if (*b++) return 0;
    return 1;
}
/* Access the exported label through an opaque pointer. Check that writes are
 * visible through the owning struct in both directions, including at -O2. */
static int shared_storage(void *label, void *field, size_t size) {
    if (address(label) != address(field)) return 0;
    memset(address(label), 0x5a, size);
    if (*(unsigned char *)field != 0x5a) return 0;
    memset(field, 0, size);
    return zero(address(label), size);
}

#define ZERO(symbol) CHECK(zero(&(symbol), sizeof(symbol)))
#define ALIAS(label, field) CHECK(shared_storage(&(label), &(field), sizeof(label)))
#define PLAYER(i, label, field) do { \
    __typeof__(&label[0]) base = address(label); \
    CHECK(address(&base[i]) == address(&gSndPlayerInfo[i].field)); \
    CHECK((uintptr_t)address(&base[i]) - (uintptr_t)address(base) == i * sizeof(SndPlayerInfo)); \
    base[i].value = i + 1; \
    CHECK(gSndPlayerInfo[i].field == i + 1); \
    gSndPlayerInfo[i].field = i + 2; \
    CHECK(base[i].value == i + 2); \
} while (0)

int main(void) {
    ZERO(gVctControl);
    ZERO(gVctSsp);
    ALIAS(__vct, gVctControl.vct);
    ALIAS(gVctRejectSession, gVctSsp.reject);
    ALIAS(gVctServerSession, gVctSsp.server);

    ZERO(gSndMainState);
    ZERO(gSndDriverInfo);
    ZERO(gSndResourceMgr);
    ZERO(gSndWaveOuts);
    ZERO(gSndFreeSeqPlayerList);
    ZERO(gSndSeqPlayerPrioList);
    ZERO(gSndSeqPlayers);
    ZERO(gSndPlayerInfo);
    ZERO(gSndStrmListInitialized);
    ZERO(gSndStrmList);
    ZERO(gSndStrmCallbackBuffers);
    ZERO(gSndStrmChannels);
    ZERO(gSndCaptureWork);
    ZERO(gSndCurrentArc);
    ZERO(_021E0950);
    ZERO(gSndArcStrmFreeCommandList);
    ZERO(gSndArcStrmMutex);
    ZERO(gSndArcStrmCommandList);
    ZERO(gSndArcStrmPlayers);

    ALIAS(gSndMainPreSleepCallback, gSndMainState.preSleep);
    ALIAS(gSndMainPostSleepCallback, gSndMainState.postSleep);
    ALIAS(gSndCaptureMsgQueue, gSndCaptureWork.msgQueue);
    ALIAS(gSndCaptureState, gSndCaptureWork.state);
    for (int i = 0; i < SND_PLAYER_NUM; ++i) {
        PLAYER(i, gSndPlayerInfoNumPlaying, playerList.numObjects);
        PLAYER(i, gSndPlayerInfoPlayableSeqCount, playableSeqCount);
        PLAYER(i, gSndPlayerInfoAllocChBitFlag, allocChBitFlag);
        PLAYER(i, gSndPlayerInfoVolume, volume);
    }
    CHECK(c_views() == 0);
    printf("Native layout: main=%zu pre=%zu post=%zu player=%zu count=%zu playable=%zu channels=%zu volume=%zu captureQueue=%zu captureState=%zu\n",
        sizeof(SndMainState), offsetof(SndMainState, preSleep), offsetof(SndMainState, postSleep),
        sizeof(SndPlayerInfo), offsetof(SndPlayerInfo, playerList.numObjects),
        offsetof(SndPlayerInfo, playableSeqCount), offsetof(SndPlayerInfo, allocChBitFlag),
        offsetof(SndPlayerInfo, volume), offsetof(SndCaptureWork, msgQueue), offsetof(SndCaptureWork, state));
    puts("PASS native sound storage: zero initialization, aliases, all player strides and bidirectional writes");
    return 0;
}

#else
/* Exercise the original dispose callbacks with native runtime userdata. */
_Static_assert(sizeof(SNDInstData) == 12, "DS instrument record remains 12 bytes");
_Static_assert(sizeof(SNDInstPos) == 8, "DS instrument iterator remains 8 bytes");
_Static_assert(offsetof(SNDInstData, param.wave[0]) == 2, "wave number offset");
_Static_assert(offsetof(SNDInstData, param.wave[1]) == 4, "wave archive offset");
_Static_assert(_Alignof(SndHeapBlock) == 32 && sizeof(SndHeapBlock) == 64,
               "native block preserves 32-byte payload alignment");

int main(int argc,char **argv) {
    NNSSndArc arc = {0};
    SndHeapBlock block = {0};
    CHECK((uintptr_t)&arc > UINT32_MAX);
    CHECK((uintptr_t)(&block + 1) % 32 == 0);
    block.data1 = (uintptr_t)&arc;
    block.data2 = (uintptr_t)&block;
    CHECK(block.data2 == (uintptr_t)&block);
    arc.info = (void *)&block;
    arc.fat = (void *)&block;
    arc.symbol = (void *)&block;

    block.callback = InfoDisposeCallback;
    block.callback(&block + 1, block.size, block.data1, block.data2);
    CHECK(arc.info == NULL && arc.fat != NULL && arc.symbol != NULL);
    block.callback = FatDisposeCallback;
    block.callback(&block + 1, block.size, block.data1, block.data2);
    CHECK(arc.info == NULL && arc.fat == NULL && arc.symbol != NULL);
    block.callback = SymbolDisposeCallback;
    block.callback(&block + 1, block.size, block.data1, block.data2);
    CHECK(arc.symbol == NULL);
    /* Read the original SDAT FAT bytes independently of the C struct layout. */
    CHECK(argc==2);
    FILE *file=fopen(argv[1],"rb");CHECK(file);
    u32 fatOffset,fatSize;CHECK(fseek(file,0x20,SEEK_SET)==0);
    CHECK(fread(&fatOffset,4,1,file)==1 && fread(&fatSize,4,1,file)==1);
    u8 *raw=malloc(fatSize);CHECK(raw && fseek(file,fatOffset,SEEK_SET)==0);
    CHECK(fread(raw,1,fatSize,file)==fatSize);fclose(file);
    u32 count;memcpy(&count,raw+8,4);CHECK(fatSize==12+count*16);
    arc.fat=(void *)raw;
    NNSSndArc *previous=NNS_SndArcSetCurrent(&arc);
    for(u32 i=0;i<count;++i) {
        u32 size,zero[2];memcpy(&size,raw+12+i*16+4,4);memcpy(zero,raw+12+i*16+8,8);
        CHECK(zero[0]==0 && zero[1]==0);
        CHECK(NNS_SndArcGetFileSize(i)==size && NNS_SndArcGetFileAddress(i)==NULL);
    }
    u32 neighborSize;memcpy(&neighborSize,raw+12+2*16+4,4);
    NNS_SndArcSetFileAddress(1,&block);
    CHECK(NNS_SndArcGetFileAddress(1)==&block && NNS_SndArcGetFileSize(2)==neighborSize);
    NNS_SndArcSetCurrent(previous);free(raw);arc.fat=NULL;
    puts("PASS original SDAT FAT: all record sizes and zero pointer slots, native pointer update preserves neighbors");
    puts("PASS original sound dispose callbacks: >4GiB userdata, 32-byte payload alignment, fixed instrument ABI");
    return 0;
}
#endif
