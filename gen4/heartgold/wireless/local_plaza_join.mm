#import <Foundation/Foundation.h>
#include <mutex>
#include <dispatch/dispatch.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include "local_plaza_join.h"
#include "native_http.h"
#include "native_network.h"

static std::mutex joinLock;
static int state=0; // idle 0, pending 1, authorized 2, denied -1
static unsigned generation=0;
static long long expires=0;

static bool localURL(NSString *text) {
    NSURL *url=[NSURL URLWithString:text];
    return url && !url.user && !url.password &&
        ([@[@"localhost",@"127.0.0.1"] containsObject:url.host.lowercaseString]) &&
        ([@[@"http",@"https"] containsObject:url.scheme.lowercaseString]);
}
static NSDictionary *post(NSString *url, NSString *contentType, NSString *body, NSString *bearer, int *status) {
    if (!localURL(url)) return nil;
    NSString *headers=bearer ? [NSString stringWithFormat:@"Authorization: Bearer %@\r\n",bearer] : @"";
    NSString *request=[NSString stringWithFormat:@"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Type: %@\r\n%@\r\n%@",contentType,headers,body];
    HG_HttpResponse response={0};
    int result=HG_HttpFetch(url.UTF8String,request.UTF8String,10000,NULL,NULL,&response);
    *status=result ? 0 : response.status;
    NSDictionary *json=nil;
    if (!result && response.status==200) {
        const char *payload=strstr((const char*)response.bytes,"\r\n\r\n");
        if (payload) {
            payload+=4;
            size_t length=response.size-(size_t)(payload-(const char*)response.bytes);
            id parsed=[NSJSONSerialization JSONObjectWithData:[NSData dataWithBytes:payload length:length] options:0 error:NULL];
            if ([parsed isKindOfClass:NSDictionary.class]) json=parsed;
        }
    }
    HG_HttpResponseFree(&response); return json;
}
static bool currentRequest(unsigned request) {
    std::lock_guard<std::mutex> lock(joinLock); return generation==request;
}
static bool authorize(long long *deadline, unsigned request) {
    const char *path=getenv("HEARTGOLD_LOCAL_AUTH_CONFIG");
    if (!path) { fputs("Native Plaza auth: local auth configuration is required\n",stderr); return false; }
    NSData *data=[NSData dataWithContentsOfFile:[NSString stringWithUTF8String:path]];
    id parsed=data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL] : nil;
    if (![parsed isKindOfClass:NSDictionary.class]) return false;
    NSDictionary *config=parsed;
    for (NSString *key in @[@"beginUrl",@"statusBaseUrl"])
        if (![config[key] isKindOfClass:NSString.class] || !localURL(config[key])) return false;
    NSString *attempt=NSUUID.UUID.UUIDString;
    NSData *body=[NSJSONSerialization dataWithJSONObject:@{@"attemptId":attempt} options:0 error:NULL];
    int status=0;
    NSDictionary *begin=post(config[@"beginUrl"],@"application/json",[[NSString alloc] initWithData:body encoding:NSUTF8StringEncoding],nil,&status);
    NSString *login=begin[@"loginUrl"], *pollToken=begin[@"pollToken"];
    NSNumber *timeout=begin[@"expiresAtUnixSeconds"];
    if (![login isKindOfClass:NSString.class] || !localURL(login) ||
        ![pollToken isKindOfClass:NSString.class] || !pollToken.length ||
        ![timeout isKindOfClass:NSNumber.class] || !currentRequest(request)) return false;
    fprintf(stderr,"Native Plaza auth: employee browser sign-in required: %s\n",login.UTF8String);
    if (!getenv("HEARTGOLD_NO_BROWSER")) {
        NSTask *browser=[NSTask new]; browser.executableURL=[NSURL fileURLWithPath:@"/usr/bin/open"];
        browser.arguments=@[login];
        if (![browser launchAndReturnError:NULL]) return false;
    }
    NSString *pollURL=[config[@"statusBaseUrl"] stringByAppendingFormat:@"%@/status",attempt];
    if (!localURL(pollURL)) return false;
    NSData *pollBody=[NSJSONSerialization dataWithJSONObject:@{@"pollToken":pollToken} options:0 error:NULL];
    NSString *pollText=[[NSString alloc] initWithData:pollBody encoding:NSUTF8StringEncoding];
    double until=MIN(timeout.doubleValue,NSDate.date.timeIntervalSince1970+180);
    while (NSDate.date.timeIntervalSince1970<until && currentRequest(request)) {
        NSDictionary *grant=post(pollURL,@"application/json",pollText,nil,&status);
        if (!grant) { fprintf(stderr,"Native Plaza auth: employee sign-in poll failed, HTTP %d\n",status); return false; }
        if ([grant[@"status"] isEqual:@"authorized"]) {
            NSNumber *expiry=grant[@"expiresAtUnixSeconds"];
            if (![grant[@"attemptId"] isKindOfClass:NSString.class] ||
                [grant[@"attemptId"] caseInsensitiveCompare:attempt]!=NSOrderedSame ||
                ![expiry isKindOfClass:NSNumber.class] || expiry.longLongValue<=NSDate.date.timeIntervalSince1970) return false;
            *deadline=expiry.longLongValue;
            fputs("Native Plaza auth: signed-in HR employee authorized plaza.join; original lobby login still required\n",stderr);
            return true;
        }
        if (![grant[@"status"] isEqual:@"pending"]) {
            fputs("Native Plaza auth: employee does not have Plaza access\n",stderr); return false;
        }
        [NSThread sleepForTimeInterval:1];
    }
    return false;
}

int HG_LocalPlazaJoinPoll(void) {
    if (!HG_NetUseLocal()) return 1;
    std::lock_guard<std::mutex> lock(joinLock);
    if (state==2 && NSDate.date.timeIntervalSince1970>=expires) state=0;
    if (state==0) {
            state=1;
            unsigned request=generation;
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
                @autoreleasepool {
                    long long deadline=0; bool allowed=authorize(&deadline,request);
                    std::lock_guard<std::mutex> complete(joinLock);
                    if (generation==request) { expires=deadline; state=allowed ? 2 : -1; }
                }
            });
        return 0;
    }
    return state==2 ? 1 : state<0 ? -1 : 0;
}
void HG_LocalPlazaJoinReset(void) { std::lock_guard<std::mutex> lock(joinLock); generation++; expires=0; state=0; }

int HG_LocalPlazaJoinIsPending(void) { std::lock_guard<std::mutex> lock(joinLock); return HG_NetUseLocal() && state==1; }

const char *HG_LocalPlazaCaseSignalMessage(int bank, int message) {
    const char *enabled=getenv("HEARTGOLD_CASESIGNAL");
    if (!HG_NetUseLocal() || !enabled || strcmp(enabled,"1") || bank!=1) return NULL;
    // Bank 777: general-inquiries menu label, then its selected News response.
    if (message==34) return "CaseSignal";
    if (message!=19) return NULL;
    if (!getenv("HEARTGOLD_NO_BROWSER")) {
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
            @autoreleasepool {
                NSTask *browser=[NSTask new];
                browser.executableURL=[NSURL fileURLWithPath:@"/usr/bin/open"];
                browser.arguments=@[@"http://127.0.0.1:5081/?interaction=plaza.info.news"];
                if (![browser launchAndReturnError:NULL])
                    fputs("CaseSignal: could not open the local answer browser\n",stderr);
            }
        });
    }
    return "Checking September tickets.\nSee the answer in your browser.";
}
