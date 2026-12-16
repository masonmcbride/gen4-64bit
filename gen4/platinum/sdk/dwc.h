#pragma once
#include <nitro.h>
#ifdef __cplusplus
extern "C" {
#endif
#include <dwc/dwc_account_internal.h>
#include <dwc/dwc_main_internal.h>
#include <dwc/match_internal.h>
#include <dwc/transport_internal.h>
#include <dwc/friend_internal.h>
typedef DwcAccData DWCAccFriendData;
typedef DwcAccData DWCFriendData;
typedef DwcUserData DWCUserData;
#include <dwc/net_common_internal.h>
typedef DwcControl DWCFriendsMatchControl;
typedef NetConnection DWCInetControl;
typedef NetApInfo DWCApInfo;
typedef SvcLocResult DWCSvlResult;
typedef int DWCError, DWCErrorType, DWCGHTTPState, DWCGHTTPResult, DWCSvlState, DWCNasLoginState;
#include <base/dwc_error.h>
#include <base/dwc_memfunc.h>
#include <nd/DWCi_Nd.h>
enum { DWC_CONNECTINET_STATE_NOT_INITIALIZED, DWC_CONNECTINET_STATE_IDLE,
       DWC_CONNECTINET_STATE_OPERATING, DWC_CONNECTINET_STATE_OPERATED,
       DWC_CONNECTINET_STATE_CONNECTED, DWC_CONNECTINET_STATE_DISCONNECTING,
       DWC_CONNECTINET_STATE_DISCONNECTED, DWC_CONNECTINET_STATE_ERROR, DWC_CONNECTINET_STATE_FATAL_ERROR };
enum { DWC_NASLOGIN_STATE_DIRTY, DWC_NASLOGIN_STATE_SUCCESS = 3, DWC_NASLOGIN_STATE_ERROR,
       DWC_NASLOGIN_STATE_CANCELED, DWC_APINFO_TYPE_SHOP = 4, DWC_CONNECTINET_AUTH_RELEASE = 2,
       DWC_INIT_WORK_SIZE = 0x700, DWC_UTILITY_WORK_SIZE = 0x40000, DWC_SVL_TOKEN_LENGTH = 300,
       DWC_MATCH_OPTION_MIN_COMPLETE = 0, DWC_SET_MATCH_OPT_RESULT_SUCCESS = 0 };
typedef DwcMatchOptMinComplete DWCMatchOptMinComplete;
#define DWC_LoginAsync(name, reserved, callback, data) DWC_LoginAsync(name, 0, callback, data)
#define DWC_UpdateServersAsync(reserved, ...) DWC_UpdateServersAsync(0, __VA_ARGS__)
#define DWC_Base64Encode(src, len, dest, size) DWC_Base64Encode((const u8 *)(src), len, (char *)(dest), size)
#define DWC_Base64Decode(src, len, dest, size) DWC_Base64Decode((char *)(src), len, (char *)(dest), size)
void B64Encode(const char *, char *, int, int);
u32 DWC_SendReliableBitmap(u32, const void *, int);
int DWC_SetUserSendCallback(void (*)(int, int));
int DWC_SetUserRecvCallback(void (*)(int, const void *, int));
int DWC_SetUserRecvTimeoutCallback(void (*)(int));
int DWC_SetRecvTimeoutTime(int, u32);
int DWC_IsSendableReliable(int);
int DWC_SetRecvBuffer(int, u8 *, int);
u32 current_time(void);
enum { DWC_GHTTP_IN_ERROR = -8, DWC_GHTTP_INVALID_POST = -6, DWC_GHTTP_INSUFFICIENT_MEMORY,
       DWC_GHTTP_INVALID_FILE_NAME, DWC_GHTTP_INVALID_BUFFER_SIZE, DWC_GHTTP_INVALID_URL,
       DWC_GHTTP_UNSPECIFIED_ERROR, DWC_GHTTP_SUCCESS, DWC_GHTTP_OUT_OF_MEMORY,
       DWC_GHTTP_BUFFER_OVERFLOW, DWC_GHTTP_PARSE_URL_FAILED, DWC_GHTTP_HOST_LOOKUP_FAILED,
       DWC_GHTTP_SOCKET_FAILED, DWC_GHTTP_CONNECT_FAILED, DWC_GHTTP_BAD_RESPONSE,
       DWC_GHTTP_REQUEST_REJECTED, DWC_GHTTP_UNAUTHORIZED, DWC_GHTTP_FORBIDDEN,
       DWC_GHTTP_FILE_NOT_FOUND, DWC_GHTTP_SERVER_ERROR, DWC_GHTTP_FILE_INCOMPLETE = 15,
       DWC_GHTTP_FILE_TOO_BIG, DWC_GHTTP_MEMORY_ERROR = 20 };
typedef void (*PlatinumHttpDone)(const char *, int, int, void *);
typedef void (*PlatinumHttpProgress)(int, const char *, int, int, int, void *);
int DWC_InitGHTTP(void);
#define DWC_InitGHTTP(unused) DWC_InitGHTTP()
int DWC_ShutdownGHTTP(void);
int DWC_ProcessGHTTP(void);
int DWC_GetGHTTPData(const char *, PlatinumHttpDone, void *);
int DWC_GetGHTTPDataEx(const char *, int, int, PlatinumHttpProgress, PlatinumHttpDone, void *);
int DWC_StartUtility(void *, int, int);
enum { DWC_LANGUAGE_ENGLISH = 1, DWC_UTILITY_TOP_MENU_COMMON = 0 };
int WCM_GetPhase(void);
#define WCM_PHASE_DCF 9
#ifdef __cplusplus
}
#endif
