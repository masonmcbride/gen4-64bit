/* Original Nintendo NAS trust: its private CA is in the game, not macOS's
 * public root store. Authenticate the certificate with that exact key, then
 * check its name, dates and X.509 constraints. No arbitrary certificate or
 * replacement CA is accepted. This retains the DS's RSA/SHA1 trust semantics. */
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include "native_http.h"
#include <math.h>
#include <string.h>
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
