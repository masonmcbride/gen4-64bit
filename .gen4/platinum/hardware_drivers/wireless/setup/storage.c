#include "wifi_setup/wifi_setup.h"
#include "wifi_setup/wifi_setup_access_points.h"
#include "wifi_setup/wifi_setup_address_entry.h"
#include "wifi_setup/wifi_setup_app.h"
#include "wifi_setup/wifi_setup_connection_screens.h"
#include "wifi_setup/wifi_setup_internal.h"
#include "wifi_setup/wifi_setup_local_wireless.h"
#include "wifi_setup/wifi_setup_screens.h"
#include "wifi_setup/wifi_setup_settings.h"
#include "wifi_setup/wifi_setup_share.h"
#include "wifi_setup/wifi_setup_ui.h"
#include "wifi_setup/wifi_setup_ui_parts.h"
#include "wifi_setup/wifi_setup_wcm.h"

_Static_assert(offsetof(WifiSetupTextEntryParams, storeFuncs) == 16 && sizeof(WifiSetupTextEntryParams) == 32,
    "Native text-entry callback table layout");
_Static_assert(sizeof(WifiSetupAddressFuncs) == 40, "Native address-entry callback table layout");
_Static_assert(offsetof(WifiSetupConnectionTestParams, dmaNo) == 16 && sizeof(WifiSetupConnectionTestParams) == 24,
    "Native connection-test callback table layout");
_Static_assert(offsetof(WifiSetupConfig, debug) == 8 && sizeof(WifiSetupConfig) == 24,
    "Native settings client configuration layout");
_Static_assert(offsetof(WifiSetupSocketState, config.alloc) == 16, "Native SOC allocator layout");
_Static_assert(offsetof(WifiSetupSessionParams, ggid) == 40 && sizeof(WifiSetupSessionParams) == 48,
    "Native transfer settings layout");

// Allocate the settings overlay's zero-initialized objects with the host C layouts.
WifiSetupAddressEntry *gWifiSetupAddressEntry;
WifiSetupWaitScreen gWifiSetupAoss;
u8 gWifiSetupAossDoneTimer;
u8 gWifiSetupApBssid[6];
WifiSetupApScanScreen gWifiSetupApScanScreen;
char gWifiSetupApSsid[36];
WifiSetupApp gWifiSetupApp;
WifiSetupArchiveState *gWifiSetupArchive;
u8 gWifiSetupAutoConnectDone;
u8 gWifiSetupAutoDoneTimer;
u8 gWifiSetupAutoReceiveDone;
u8 gWifiSetupAutoSearchDone;
void *gWifiSetupBackgroundScreen;
WifiSetupBannerState gWifiSetupBanner;
WifiSetupButtonBar *gWifiSetupButtonBar;
WifiSetupCharVramManager *gWifiSetupCharVram;
u8 gWifiSetupCipherKey[126];
u8 gWifiSetupCipherSeed[2];
WifiSetupClient gWifiSetupClient;
WifiSetupClientStatus *gWifiSetupClientStatus;
WifiSetupConnectionList gWifiSetupConnectionList;
u8 gWifiSetupConnectionOkTimer;
u8 gWifiSetupConnectionTestPassed;
WifiSetupConnections *gWifiSetupConnections;
u32 gWifiSetupCrc32Table[256];
WifiSetupOamBlock **gWifiSetupCursorBlocks;
WifiSetupDialog *gWifiSetupDialog;
u8 gWifiSetupEraseConfirmed;
int gWifiSetupErrorCode;
int gWifiSetupExtendedRequest[12];
WifiSetupFade *gWifiSetupFades;
NNSFndHeapHandle gWifiSetupHeap;
WifiSetupInput gWifiSetupInput;
u8 gWifiSetupInputHoldFrames[16];
WifiSetupIrqSave gWifiSetupIrqSave;
u8 gWifiSetupJoinReply[640];
void (*gWifiSetupLinkEventCallback)(u32 event, int arg);
u32 gWifiSetupLinkEventQueue[4];
OSMutex gWifiSetupLinkMutex;
u8 gWifiSetupLinkSearchBssid[6];
u8 gWifiSetupLinkSearchSsid[32];
WifiSetupListScreen gWifiSetupListScreen;
char gWifiSetupLocalizedPath[64];
WifiSetupMbParent *gWifiSetupMbParent;
OSMessageQueue gWifiSetupMessageQueue;
u8 gWifiSetupMessageShown;
OSMessage gWifiSetupMessages[4];
WifiSetupMethodMenu gWifiSetupMethodMenu;
WifiSetupOamBlockManager *gWifiSetupOamBlockManager;
WifiSetupOamBuffer *gWifiSetupOamBuffer;
WifiSetupOamTemplateHeader *gWifiSetupOamTemplateFiles[2];
WifiSetupMenu3 gWifiSetupOptions;
u8 gWifiSetupOwnMacAddress[6];
u8 gWifiSetupPacketBuffer[2048];
u8 gWifiSetupPeerAddress[8];
u8 gWifiSetupRecordBuffer[2048];
WifiSetupRuntime gWifiSetupRuntime;
WifiSetupVramBanks gWifiSetupSavedVramBanks;
WifiSetupAossKeyRecords gWifiSetupSecurityRecords[2];
u8 gWifiSetupSessionKey[16];
WifiSetupSettings gWifiSetupSettings;
u8 gWifiSetupSettingsKey[8];
WifiSetupShare *gWifiSetupShare;
WifiSetupState gWifiSetupState;
WifiSetupTaskQueue *gWifiSetupTaskQueues;
WifiSetupTextState *gWifiSetupText;
WifiSetupTextBank *gWifiSetupTextBank;
WifiSetupTextBanks *gWifiSetupTextBanks;
WifiSetupTextEntry *gWifiSetupTextEntry;
OSThread gWifiSetupThread;
u8 gWifiSetupTimestampDigest[24];
WifiSetupTopMenu gWifiSetupTopMenu;
u8 gWifiSetupTransferCancelledTimer;
u8 gWifiSetupTransferConfirm[4];
u8 gWifiSetupTransferFailed[4];
u8 gWifiSetupTransferIntroProceed;
u8 gWifiSetupTransferResult;
u8 gWifiSetupTransferWaitResult;
u8 gWifiSetupUsbConnectorDoneTimer;
u8 gWifiSetupUsbConnectorExit;
u8 gWifiSetupUsbConnectorIntroNext;
WifiSetupUsbScan *gWifiSetupUsbScan;
WifiSetupWcm gWifiSetupWcm;
u8 gWifiSetupWcmSearchBssid[6];
u8 gWifiSetupWcmSearchSsid[32];
WifiSetupWh gWifiSetupWh;
WifiSetupWork gWifiSetupWork;
