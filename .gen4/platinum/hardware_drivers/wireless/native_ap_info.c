#include <ac/dwc_ac.h>

/* HeartGold's host transport has no Nintendo DS firmware AP slot or hotspot record. */
u8 DWC_AC_GetApType(void)
{
    return DWC_AC_AP_TYPE_FALSE;
}

BOOL DWC_AC_GetApSpotInfo(u8 *apSpotInfo)
{
    (void)apSpotInfo;
    return FALSE;
}
