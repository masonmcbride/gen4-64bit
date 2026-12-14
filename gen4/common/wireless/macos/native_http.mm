/* macOS HTTP/TLS transport for Nintendo's original NAS parser. Foundation
 * owns DNS, sockets and certificate validation. Redirects are returned to the
 * original connection-test logic, never silently followed. */
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include "native_http.h"
#include "native_network.h"
#include <math.h>
#include <atomic>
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

// Delegate callbacks run in order on Foundation's serial delegate queue.
// The worker observes counters and stays alive through didCompleteWithError.
@interface HGHttpStream : HGHttpRedirects {
@public
    std::atomic<size_t> received;
    std::atomic<int64_t> expected;
}
@property void *body;
@property size_t capacity;
@property BOOL overflow;
@property(strong) HGHttpResult *result;
@end

@implementation HGHttpStream
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task
    didReceiveResponse:(NSURLResponse *)response
    completionHandler:(void (^)(NSURLSessionResponseDisposition))handler {
    if ([response isKindOfClass:NSHTTPURLResponse.class]) {
        self.result.response = (NSHTTPURLResponse *)response;
    }
    expected.store(response.expectedContentLength);
    if (response.expectedContentLength > 0 && (uint64_t)response.expectedContentLength > self.capacity
        && ![task.originalRequest.HTTPMethod isEqualToString:@"HEAD"]) {
        self.overflow = YES;
        handler(NSURLSessionResponseCancel);
    } else {
        handler(NSURLSessionResponseAllow);
    }
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)bytes {
    size_t offset = received.load();
    if (bytes.length > self.capacity - offset) {
        self.overflow = YES;
        [task cancel];
        return;
    }
    memcpy((unsigned char *)self.body + offset, bytes.bytes, bytes.length);
    received.store(offset + bytes.length);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)error {
    if (!self.result.response && [task.response isKindOfClass:NSHTTPURLResponse.class]) {
        self.result.response = (NSHTTPURLResponse *)task.response;
    }
    self.result.error = error;
    dispatch_semaphore_signal(self.result.done);
}
@end

static double monotonic(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static int Fetch(const char *urlText, const char *wireRequest, size_t wireLength, uint32_t timeoutMs,
              HGHttpStream *stream, HG_HttpContinue shouldContinue, HG_HttpProgress progress,
              void *context, HG_HttpResponse *output) {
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
        const char *separator = nullptr;
        for (size_t i = 0; i + 4 <= wireLength; ++i) {
            if (!memcmp(wireRequest + i, "\r\n\r\n", 4)) {
                separator = wireRequest + i;
                break;
            }
        }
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
        size_t bodySize = wireLength - (size_t)(body - wireRequest);
        if (bodySize) request.HTTPBody = [NSData dataWithBytes:body length:bodySize];
        NSURLSessionConfiguration *configuration = NSURLSessionConfiguration.ephemeralSessionConfiguration;
        if (HG_NetUseLocal()) configuration.connectionProxyDictionary=@{};
        configuration.HTTPCookieStorage = nil;
        configuration.URLCache = nil;
        configuration.requestCachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
        HGHttpRedirects *delegate = stream ?: [HGHttpRedirects new];
        NSURLSession *session = [NSURLSession sessionWithConfiguration:configuration delegate:delegate delegateQueue:nil];
        HGHttpResult *result = [HGHttpResult new];
        result.done = dispatch_semaphore_create(0);
        if (stream) stream.result = result;
        NSURLSessionDataTask *task = stream ? [session dataTaskWithRequest:request] :
            [session dataTaskWithRequest:request completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
            result.body = data;
            if ([response isKindOfClass:NSHTTPURLResponse.class]) result.response = (NSHTTPURLResponse *)response;
            result.error = error;
            dispatch_semaphore_signal(result.done);
        }];
        [task resume];
        int failure = 0;
        double deadline = monotonic() + (timeoutMs ? timeoutMs : 60000) / 1000.;
        while (dispatch_semaphore_wait(result.done, dispatch_time(DISPATCH_TIME_NOW, 10*NSEC_PER_MSEC))) {
            if (progress) progress(context, stream->received.load(), stream->expected.load());
            if (shouldContinue && !shouldContinue(context)) { failure = 7; break; }
            if (monotonic() >= deadline) { failure = 6; break; }
        }
        if (failure) {
            [task cancel];
            if (stream) dispatch_semaphore_wait(result.done, DISPATCH_TIME_FOREVER);
        }
        [session finishTasksAndInvalidate];
        if (progress) progress(context, stream->received.load(), stream->expected.load());
        if (failure) return failure;
        if (stream.overflow) return 8;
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
        size_t entitySize = stream ? stream->received.load() : result.body.length;
        [headers appendFormat:@"Content-Length: %zu\r\n\r\n", entitySize];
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
int HG_HttpFetch(const char *url, const char *wireRequest, uint32_t timeoutMs,
                 HG_HttpContinue shouldContinue, void *context, HG_HttpResponse *output) {
    return Fetch(url, wireRequest, wireRequest ? strlen(wireRequest) : 0, timeoutMs, nil,
                 shouldContinue, nullptr, context, output);
}

int HG_HttpFetchStream(const char *url, const void *wireRequest, size_t wireLength, uint32_t timeoutMs,
                      void *body, size_t capacity, HG_HttpContinue shouldContinue, HG_HttpProgress progress,
                      void *context, HG_HttpResponse *output) {
    if (!body && capacity) return 5;
    @autoreleasepool {
        HGHttpStream *stream = [HGHttpStream new];
        stream->received.store(0);
        stream->expected.store(-1);
        stream.body = body;
        stream.capacity = capacity;
        return Fetch(url, (const char *)wireRequest, wireLength, timeoutMs, stream,
                     shouldContinue, progress, context, output);
    }
}

void HG_HttpResponseFree(HG_HttpResponse *response) {
    if (!response) return;
    free(response->bytes); *response = (HG_HttpResponse){0};
}

/* Original Nintendo NAS trust: its private CA is in the game, not macOS's
 * public root store. Authenticate the certificate with that exact key, then
 * check its name, dates and X.509 constraints. No arbitrary certificate or
 * replacement CA is accepted. This retains the DS's RSA/SHA1 trust semantics. */
#include "native_nintendo_ca.inc"

typedef struct DerPart { const uint8_t *start, *body; size_t size, length; uint8_t tag; } DerPart;
static bool take(const uint8_t **cursor, const uint8_t *end, DerPart *out) {
    const uint8_t *start=*cursor, *p=start;
    if (end-p<2) return false;
    uint8_t tag=*p++; size_t length=*p++;
    if (length&128) {
        size_t count=length&127; length=0;
        if (!count || count>sizeof(size_t) || (size_t)(end-p)<count || !*p) return false;
        for (size_t i=0;i<count;i++) {
            if (length>SIZE_MAX/256) return false;
            length=length*256+*p++;
        }
        if (length<128) return false;
    }
    if (length>(size_t)(end-p)) return false;
    *out=(DerPart){start,p,(size_t)(p-start)+length,length,tag};
    *cursor=p+length; return true;
}
int HG_HttpValidateNintendoCertificate(const void *bytes, size_t size, const char *hostname, double unixTime) {
    if (!bytes || size<4 || size>65536 || !hostname ||
        strcasecmp(hostname,"nas.nintendowifi.net") || !isfinite(unixTime)) return 0;
    const uint8_t *cursor=(const uint8_t*)bytes, *end=cursor+size;
    DerPart whole,tbs,algorithm,signature;
    if (!take(&cursor,end,&whole) || cursor!=end || whole.tag!=0x30) return 0;
    cursor=whole.body; end=cursor+whole.length;
    if (!take(&cursor,end,&tbs) || tbs.tag!=0x30 || !take(&cursor,end,&algorithm) || algorithm.tag!=0x30 ||
        !take(&cursor,end,&signature) || cursor!=end || signature.tag!=3 || signature.length<2 || signature.body[0]) return 0;
    static const uint8_t sha1WithRSA[]={6,9,0x2a,0x86,0x48,0x86,0xf7,0x0d,1,1,5,5,0};
    if (algorithm.length!=sizeof(sha1WithRSA) || memcmp(algorithm.body,sha1WithRSA,sizeof(sha1WithRSA))) return 0;
    @autoreleasepool {
        NSDictionary *attributes=@{(__bridge id)kSecAttrKeyType:(__bridge id)kSecAttrKeyTypeRSA,
            (__bridge id)kSecAttrKeyClass:(__bridge id)kSecAttrKeyClassPublic,
            (__bridge id)kSecAttrKeySizeInBits:@1024};
        NSData *keyBytes=[NSData dataWithBytes:HG_NintendoCaKey length:sizeof(HG_NintendoCaKey)];
        SecKeyRef key=SecKeyCreateWithData((__bridge CFDataRef)keyBytes,(__bridge CFDictionaryRef)attributes,NULL);
        if (!key) return 0;
        NSData *message=[NSData dataWithBytes:tbs.start length:tbs.size];
        NSData *signedBytes=[NSData dataWithBytes:signature.body+1 length:signature.length-1];
        bool signedByNintendo=SecKeyVerifySignature(key,kSecKeyAlgorithmRSASignatureMessagePKCS1v15SHA1,
            (__bridge CFDataRef)message,(__bridge CFDataRef)signedBytes,NULL);
        CFRelease(key);
        if (!signedByNintendo) return 0;
        NSData *data=[NSData dataWithBytes:bytes length:size];
        SecCertificateRef certificate=SecCertificateCreateWithData(NULL,(__bridge CFDataRef)data);
        if (!certificate) return 0;
        CFStringRef commonName=NULL;
        OSStatus status=SecCertificateCopyCommonName(certificate,&commonName);
        bool correctName=status==errSecSuccess && commonName &&
            [(__bridge NSString*)commonName caseInsensitiveCompare:[NSString stringWithUTF8String:hostname]]==NSOrderedSame;
        if (commonName) CFRelease(commonName);
        if (!correctName) { CFRelease(certificate); return 0; }
        NSArray *dateKeys=@[(__bridge id)kSecOIDX509V1ValidityNotBefore,(__bridge id)kSecOIDX509V1ValidityNotAfter];
        CFDictionaryRef values=SecCertificateCopyValues(certificate,(__bridge CFArrayRef)dateKeys,NULL);
        NSDictionary *dates=CFBridgingRelease(values);
        NSNumber *before=dates[dateKeys[0]][(__bridge id)kSecPropertyKeyValue];
        NSNumber *after=dates[dateKeys[1]][(__bridge id)kSecPropertyKeyValue];
        double now=unixTime-kCFAbsoluteTimeIntervalSince1970;
        if (![before isKindOfClass:NSNumber.class] || ![after isKindOfClass:NSNumber.class] ||
            now<before.doubleValue || now>after.doubleValue) { CFRelease(certificate); return 0; }
        /* The signature and exact service name above establish the original
         * trust anchor. Basic X.509 checks retain constraints without imposing
         * the public-web PKI's unrelated CA/key-age rules on this DS service. */
        SecPolicyRef policy=SecPolicyCreateBasicX509(); SecTrustRef trust=NULL;
        status=SecTrustCreateWithCertificates(certificate,policy,&trust); CFRelease(policy);
        bool valid=false;
        if (status==errSecSuccess && trust) {
            NSArray *anchors=@[(__bridge id)certificate];
            status=SecTrustSetAnchorCertificates(trust,(__bridge CFArrayRef)anchors);
            if (status==errSecSuccess) status=SecTrustSetAnchorCertificatesOnly(trust,true);
            if (status==errSecSuccess) status=SecTrustSetNetworkFetchAllowed(trust,false);
            NSDate *date=[NSDate dateWithTimeIntervalSince1970:unixTime];
            if (status==errSecSuccess) status=SecTrustSetVerifyDate(trust,(__bridge CFDateRef)date);
            valid=status==errSecSuccess && SecTrustEvaluateWithError(trust,NULL);
            CFRelease(trust);
        }
        CFRelease(certificate); return valid;
    }
}
