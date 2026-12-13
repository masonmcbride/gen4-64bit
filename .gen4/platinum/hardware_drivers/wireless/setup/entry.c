#include "wifi_setup/wifi_setup_app.h"

int DWC_StartUtility(void *work, int language, int flags)
{
    return WifiSetupApp_Run(work, language, flags);
}
