#include <nitro.h>
#include <nnsys/g2d_canvas_internal.h>
#include <nnsys/g3d_anm_mat_internal.h>
#include <nitrowifi/socl_internal.h>
#include <dwc/chat_internal.h>
#include <stdlib.h>
#include <string.h>

G3dFuncAnmMat gAnmCalcFuncNsBta = NNSi_G3dAnmCalcNsBta;
const G2dCharCanvasVTable gCharCanvasVTableBG = {DrawGlyphLine, ClearContinuous, ClearAreaLine};
const G2dCharCanvasVTable gCharCanvasVTableObj1D = {DrawGlyph1D, ClearContinuous, ClearArea1D};

double atod(const char *text)
{
    return strtod(text, NULL);
}

u32 HG_NativeSocHostAddress(const void *entry)
{
    const SocHostEnt *host = entry;
    u32 address;
    memcpy(&address, host->addrList[0], sizeof(address));
    return address;
}

char ciCookieBuffer[4], ciSendfBuffer[4096];
int ciCookieCounter;

void ciCallbacksArrayElementFreeFn(void *element)
{
    ChatCallback *cb = element;
    if (cb) DWCi_GsFree(cb->channel);
}
