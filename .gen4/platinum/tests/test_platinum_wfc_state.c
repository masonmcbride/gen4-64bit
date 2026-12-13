#include <nitro.h>
#include <nitroWiFi/cps.h>
#include <ac/dwc_ac.h>

#include <assert.h>
#include <stdint.h>

extern BOOL DWC_Auth_SetNasTimeDiff(const char *serverDate);
extern BOOL DWCnastimediffvalid;
extern s64 DWCnastimediffbase;
extern s64 DWCnastimediff;

RTCResult RTC_GetDateTime(RTCDate *date, RTCTime *time)
{
    *date = (RTCDate) {.year = 6, .month = 3, .day = 4};
    *time = (RTCTime) {.hour = 1, .minute = 28, .second = 13};
    return RTC_RESULT_SUCCESS;
}

int main(void)
{
    u8 spotInfo[10] = {0xa5};
    assert(DWC_AC_GetApType() == DWC_AC_AP_TYPE_FALSE);
    assert(!DWC_AC_GetApSpotInfo(spotInfo) && spotInfo[0] == 0xa5);

    assert(CPS_GetSslHandshakePriority() == UINT32_MAX);
    CPS_SetSslHandshakePriority(20);
    assert(CPS_GetSslHandshakePriority() == 20);

    assert(!DWCnastimediffvalid);
    assert(!DWC_Auth_SetNasTimeDiff("Fri, 03 Unk 2006 01:28:13 GMT"));
    assert(!DWCnastimediffvalid);
    assert(DWC_Auth_SetNasTimeDiff("Fri, 03 Mar 2006 01:28:13 GMT"));
    assert(DWCnastimediffvalid && DWCnastimediff == 86400);

    RTCDate date;
    RTCTime time;
    assert(RTC_GetDateTime(&date, &time) == RTC_RESULT_SUCCESS);
    assert(DWCnastimediffbase == RTC_ConvertDateTimeToSecond(&date, &time));
    assert(!DWC_Auth_SetNasTimeDiff("Fri, 03 Mar 2006 01-28-13 GMT"));
    assert(DWCnastimediffvalid && DWCnastimediff == 86400);
}
