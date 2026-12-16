#include <nnsys.h>

u16 NNS_G2dGetOamManagerOamCapacity(const OamManagerInstance *manager)
{
    const OamManagerRange *r = &manager->oam;
    return r->first <= r->next && r->next <= r->last && r->last < 128
        ? r->last + 1 - r->next : 0;
}

BOOL NNS_G2dEntryOamManagerOam(OamManagerInstance *manager, const GXOamAttr *sprites, u16 count)
{
    if (count > NNS_G2dGetOamManagerOamCapacity(manager)) return FALSE;
    for (unsigned i = 0; i < count; ++i) {
        if (!NNS_G2dEntryOamManagerOamWithAffineIdx(manager, &sprites[i], NNS_G2D_OAM_AFFINE_IDX_NONE))
            return FALSE;
    }
    return TRUE;
}

/* The Poketch builds OAM outside the renderer. Rotate each object's centre
 * about the cell origin, then position the hardware bounding box. */
u16 NNS_G2dMakeCellToOams(GXOamAttr *out, u16 capacity, const NNSG2dCellData *cell,
                          const MtxFx22 *rotation, const NNSG2dFVec2 *position,
                          u16 affine, BOOL doubleSize)
{
    unsigned count = capacity < cell->numOAMAttrs ? capacity : cell->numOAMAttrs;
    for (unsigned i = 0; i < count; ++i) {
        const NNSG2dCellOAMAttrData *src = &cell->pOamAttrArray[i];
        GXOamAttr *sprite = out + i;
        sprite->attr0 = src->attr0;
        sprite->attr1 = src->attr1;
        sprite->attr2 = src->attr2;
        int x = (int)(sprite->x ^ 256) - 256;
        int y = (s8)sprite->y;
        fx32 tx = position ? position->x : 0;
        fx32 ty = position ? position->y : 0;
        if (rotation) {
            unsigned shape = src->attr0 >> 14, size = src->attr1 >> 14;
            if (shape >= 3) return i;
            int halfWidth = gObjWidths[shape][size] / 2, halfHeight = gObjHeights[shape][size] / 2;
            int from = sprite->rsMode == 3 ? 2 : 1;
            int to = doubleSize ? 2 : 1;
            x += from * halfWidth;
            y += from * halfHeight;
            tx += x * rotation->_00 + y * rotation->_10 - to * halfWidth * FX32_ONE;
            ty += x * rotation->_01 + y * rotation->_11 - to * halfHeight * FX32_ONE;
            sprite->rsMode = doubleSize ? 3 : 1;
            sprite->rsParam = affine;
        } else {
            tx += x * FX32_ONE;
            ty += y * FX32_ONE;
        }
        sprite->x = (tx >> FX32_SHIFT) & 511;
        sprite->y = (ty >> FX32_SHIFT) & 255;
    }
    return count;
}

int NNS_G3dWorldPosToScrPos(const VecFx32 *world, int *x, int *y)
{
    VecFx32 eye;
    MTX_MultVec43(world, NNS_G3dGlbGetCameraMtx(), &eye);
    const MtxFx44 *p = NNS_G3dGlbGetProjectionMtx();
    fx64 clip[4];
    for (int i = 0; i < 4; ++i) {
        clip[i] = (fx64)eye.x * p->m[0][i] + (fx64)eye.y * p->m[1][i] +
                  (fx64)eye.z * p->m[2][i] + (fx64)FX32_ONE * p->m[3][i];
    }
    if (!clip[3]) {
        *x = *y = -1;
        return -1;
    }
    u32 left, bottom, right, top;
    NNS_G3dGlbGetViewPort(&left, &bottom, &right, &top);
    double u = 0.5 + 0.5 * (double)clip[0] / clip[3];
    double v = 0.5 + 0.5 * (double)clip[1] / clip[3];
    *x = (int)left + (int)(u * (right - left) + 0.5);
    *y = 191 - (int)bottom - (int)(v * (top - bottom) + 0.5);
    return u < 0 || u > 1 || v < 0 || v > 1 ? -1 : 0;
}
