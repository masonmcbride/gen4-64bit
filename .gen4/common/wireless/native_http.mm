/* macOS HTTP/TLS transport for Nintendo's original NAS parser. Foundation
 * owns DNS, sockets and certificate validation. Redirects are returned to the
 * original connection-test logic, never silently followed. */
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include "native_http.h"
#include "native_network.h"
#include <dispatch/dispatch.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <time.h>

@interface HGHttpRedirects : NSObject <NSURLSessionTaskDelegate>
@end
@implementation HGHttpRedirects
- (void)URLSession:(NSURLSession *)session didReceiveChallenge:(NSURLAuthenticationChallenge *)challenge
    completionHandler:(void (^)(NSURLSessionAuthChallengeDisposition, NSURLCredential *))handler {
    SecTrustRef trust=challenge.protectionSpace.serverTrust;
    if ([challenge.protectionSpace.authenticationMethod isEqualToString:NSURLAuthenticationMethodServerTrust] && trust) {
        SecCertificateRef certificate=SecTrustGetCertificateAtIndex(trust,0);
        NSData *der=certificate ? CFBridgingRelease(SecCertificateCopyData(certificate)) : nil;
        if (der && HG_HttpValidateNintendoCertificate(der.bytes,der.length,
                challenge.protectionSpace.host.UTF8String,NSDate.date.timeIntervalSince1970)) {
            fputs("Native HTTP: NAS certificate verified with original Nintendo CA key\n",stderr);
            handler(NSURLSessionAuthChallengeUseCredential,[NSURLCredential credentialForTrust:trust]);
            return;
        }
    }
    handler(NSURLSessionAuthChallengePerformDefaultHandling,nil);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
    willPerformHTTPRedirection:(NSHTTPURLResponse *)response newRequest:(NSURLRequest *)request
    completionHandler:(void (^)(NSURLRequest *))handler { handler(nil); }
@end
@interface HGHttpResult : NSObject
@property(strong) NSData *body;
@property(strong) NSHTTPURLResponse *response;
@property(strong) NSError *error;
@property(strong) dispatch_semaphore_t done;
@end
@implementation HGHttpResult
@end

static double monotonic(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
int HG_HttpFetch(const char *urlText, const char *wireRequest, uint32_t timeoutMs,
                 HG_HttpContinue shouldContinue, void *context, HG_HttpResponse *output) {
    if (!output) return 5;
    *output = (HG_HttpResponse){0};
    if (!urlText || !wireRequest) return 5;
    @autoreleasepool {
        NSURL *url = [NSURL URLWithString:[NSString stringWithUTF8String:urlText]];
        if (!url.host.length || !([url.scheme isEqualToString:@"http"] || [url.scheme isEqualToString:@"https"])) return 3;
        if (HG_NetUseLocal()) {
            char hostname[256];
            int mapped=HG_NetServiceHost(url.host.UTF8String,hostname,sizeof(hostname));
            if (mapped<0) return 3;
            if (mapped) {
                NSURLComponents *components=[NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
                components.scheme=@"http"; components.host=@"127.0.0.1"; components.port=@9000;
                if ([url.host isEqualToString:@"conntest.nintendowifi.net"]) components.path=@"/conntest";
                url=components.URL;
                if (!url) return 3;
            }
        }
        if (HG_NetUseWiimmfi() && ![url.host isEqualToString:@"conntest.nintendowifi.net"]) {
            char hostname[256];
            int mapped=HG_NetServiceHost(url.host.UTF8String,hostname,sizeof(hostname));
            if (mapped<0) return 2;
            if (mapped) {
                NSURLComponents *components=[NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
                components.host=[NSString stringWithUTF8String:hostname];
                /* Wiimmfi's documented NAS endpoint uses HTTP. This is an
                 * explicit backend choice, never a TLS failure fallback. */
                if ([url.host isEqualToString:@"nas.nintendowifi.net"]) {
                    components.scheme=@"http"; components.host=@"naswii.wiimmfi.de";
                }
                url=components.URL;
                if (!url) return 3;
                fprintf(stderr,"Native backend: wiimmfi endpoint=%s://%s\n",url.scheme.UTF8String,url.host.UTF8String);
            }
        }
        const char *separator = strstr(wireRequest, "\r\n\r\n");
        if (!separator) return 5;
        NSString *head = [[NSString alloc] initWithBytes:wireRequest length:(size_t)(separator-wireRequest) encoding:NSUTF8StringEncoding];
        NSArray<NSString *> *lines = [head componentsSeparatedByString:@"\r\n"];
        NSArray<NSString *> *first = [lines.firstObject componentsSeparatedByString:@" "];
        if (first.count < 3) return 5;
        NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:url];
        request.HTTPMethod = first.firstObject;
        request.timeoutInterval = (timeoutMs ? timeoutMs : 60000) / 1000.;
        request.cachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
        request.HTTPShouldHandleCookies = NO;
        for (NSUInteger i=1; i<lines.count; i++) {
            NSRange colon = [lines[i] rangeOfString:@":"];
            if (colon.location == NSNotFound) return 5;
            NSString *key = [lines[i] substringToIndex:colon.location];
            NSString *lower = key.lowercaseString;
            if ([@[@"host", @"content-length", @"connection", @"transfer-encoding", @"accept-encoding"] containsObject:lower]) continue;
            NSString *value = [[lines[i] substringFromIndex:colon.location+1] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
            [request setValue:value forHTTPHeaderField:key];
        }
        [request setValue:@"identity" forHTTPHeaderField:@"Accept-Encoding"];
        const char *body = separator + 4;
        if (*body) request.HTTPBody = [NSData dataWithBytes:body length:strlen(body)];
        NSURLSessionConfiguration *configuration = NSURLSessionConfiguration.ephemeralSessionConfiguration;
        if (HG_NetUseLocal()) configuration.connectionProxyDictionary=@{};
        configuration.HTTPCookieStorage = nil;
        configuration.URLCache = nil;
        configuration.requestCachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
        HGHttpRedirects *delegate = [HGHttpRedirects new];
        NSURLSession *session = [NSURLSession sessionWithConfiguration:configuration delegate:delegate delegateQueue:nil];
        HGHttpResult *result = [HGHttpResult new];
        result.done = dispatch_semaphore_create(0);
        NSURLSessionDataTask *task = [session dataTaskWithRequest:request completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
            result.body = data;
            if ([response isKindOfClass:NSHTTPURLResponse.class]) result.response = (NSHTTPURLResponse *)response;
            result.error = error;
            dispatch_semaphore_signal(result.done);
        }];
        [task resume];
        int failure = 0;
        double deadline = monotonic() + (timeoutMs ? timeoutMs : 60000) / 1000.;
        while (dispatch_semaphore_wait(result.done, dispatch_time(DISPATCH_TIME_NOW, 10*NSEC_PER_MSEC))) {
            if (shouldContinue && !shouldContinue(context)) { failure = 7; break; }
            if (monotonic() >= deadline) { failure = 6; break; }
        }
        if (failure) [task cancel];
        [session finishTasksAndInvalidate];
        if (failure) return failure;
        if (result.error || !result.response) {
            NSInteger code = result.error.code;
            fprintf(stderr, "Native HTTP: host=%s error=%ld\n", url.host.UTF8String, (long)code);
            if (code == NSURLErrorCannotFindHost || code == NSURLErrorDNSLookupFailed) return 2;
            if (code == NSURLErrorTimedOut) return 6;
            if (code == NSURLErrorCancelled) return 7;
            return 3;
        }
        /* Reframe the actual decoded HTTP entity for the existing HTTP/1 parser.
         * Status and payload come only from the server. Foundation may have
         * decoded chunking/HTTP2, so provide the actual received entity length. */
        NSMutableString *headers = [NSMutableString stringWithFormat:@"HTTP/1.1 %ld %@\r\n", (long)result.response.statusCode,
            [NSHTTPURLResponse localizedStringForStatusCode:result.response.statusCode]];
        for (NSString *key in result.response.allHeaderFields) {
            if ([@[@"content-length", @"transfer-encoding", @"content-encoding"] containsObject:key.lowercaseString]) continue;
            [headers appendFormat:@"%@: %@\r\n", key, result.response.allHeaderFields[key]];
        }
        [headers appendFormat:@"Content-Length: %lu\r\n\r\n", (unsigned long)result.body.length];
        NSData *header = [headers dataUsingEncoding:NSUTF8StringEncoding];
        if (!header || result.body.length > 16*1024*1024 || header.length > 65536) return 4;
        size_t size = header.length + result.body.length;
        unsigned char *bytes = (unsigned char *)malloc(size + 1);
        if (!bytes) return 4;
        memcpy(bytes, header.bytes, header.length);
        if (result.body.length) memcpy(bytes+header.length, result.body.bytes, result.body.length);
        bytes[size] = 0;
        *output = (HG_HttpResponse){bytes, size, (int)result.response.statusCode};
        fprintf(stderr, "Native HTTP: host=%s status=%d bytes=%zu\n", url.host.UTF8String, output->status, size);
        return 0;
    }
}
void HG_HttpResponseFree(HG_HttpResponse *response) {
    if (!response) return;
    free(response->bytes); *response = (HG_HttpResponse){0};
}
