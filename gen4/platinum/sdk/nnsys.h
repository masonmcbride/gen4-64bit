#pragma once
/* Platinum names for the shared library's native structures and DS data formats. */
#include_next <nnsys.h>
#include <nnsys/g2d_internal.h>
#include <nnsys/g3d_internal.h>
#include <nnsys/g3d_util_internal.h>
#include <nnsys/g3d_render_internal.h>
#include <nnsys/g2d_renderer_internal.h>
#include <nnsys/gfd_internal.h>
#include <nnsys/fnd_internal.h>
extern NNSFndList gFndRootHeapList;
#define NNS_FndCreateFrmHeap(start, size) NNS_FndCreateFrmHeapEx(start, size, 0)
#define NNS_FndFindContainHeap(address) FindContainHeap(&gFndRootHeapList, address)
#include <nnsys/snd_arc_internal.h>

typedef OamManagerInstance NNSG2dOamManagerInstance;
typedef struct { s16 maxX, maxY, minX, minY; } NNSG2dCellBoundingRectS16;
typedef G3dResMat NNSG3dResMat;
typedef G3dResMatData NNSG3dResMatData;
typedef struct { u16 offset; u8 numIdx, flag; } NNSG3dResDictTexToMatIdxData;
typedef NNSG3dResDictTexToMatIdxData NNSG3dResDictPlttToMatIdxData;
typedef G3dResTexData NNSG3dResDictTexData;
typedef G3dResPlttData NNSG3dResDictPlttData;
typedef struct { u32 address[10]; } NNSGfdFrmTexVramState;
typedef struct { u32 address[2]; } NNSGfdFrmPlttVramState;
typedef struct NNSSndArcBankInfo NNSSndArcBankInfo;
typedef SndArcWaveArcInfo NNSSndArcWaveArcInfo;
typedef int NNSSndCaptureOutputEffectType, NNSSndCaptureFormat, NNSSndStrmCallbackStatus, NNSSndStrmFormat;
#define NNSSndStrm SndStrm
#define NNS_SND_CAPTURE_OUTPUT_EFFECT_NORMAL 0
#define NNS_SND_ARC_LOAD_SEQ 1
#define NNS_SND_ARC_LOAD_BANK 2
#define NNS_SND_ARC_LOAD_WAVE 4
#define NNS_SND_WAVEOUT_INVALID_HANDLE NULL
#define NNS_SND_CAPTURE_FORMAT_PCM8 1
#define NNS_SND_CAPTURE_FORMAT_PCM16 0
#define NNS_SND_STRM_CALLBACK_SETUP 0
#define NNS_SND_STRM_TIMER_CLOCK (SND_TIMER_CLOCK / 32)
#define NNS_SND_STRM_FORMAT_PCM16 1
#define NNS_G2D_VRAM_ADDR_NOT_INITIALIZED 0xffffffffU
#define NNS_G2D_VRAM_ADDR_NONE NNS_G2D_VRAM_ADDR_NOT_INITIALIZED
#define NNS_G2D_OAMTYPE_MAIN 0
#define NNS_G2D_OAMTYPE_SUB 1
#define NNS_G2D_OAM_AFFINE_IDX_NONE 0xfffe
#define NNS_G2D_1D_MAPPING_CHAR_SIZE 0xffff
#define NNS_G2D_VRAM_TYPE_2DBOTH 3
#define NNS_G2D_RENDERERFLIP_NONE 0
#define NNS_G2D_RENDERERFLIP_H 1
#define NNS_G2D_RENDERERFLIP_V 2
#define NNS_G2D_AFFINEENABLE_SCALE 2
#define NNS_G2D_AFFINEENABLE_ROTATE 4
#define NNS_FND_HEAP_INVALID_HANDLE NULL
#define NNS_GFD_ALLOC_FROM_LOW 1
#define NNS_G3D_RESTEX4x4_LOADED 1
#define NNS_G3D_TEXIMAGE_PARAM_TEX_ADDR_MASK 0xffff
#define NNS_G3D_TEXIMAGE_PARAM_TEXFMT_SHIFT 26
#define NNS_G3D_TEXIMAGE_PARAM_TEXFMT_MASK (7 << NNS_G3D_TEXIMAGE_PARAM_TEXFMT_SHIFT)
#define NNS_G3D_TEXIMAGE_PARAM_S_SIZE_SHIFT 20
#define NNS_G3D_TEXIMAGE_PARAM_S_SIZE_MASK (7 << NNS_G3D_TEXIMAGE_PARAM_S_SIZE_SHIFT)
#define NNS_G3D_TEXIMAGE_PARAM_T_SIZE_SHIFT 23
#define NNS_G3D_TEXIMAGE_PARAM_T_SIZE_MASK (7 << NNS_G3D_TEXIMAGE_PARAM_T_SIZE_SHIFT)

#include <nnsys/g3d/model_inline.h>
#define NNS_G3D_NULL_ASSERT(ptr) ((void)0)
#define NNS_GfdGetTexKeySize(key) ((((key) >> 16) & 0x7fff) << 4)
#define NNS_GfdGetPlttKeySize(key) (((key) >> 16) << 3)
#define NNS_G2dGetCellAnimationAnimCtrl(anim) (&(anim)->animCtrl)
#define NNS_G2dGetMCAnimAnimCtrl(anim) (&(anim)->animCtrl)
#define NNS_G2dGetCellAnimationCurrentCell(anim) ((anim)->pCurrentCell)
#define NNS_G2dCellHasBR(cell) (((cell)->cellAttr >> 11) & 1)
#define NNS_G2dGetCellBoundingRect(cell) ((const NNSG2dCellBoundingRectS16 *)((cell) + 1))
#define NNS_G2dGetCellBoundingSphereR(cell) (((cell)->cellAttr & 63) << 2)
void NNS_G2dInitRenderSurface(NNSG2dRenderSurface *);
void NNS_G2dAddRendererTargetSurface(NNSG2dRendererInstance *, NNSG2dRenderSurface *);
u16 NNS_G2dGetOamManagerOamCapacity(const OamManagerInstance *);
BOOL NNS_G2dEntryOamManagerOam(OamManagerInstance *, const GXOamAttr *, u16);
u16 NNS_G2dMakeCellToOams(GXOamAttr *, u16, const NNSG2dCellData *, const MtxFx22 *,
                          const NNSG2dFVec2 *, u16, BOOL);
#define NNS_G3dGlbGetCameraMtx() (&NNS_G3dGlb.cameraMtx)
#define NNS_G3dGlbGetProjectionMtx() (&NNS_G3dGlb.projMtx)
#define NNS_G3dGlbGetCameraTarget() (&NNS_G3dGlb.camTarget)
#define NNS_G3dGlbGetInvCameraMtx NNS_G3dGlbGetInvV
static inline void NNS_G3dGlbSetProjectionMtx(const MtxFx44 *matrix) {
    NNS_G3dGlb.projMtx = *matrix;
    NNS_G3dGlb.flag &= ~(NNS_G3D_GLB_FLAG_INVPROJ_UPTODATE | NNS_G3D_GLB_FLAG_INVCAMERAPROJ_UPTODATE);
}
#define NNS_G3dMdlUseGlbPolygonID(m) NNSi_G3dModifyPolygonAttrMask(m, FALSE, 63 << 24)
#define NNS_G3dMdlUseMdlPolygonID(m) NNSi_G3dModifyPolygonAttrMask(m, TRUE, 63 << 24)
#define NNS_G3dMdlUseGlbAlpha(m) NNSi_G3dModifyPolygonAttrMask(m, FALSE, 31 << 16)
#define NNS_G3dMdlUseMdlAlpha(m) NNSi_G3dModifyPolygonAttrMask(m, TRUE, 31 << 16)
#define NNS_G3dGetMdlInfo(m) (&(m)->info)
#define NNS_G3dGetNodeInfo(m) (&(m)->nodeInfo)
#define NNS_G3dGetNodeIdxByName(n, name) NNS_G3dGetResDictIdxByName(&(n)->dict, name)
static inline const NNSG3dResName *NNS_G3dGetNodeNameByIdx(const NNSG3dResNodeInfo *nodes, unsigned i) {
    const NNSG3dResDict *d = &nodes->dict;
    const NNSG3dResDictEntryHeader *entries = (const void *)((const u8 *)d + d->ofsEntry);
    const NNSG3dResName *names = (const void *)((const u8 *)entries + entries->ofsName);
    return i < d->numEntry ? &names[i] : NULL;
}
static inline G3dResMat *NNS_G3dGetMat(const NNSG3dResMdl *m) {
    return m && m->ofsMat ? (G3dResMat *)((u8 *)m + m->ofsMat) : NULL;
}
static inline G3dResMatData *NNS_G3dGetMatDataByIdx(G3dResMat *m, unsigned index) {
    const u32 *offset = NNS_G3dGetResDataByIdx(&m->dict, index);
    return offset ? (G3dResMatData *)((u8 *)m + *offset) : NULL;
}
#define NNS_G3dGetTexDataByIdx(t, i) NNS_G3dGetResDataByIdx(&(t)->dict, i)
#define NNS_G3dGetTexDataByName(t, n) NNS_G3dGetResDataByName(&(t)->dict, n)
static inline const G3dResPlttData *NNS_G3dGetPlttDataByIdx(const NNSG3dResTex *t, unsigned index) {
    const NNSG3dResDict *dict = (const void *)((const u8 *)t + t->plttInfo.ofsDict);
    return NNS_G3dGetResDataByIdx(dict, index);
}
int NNS_G3dWorldPosToScrPos(const VecFx32 *, int *, int *);

/* Flush buffered commands before issuing a direct geometry operation. */
#define PLATINUM_GE(call) (NNS_G3dGeFlushBuffer(), (call))
#define NNS_G3dGeTranslateVec(v) NNS_G3dGeTranslate((v)->x, (v)->y, (v)->z)
#define NNS_G3dGeTranslate(...) PLATINUM_GE(G3_Translate(__VA_ARGS__))
#define NNS_G3dGeScale(...) PLATINUM_GE(G3_Scale(__VA_ARGS__))
#define NNS_G3dGePolygonAttr(...) PLATINUM_GE(G3_PolygonAttr(__VA_ARGS__))
#define NNS_G3dGeBegin(...) PLATINUM_GE(G3_Begin(__VA_ARGS__))
#define NNS_G3dGeEnd(...) PLATINUM_GE(G3_End(__VA_ARGS__))
#define NNS_G3dGeBoxTest(...) PLATINUM_GE(G3_BoxTest(__VA_ARGS__))
#define NNS_G3dGeNormal(...) PLATINUM_GE(G3_Normal(__VA_ARGS__))
#define NNS_G3dGeLightVector(...) PLATINUM_GE(G3_LightVector(__VA_ARGS__))
#define NNS_G3dGeLightColor(...) PLATINUM_GE(G3_LightColor(__VA_ARGS__))
#define NNS_G3dGeIdentity(...) PLATINUM_GE(G3_Identity(__VA_ARGS__))
#define NNS_G3dGeTexImageParam(...) PLATINUM_GE(G3_TexImageParam(__VA_ARGS__))
#define NNS_G3dGeTexPlttBase(...) PLATINUM_GE(G3_TexPlttBase(__VA_ARGS__))
#define NNS_G3dGeMaterialColorDiffAmb(...) PLATINUM_GE(G3_MaterialColorDiffAmb(__VA_ARGS__))
#define NNS_G3dGeMaterialColorSpecEmi(...) PLATINUM_GE(G3_MaterialColorSpecEmi(__VA_ARGS__))
#define NNS_G3dGeShininess(...) PLATINUM_GE(G3_Shininess(__VA_ARGS__))
#define NNS_G3dGeTexCoord(...) PLATINUM_GE(G3_TexCoord(__VA_ARGS__))
#define NNS_G3dGeVtx(...) PLATINUM_GE(G3_Vtx(__VA_ARGS__))

#define NNS_SndArcPlayerStartSeq(handle, seq) NNS_SndArcPlayerStartSeqEx(handle, -1, -1, -1, seq)
u32 NNS_SndPlayerGetTick(NNSSndHandle *);
BOOL NNS_SndCaptureStartReverb(void *, u32, int, int, int);
void NNS_SndCaptureSetReverbVolume(int, int);
typedef void (*PlatinumFilter)(void *, void *, u32, int, void *);
BOOL NNS_SndCaptureStartEffect(void *, u32, int, int, int, PlatinumFilter, void *);
void NNS_SndCaptureStopEffect(void);
