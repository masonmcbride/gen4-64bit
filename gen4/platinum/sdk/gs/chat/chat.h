#pragma once
#include <nitro.h>
typedef void *CHAT;
typedef int CHATBool, CHATEnterResult;
enum { CHATFalse, CHATTrue, CHAT_NORMAL = 0, CHAT_VOICE, CHAT_OP, CHAT_UTM,
       CHAT_IN_USE = 1, CHAT_INVALID, CHAT_UNIQUENICK_EXPIRED, CHAT_NO_UNIQUENICK,
       CHAT_INVALID_UNIQUENICK, CHAT_NICK_TOO_LONG, CHATChannelIsFull = 2, CHATEnterTimedOut = 6 };
typedef struct { int inviteOnly, priv, secret, moderated, noExternalMessages, onlyOpsChangeTopic,
                     opsObeyChannelLimit, limit; } CHATChannelMode;
/* GameSpy stores callbacks as untyped slots. Keep the original pointer order. */
struct ChatSlot {
    void *address;
    template<typename F> ChatSlot &operator=(F fn) { address = (void *)fn; return *this; }
};
struct chatGlobalCallbacks { ChatSlot raw, disconnected, privateMessage, invited; void *param; };
struct chatChannelCallbacks {
    ChatSlot channelMessage, kicked, userJoined, userParted, userChangedNick, topicChanged,
             channelModeChanged, userModeChanged, userListUpdated, newUserList, broadcastKeyChanged;
    void *param;
};
extern "C" {
CHAT chatConnectSpecialA(const char *, int, const char *, const char *, const char *, const char *,
                         chatGlobalCallbacks *, void *, void *, void *, void *, int);
void chatDisconnect(CHAT);
void chatThink(CHAT);
void chatRegisterUniqueNickA(CHAT, int, const char *, const char *);
void chatRetryWithNickA(CHAT, const char *);
int chatGetChannelNumUsersA(CHAT, const char *);
int chatInChannelA(CHAT, const char *);
void chatSetChannelLimitA(CHAT, const char *, int);
void chatSetChannelModeA(CHAT, const char *, const CHATChannelMode *);
void chatGetChannelModeA(CHAT, const char *, void *, void *, int);
void chatSendChannelMessageA(CHAT, const char *, const char *, int);
void chatSendUserMessageA(CHAT, const char *, const char *, int);
void chatLeaveChannelA(CHAT, const char *, const char *);
void chatEnterChannelA(CHAT, const char *, const char *, chatChannelCallbacks *, void *, void *, int);
void chatEnumUsersA(CHAT, const char *, void *, void *, int);
void chatEnumChannelsA(CHAT, const char *, void *, void *, void *, int);
void chatGetChannelKeysA(CHAT, const char *, const char *, int, const char **, void *, void *, int);
void chatSetChannelKeysA(CHAT, const char *, const char *, int, const char **, const char **);
}
#define _T(str) str
#define chatConnectSecure(a,b,c,d,e,f,g,h,i,j,k,l) chatConnectSpecialA(a,b,c,d,e,f,g,(void *)h,(void *)i,(void *)j,k,l)
#define chatGetChannelMode(a,b,c,d,e) chatGetChannelModeA(a,b,(void *)c,d,e)
#define chatEnterChannel(a,b,c,d,e,f,g) chatEnterChannelA(a,b,c,d,(void *)e,f,g)
#define chatEnumUsers(a,b,c,d,e) chatEnumUsersA(a,b,(void *)c,d,e)
#define chatEnumChannels(a,b,c,d,e,f) chatEnumChannelsA(a,b,(void *)c,(void *)d,e,f)
#define chatGetChannelKeys(a,b,c,d,e,f,g,h) chatGetChannelKeysA(a,b,c,d,e,(void *)f,g,h)
#define chatRegisterUniqueNick chatRegisterUniqueNickA
#define chatRetryWithNick chatRetryWithNickA
#define chatGetChannelNumUsers chatGetChannelNumUsersA
#define chatInChannel chatInChannelA
#define chatSetChannelLimit chatSetChannelLimitA
#define chatSetChannelMode chatSetChannelModeA
#define chatSendChannelMessage chatSendChannelMessageA
#define chatSendUserMessage chatSendUserMessageA
#define chatLeaveChannel chatLeaveChannelA
#define chatSetChannelKeys chatSetChannelKeysA
