// Native ARM64 VCT BSS; original owners: lib/asm/vct_bss.o and lib/asm/vct_control_bss.o.
// Exact offsets and SSP aliases verified against original C layouts.
#if defined(_WIN32)
.section .bss,"bw"
#define HG_SYMBOL(name) name
#else
.section __DATA,__bss
#define HG_SYMBOL(name) _##name
#endif
.p2align 3
.p2align 3
.globl HG_SYMBOL(gVctDecoderList)
HG_SYMBOL(gVctDecoderList):
.space 16
.p2align 2
.globl HG_SYMBOL(gVctDecoderCount)
HG_SYMBOL(gVctDecoderCount):
.space 12
.p2align 3
.globl HG_SYMBOL(gVctAudioQueueHead)
HG_SYMBOL(gVctAudioQueueHead):
.space 24
.p2align 2
.globl HG_SYMBOL(gVctAudioQueueCount)
HG_SYMBOL(gVctAudioQueueCount):
.space 12
.p2align 3
.globl HG_SYMBOL(gVctAudioQueueTail)
HG_SYMBOL(gVctAudioQueueTail):
.space 24
.p2align 3
.globl HG_SYMBOL(gVctSsp)
HG_SYMBOL(gVctSsp):
.space 48
.globl HG_SYMBOL(gVctRejectSession)
HG_SYMBOL(gVctRejectSession):
.space 32
.globl HG_SYMBOL(gVctServerSession)
HG_SYMBOL(gVctServerSession):
.space 32
.p2align 3
.globl HG_SYMBOL(gVctPacketBuffers)
HG_SYMBOL(gVctPacketBuffers):
.space 16
.p2align 3
.globl HG_SYMBOL(gVctControl)
HG_SYMBOL(gVctControl):
.space 56
.p2align 3
.globl HG_SYMBOL(__vct)
HG_SYMBOL(__vct):
.space 40
.p2align 3
.globl HG_SYMBOL(hg_vct_arena_end)
HG_SYMBOL(hg_vct_arena_end):
