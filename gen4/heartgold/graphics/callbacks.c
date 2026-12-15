/* Native function pointers for the original nnsys_data.s and spl_data.s tables. */
#include "library/spl_internal.h"
#include <nnsys/g3d_anm_mat_internal.h>
#include <field/map_prop_render.h>

_Static_assert(sizeof(G3dFuncAnmMat) == 8, "ARM64 callback storage");
_Static_assert(__builtin_types_compatible_p(NNSG3dFuncAnmMat, G3dFuncAnmMat),
               "public and calculator callback ABI");
NNSG3dFuncAnmMat gAnmCalcFuncNsBta = NNSi_G3dAnmCalcNsBta;

void (*const gSplDrawPlaneFuncs[2])(fx32, fx32, fx32, fx32) = {
    drawXYPlane,
    drawXZPlane
};

void (*const gSplRotateFuncs[2])(fx32, fx32, MtxFx43 *) = {
    rotTypeY,
    rotTypeXYZ
};

const VecFx16 gSplAxisY __attribute__((aligned(4))) = {
    0, 0x1000, 0
};

u32 spl_rndm_seed;
