// Adapt DS HTTP/1 messages to the host's asynchronous HTTP implementation.
// Each backend returns redirects and HTTP errors to the original game parser.
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <winhttp.h>
#include <objbase.h>
#include <shellapi.h>
#define strcasecmp _stricmp
#else
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include <atomic>
#include <dispatch/dispatch.h>
#include <math.h>
#include <stdio.h>
#include <time.h>
#endif
#include "native_http.h"
#include "native_network.h"
#include <algorithm>
#include <array>
#include <climits>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <new>
#include <string>
#include <string_view>
#include <vector>

namespace {
enum Result { complete, bad_output = 5, no_dns = 2, no_connection = 3,
              memory_limit = 4, timeout = 6, cancelled = 7, capacity_limit = 8 };

constexpr size_t maxHeaders = 65536, maxBody = 16 * 1024 * 1024;

struct Endpoint {
    char host[256]{};
    int port{};
    bool connectionTest{};

    int resolve(const char *name) {
        if (!name) return no_connection;
        const bool local = HG_NetUseLocal();
        const bool test = !strcasecmp(name, "conntest.nintendowifi.net");
        if (!local && (!HG_NetUseWiimmfi() || test)) return complete;
        int mapped = HG_NetServiceHost(name, host, sizeof(host));
        if (mapped < 0) return local ? no_connection : no_dns;
        if (!mapped) {
            host[0] = 0;
        } else if (local) {
            port = 9000;
            connectionTest = test;
        } else if (!strcasecmp(name, "nas.nintendowifi.net")) {
            // Wiimmfi NAS uses HTTP by explicit choice. Never retry a TLS failure.
            std::strcpy(host, "naswii.wiimmfi.de");
            port = 80;
        }
        return complete;
    }
};

bool skip_header(std::string_view name, bool request)
{
    std::string lower(name);
    for (char &c : lower) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    return lower == "content-length" || lower == "transfer-encoding" ||
           (request ? lower == "host" || lower == "connection" || lower == "accept-encoding" : lower == "content-encoding");
}

template<class Append>
bool headers(std::string_view text, bool request, Append append)
{
    while (!text.empty()) {
        size_t end = text.find("\r\n");
        auto line = text.substr(0, end);
        if (line.empty()) break;
        size_t colon = line.find(':');
        if (colon == line.npos || !colon) return false;
        if (!skip_header(line.substr(0, colon), request) && !append(line, colon)) return false;
        if (end == text.npos) break;
        text.remove_prefix(end + 2);
    }
    return true;
}

struct WireRequest {
    std::string_view method, fields, body;

    bool parse(std::string_view wire) {
        size_t first = wire.find("\r\n"), end = wire.find("\r\n\r\n");
        if (end == wire.npos || end > maxHeaders || wire.substr(0, end).find('\0') != wire.npos) return false;
        auto line = wire.substr(0, first);
        size_t space = line.find(' ');
        if (!space || space == line.npos || line.find(' ', space + 1) == line.npos) return false;
        method = line.substr(0, space);
        if (first < end) fields = wire.substr(first + 2, end - first - 2);
        body = wire.substr(end + 4);
        return true;
    }
};

struct Transfer {
    uint8_t *data;
    size_t capacity;
    HG_HttpProgress progress;
};

// Host callbacks deliver a decoded entity. Stream into the game's buffer or
// accumulate a bounded reply for the HTTP/1 parser, even without Content-Length.
struct ResponseBody {
    Transfer *download{};
    std::vector<uint8_t> bytes;
    size_t length{};

    int append(const uint8_t *data, size_t count) {
        if (!count) return complete;
        if (download) {
            if (count > download->capacity - length) return capacity_limit;
            std::memcpy(download->data + length, data, count);
        } else {
            if (count > maxBody - length) return memory_limit;
            try { bytes.insert(bytes.end(), data, data + count); }
            catch (const std::bad_alloc &) { return memory_limit; }
        }
        length += count;
        return complete;
    }

    int publish(HG_HttpResponse &output, int status, std::string &head) const {
        head.append("Content-Length: " + std::to_string(length) + "\r\n\r\n");
        if (head.size() > maxHeaders) return memory_limit;
        size_t size = head.size() + bytes.size();
        auto *payload = static_cast<unsigned char *>(std::malloc(size + 1));
        if (!payload) return memory_limit;
        std::memcpy(payload, head.data(), head.size());
        if (!bytes.empty()) std::memcpy(payload + head.size(), bytes.data(), bytes.size());
        payload[size] = 0;
        output = {payload, size, status};
        return complete;
    }
};

#ifdef _WIN32
struct Handle {
    HINTERNET value{};
    ~Handle() { if (value) WinHttpCloseHandle(value); }
};

struct Request {
    Handle handle;
    HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    HANDLE closed = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    DWORD error{}, bytes{};
    bool receivingCallbacks{};

    ~Request() {
        if (receivingCallbacks) {
            WinHttpCloseHandle(handle.value);
            handle.value = nullptr;
            WaitForSingleObject(closed, INFINITE);
        }
        if (event) CloseHandle(event);
        if (closed) CloseHandle(closed);
    }
    static void CALLBACK notify(HINTERNET, DWORD_PTR context, DWORD status, void *info, DWORD length) {
        auto *request = reinterpret_cast<Request *>(context);
        if (!request) return;
        switch (status) {
            case WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING:
                SetEvent(request->closed);
                return;
            case WINHTTP_CALLBACK_STATUS_REQUEST_ERROR:
                request->error = static_cast<const WINHTTP_ASYNC_RESULT *>(info)->dwError;
                break;
            case WINHTTP_CALLBACK_STATUS_READ_COMPLETE:
                request->bytes = length;
                break;
            case WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE:
            case WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE:
                break;
            default:
                return;
        }
        SetEvent(request->event);
    }
    bool attach(HINTERNET value) {
        handle.value = value;
        if (!value || !event || !closed) return false;
        if (WinHttpSetStatusCallback(value, notify, WINHTTP_CALLBACK_FLAG_SENDREQUEST_COMPLETE |
            WINHTTP_CALLBACK_FLAG_HEADERS_AVAILABLE | WINHTTP_CALLBACK_FLAG_READ_COMPLETE |
            WINHTTP_CALLBACK_FLAG_REQUEST_ERROR | WINHTTP_CALLBACK_FLAG_HANDLES, 0)
            == WINHTTP_INVALID_STATUS_CALLBACK) return false;
        DWORD_PTR context = reinterpret_cast<DWORD_PTR>(this);
        receivingCallbacks = WinHttpSetOption(value, WINHTTP_OPTION_CONTEXT_VALUE, &context, sizeof(context));
        return receivingCallbacks;
    }
    int wait(BOOL accepted, uint64_t deadline, HG_HttpContinue proceed, void *context) {
        DWORD result = accepted ? 0 : GetLastError();
        if (!result || result == ERROR_IO_PENDING) {
            for (;;) {
                DWORD waitResult = WaitForSingleObject(event, 10);
                if (waitResult == WAIT_OBJECT_0) { result = error; break; }
                if (waitResult != WAIT_TIMEOUT) return bad_output;
                if (proceed && !proceed(context)) return cancelled;
                if (GetTickCount64() >= deadline) return timeout;
            }
        }
        switch (result) {
            case 0: return complete;
            case ERROR_WINHTTP_NAME_NOT_RESOLVED: return no_dns;
            case ERROR_WINHTTP_TIMEOUT: return timeout;
            case ERROR_WINHTTP_OPERATION_CANCELLED: return cancelled;
            default: return no_connection;
        }
    }
};

std::wstring utf16(std::string_view bytes)
{
    if (bytes.empty() || bytes.size() > INT_MAX) return {};
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), nullptr, 0);
    if (!size) return {};
    std::wstring result(size, L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), result.data(), size))
        return {};
    return result;
}

std::string utf8(std::wstring_view bytes)
{
    if (bytes.empty() || bytes.size() > INT_MAX) return {};
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), nullptr, 0, nullptr, nullptr);
    if (!size) return {};
    std::string result(size, '\0');
    if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), result.data(), size, nullptr, nullptr))
        return {};
    return result;
}

struct Url {
    std::wstring host, path;
    INTERNET_PORT port{};
    bool secure{};
    int parse(const char *text, bool loopbackOnly = false) {
        std::wstring wide = utf16(text);
        URL_COMPONENTS fields{};
        fields.dwStructSize = sizeof(fields);
        fields.dwHostNameLength = fields.dwUrlPathLength = fields.dwExtraInfoLength =
            fields.dwUserNameLength = fields.dwPasswordLength = DWORD(-1);
        if (wide.empty() || !WinHttpCrackUrl(wide.c_str(), DWORD(wide.size()), 0, &fields) ||
            !fields.dwHostNameLength || (fields.nScheme != INTERNET_SCHEME_HTTP && fields.nScheme != INTERNET_SCHEME_HTTPS))
            return no_connection;
        host.assign(fields.lpszHostName, fields.dwHostNameLength);
        if (loopbackOnly)
            return !fields.dwUserNameLength && !fields.dwPasswordLength &&
                   (!_wcsicmp(host.c_str(), L"localhost") || host == L"127.0.0.1")
                ? complete : no_connection;
        path = fields.dwUrlPathLength ? std::wstring(fields.lpszUrlPath, fields.dwUrlPathLength) : L"/";
        if (fields.dwExtraInfoLength) path.append(fields.lpszExtraInfo, fields.dwExtraInfoLength);
        port = fields.nPort;
        secure = fields.nScheme == INTERNET_SCHEME_HTTPS;
        Endpoint route;
        int result = route.resolve(utf8(host).c_str());
        if (result) return result;
        if (*route.host) host = utf16(route.host);
        if (route.port) {
            port = INTERNET_PORT(route.port);
            secure = false;
        }
        if (route.connectionTest) path = L"/conntest";
        return complete;
    }
};

} // namespace

int HG_HttpIsLoopbackUrl(const char *text)
{
    if (!text) return 0;
    try { return Url{}.parse(text, true) == complete; }
    catch (const std::bad_alloc &) { return 0; }
}

int HG_HttpOpenLoopbackUrl(const char *text)
{
    if (!HG_HttpIsLoopbackUrl(text)) return 0;
    const auto wide = utf16(text);
    auto result = ShellExecuteW(nullptr, L"open", wide.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
    return reinterpret_cast<intptr_t>(result) > 32;
}

int HG_CreateUuidString(char out[37])
{
    GUID guid;
    wchar_t formatted[39];
    if (FAILED(CoCreateGuid(&guid)) || StringFromGUID2(guid, formatted, 39) != 39)
        return 0;
    for (size_t index = 0; index < 36; ++index)
        out[index] = static_cast<char>(formatted[index + 1]);
    out[36] = 0;
    return 1;
}

namespace {
bool appendLine(std::string &text, std::string_view fields, bool request)
{
    return headers(fields, request, [&](auto line, size_t) {
        text.append(line).append("\r\n");
        return true;
    });
}

int fetch(const char *urlText, const WireRequest &wire, uint32_t timeoutMs, Transfer *download,
          HG_HttpContinue proceed, void *context, HG_HttpResponse &output)
{
    auto verb = utf16(wire.method);
    std::string requestedHeaders;
    if (verb.empty() || !appendLine(requestedHeaders, wire.fields, true)) return bad_output;
    requestedHeaders.append("Accept-Encoding: identity\r\n");
    auto headerText = utf16(requestedHeaders);
    if (headerText.empty()) return bad_output;
    const auto outgoing = wire.body;
    if (outgoing.size() > std::numeric_limits<DWORD>::max()) return memory_limit;
    if (proceed && !proceed(context)) return cancelled;
    Url url;
    int result = url.parse(urlText);
    if (result) return result;
    Handle session{WinHttpOpen(L"gen4-64bit", HG_NetUseLocal() ? WINHTTP_ACCESS_TYPE_NO_PROXY : WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                               WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, WINHTTP_FLAG_ASYNC)};
    if (!session.value) return no_connection;
    Handle connection{WinHttpConnect(session.value, url.host.c_str(), url.port, 0)};
    if (!connection.value) return no_connection;

    // Keep these buffers alive until Request closes and receives its last callback.
    std::array<uint8_t, 16384> buffer;
    Request transaction;
    if (!transaction.attach(WinHttpOpenRequest(connection.value, verb.c_str(), url.path.c_str(),
            nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, url.secure ? WINHTTP_FLAG_SECURE : 0)))
        return no_connection;
    HINTERNET h = transaction.handle.value;
    DWORD disabled = WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES;
    if (!WinHttpSetOption(h, WINHTTP_OPTION_DISABLE_FEATURE, &disabled, sizeof(disabled))) return no_connection;
    uint64_t deadline = GetTickCount64() + timeoutMs;
    auto wait = [&](BOOL accepted) { return transaction.wait(accepted, deadline, proceed, context); };
    DWORD size = DWORD(outgoing.size());
    result = wait(WinHttpSendRequest(h, headerText.c_str(), DWORD(headerText.size()),
        size ? const_cast<char *>(outgoing.data()) : nullptr, size, size, reinterpret_cast<DWORD_PTR>(&transaction)));
    if (result) return result;
    result = wait(WinHttpReceiveResponse(h, nullptr));
    if (result) return result;
    DWORD status = 0, count = sizeof(status);
    if (!WinHttpQueryHeaders(h, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                             WINHTTP_HEADER_NAME_BY_INDEX, &status, &count, WINHTTP_NO_HEADER_INDEX))
        return bad_output;
    DWORD rawSize = 0;
    WinHttpQueryHeaders(h, WINHTTP_QUERY_RAW_HEADERS_CRLF, WINHTTP_HEADER_NAME_BY_INDEX, nullptr, &rawSize, nullptr);
    if (!rawSize || rawSize > maxHeaders * sizeof(wchar_t)) return memory_limit;
    std::wstring raw(rawSize / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(h, WINHTTP_QUERY_RAW_HEADERS_CRLF, WINHTTP_HEADER_NAME_BY_INDEX, raw.data(), &rawSize, nullptr))
        return bad_output;
    auto rawHeaders = utf8(std::wstring_view(raw.c_str()));
    size_t statusLine = rawHeaders.find("\r\n");
    if (statusLine == rawHeaders.npos) return bad_output;
    std::string response = "HTTP/1.1 " + std::to_string(status);
    size_t reason = rawHeaders.find(' ', rawHeaders.find(' ') + 1);
    if (reason < statusLine) response.append(rawHeaders, reason, statusLine - reason);
    response.append("\r\n");
    if (!appendLine(response, std::string_view(rawHeaders).substr(statusLine + 2), false)) return bad_output;
    DWORD expected = 0, extent = sizeof(expected);
    BOOL knownLength = WinHttpQueryHeaders(h, WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER,
                                           WINHTTP_HEADER_NAME_BY_INDEX, &expected, &extent, WINHTTP_NO_HEADER_INDEX);
    ResponseBody body;
    body.download = download;
    for (;;) {
        if (proceed && !proceed(context)) return cancelled;
        if (GetTickCount64() >= deadline) return timeout;
        result = wait(WinHttpReadData(h, buffer.data(), DWORD(buffer.size()), nullptr));
        if (result) return result;
        if (!transaction.bytes) break;
        result = body.append(buffer.data(), transaction.bytes);
        if (result) return result;
        if (download && download->progress)
            download->progress(context, body.length, knownLength ? int64_t(expected) : -1);
    }
    return body.publish(output, int(status), response);
}
#else
} // namespace

// The delegate queue owns body until completion. Only the atomic counters
// are read by the waiting thread while the request is in progress.
@interface HGHttpStream : NSObject <NSURLSessionDataDelegate> {
@public
    ResponseBody body;
    std::atomic<size_t> received;
    std::atomic<int64_t> expected;
}
@property(strong) NSHTTPURLResponse *response;
@property(strong) NSError *error;
@property(strong) dispatch_semaphore_t done;
@property int failure;
@end

@implementation HGHttpStream
- (void)URLSession:(NSURLSession *)session didReceiveChallenge:(NSURLAuthenticationChallenge *)challenge
    completionHandler:(void (^)(NSURLSessionAuthChallengeDisposition, NSURLCredential *))handler {
    SecTrustRef trust=challenge.protectionSpace.serverTrust;
    if ([challenge.protectionSpace.authenticationMethod isEqualToString:NSURLAuthenticationMethodServerTrust] && trust) {
        __attribute__((objc_precise_lifetime)) NSArray *chain = nil;
        SecCertificateRef certificate;
        if (@available(macOS 12.0, *)) {
            chain = CFBridgingRelease(SecTrustCopyCertificateChain(trust));
            certificate = (__bridge SecCertificateRef)chain.firstObject;
        } else {
            certificate = SecTrustGetCertificateAtIndex(trust, 0);
        }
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
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task
    didReceiveResponse:(NSURLResponse *)response
    completionHandler:(void (^)(NSURLSessionResponseDisposition))handler {
    if ([response isKindOfClass:NSHTTPURLResponse.class]) {
        self.response = (NSHTTPURLResponse *)response;
    }
    expected.store(response.expectedContentLength);
    if (body.download && response.expectedContentLength > 0 &&
        (uint64_t)response.expectedContentLength > body.download->capacity
        && ![task.originalRequest.HTTPMethod isEqualToString:@"HEAD"]) {
        self.failure = capacity_limit;
        handler(NSURLSessionResponseCancel);
    } else {
        handler(NSURLSessionResponseAllow);
    }
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)bytes {
    if (self.failure) return;
    self.failure = body.append(static_cast<const uint8_t *>(bytes.bytes), bytes.length);
    if (self.failure) [task cancel];
    received.store(body.length);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)error {
    if (!self.response && [task.response isKindOfClass:NSHTTPURLResponse.class]) {
        self.response = (NSHTTPURLResponse *)task.response;
    }
    self.error = error;
    dispatch_semaphore_signal(self.done);
}
@end

int HG_HttpIsLoopbackUrl(const char *text) {
    if (!text) return 0;
    @autoreleasepool {
        NSString *value = [NSString stringWithUTF8String:text];
        NSURL *url = value ? [NSURL URLWithString:value] : nil;
        return url.host.length && url.scheme.length && !url.user && !url.password &&
            [@[@"localhost", @"127.0.0.1"] containsObject:url.host.lowercaseString] &&
            [@[@"http", @"https"] containsObject:url.scheme.lowercaseString];
    }
}

int HG_HttpOpenLoopbackUrl(const char *text) {
    if (!HG_HttpIsLoopbackUrl(text)) return 0;
    @autoreleasepool {
        NSTask *browser = [NSTask new];
        browser.executableURL = [NSURL fileURLWithPath:@"/usr/bin/open"];
        browser.arguments = @[[NSString stringWithUTF8String:text]];
        return [browser launchAndReturnError:NULL];
    }
}

int HG_CreateUuidString(char out[37]) {
    @autoreleasepool {
        return [NSUUID.UUID.UUIDString getCString:out maxLength:37 encoding:NSASCIIStringEncoding];
    }
}

static double monotonic(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
/* Original Nintendo NAS trust: its private CA is in the game, not macOS's
 * public root store. Authenticate the certificate with that exact key, then
 * check its name, dates and X.509 constraints. No arbitrary certificate or
 * replacement CA is accepted. This retains the DS's RSA/SHA1 trust semantics. */
#include "macos/native_nintendo_ca.inc"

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

namespace {
NSString *utf8(std::string_view text) {
    return [[NSString alloc] initWithBytes:text.data() length:text.size() encoding:NSUTF8StringEncoding];
}

int fetch(const char *urlText, const WireRequest &wire, uint32_t timeoutMs, Transfer *download,
          HG_HttpContinue proceed, void *context, HG_HttpResponse &output)
{
    @autoreleasepool {
        NSString *text = [NSString stringWithUTF8String:urlText];
        NSURL *url = text ? [NSURL URLWithString:text] : nil;
        if (!url.host.length || !([url.scheme isEqualToString:@"http"] || [url.scheme isEqualToString:@"https"]))
            return no_connection;
        Endpoint route;
        int error = route.resolve(url.host.UTF8String);
        if (error) return error;
        if (*route.host) {
            NSURLComponents *parts = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
            parts.host = [NSString stringWithUTF8String:route.host];
            if (route.port) {
                parts.scheme = @"http";
                parts.port = @(route.port);
            }
            if (route.connectionTest) parts.path = @"/conntest";
            url = parts.URL;
            if (!url) return no_connection;
            if (HG_NetUseWiimmfi())
                fprintf(stderr, "Native backend: wiimmfi endpoint=%s://%s\n", url.scheme.UTF8String, url.host.UTF8String);
        }
        NSString *method = utf8(wire.method);
        if (!method) return bad_output;
        NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:url];
        request.HTTPMethod = method;
        request.timeoutInterval = timeoutMs / 1000.;
        request.cachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
        request.HTTPShouldHandleCookies = NO;
        if (!headers(wire.fields, true, [&](auto line, size_t colon) {
            NSString *key = utf8(line.substr(0, colon)), *value = utf8(line.substr(colon + 1));
            if (!key || !value) return false;
            [request setValue:[value stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet]
                         forHTTPHeaderField:key];
            return true;
        })) return bad_output;
        [request setValue:@"identity" forHTTPHeaderField:@"Accept-Encoding"];
        if (!wire.body.empty()) request.HTTPBody = [NSData dataWithBytes:wire.body.data() length:wire.body.size()];
        HGHttpStream *stream = [HGHttpStream new];
        stream->body.download = download;
        stream->received.store(0);
        stream->expected.store(-1);
        stream.done = dispatch_semaphore_create(0);
        HG_HttpProgress progress = download ? download->progress : nullptr;
        NSURLSessionConfiguration *configuration = NSURLSessionConfiguration.ephemeralSessionConfiguration;
        if (HG_NetUseLocal()) configuration.connectionProxyDictionary=@{};
        configuration.HTTPCookieStorage = nil;
        configuration.URLCache = nil;
        configuration.requestCachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
        NSURLSession *session = [NSURLSession sessionWithConfiguration:configuration delegate:stream delegateQueue:nil];
        NSURLSessionDataTask *task = [session dataTaskWithRequest:request];
        [task resume];
        int failure = 0;
        double deadline = monotonic() + timeoutMs / 1000.;
        while (dispatch_semaphore_wait(stream.done, dispatch_time(DISPATCH_TIME_NOW, 10*NSEC_PER_MSEC))) {
            if (progress) progress(context, stream->received.load(), stream->expected.load());
            if (proceed && !proceed(context)) { failure = cancelled; break; }
            if (monotonic() >= deadline) { failure = timeout; break; }
        }
        if (failure) {
            [task cancel];
            if (download) dispatch_semaphore_wait(stream.done, DISPATCH_TIME_FOREVER);
        }
        [session finishTasksAndInvalidate];
        if (progress) progress(context, stream->received.load(), stream->expected.load());
        if (failure) return failure;
        if (stream.failure) return stream.failure;
        if (stream.error || !stream.response) {
            NSInteger code = stream.error.code;
            fprintf(stderr, "Native HTTP: host=%s error=%ld\n", url.host.UTF8String, (long)code);
            if (code == NSURLErrorCannotFindHost || code == NSURLErrorDNSLookupFailed) return no_dns;
            if (code == NSURLErrorTimedOut) return timeout;
            if (code == NSURLErrorCancelled) return cancelled;
            return no_connection;
        }
        NSInteger status = stream.response.statusCode;
        NSMutableString *head = [NSMutableString stringWithFormat:@"HTTP/1.1 %ld %@\r\n", (long)status,
            [NSHTTPURLResponse localizedStringForStatusCode:status]];
        for (NSString *key in stream.response.allHeaderFields) {
            if (!skip_header(key.UTF8String, false))
                [head appendFormat:@"%@: %@\r\n", key, stream.response.allHeaderFields[key]];
        }
        const char *encoded = head.UTF8String;
        if (!encoded) return memory_limit;
        std::string response(encoded);
        int code = stream->body.publish(output, int(status), response);
        if (!code)
            fprintf(stderr, "Native HTTP: host=%s status=%d bytes=%zu\n", url.host.UTF8String, output.status, output.size);
        return code;
    }
}
#endif

int request(const char *url, const void *data, size_t size, uint32_t timeoutMs, Transfer *download,
            HG_HttpContinue proceed, void *context, HG_HttpResponse *output)
{
    if (!output) return bad_output;
    *output = {};
    if (!url || !data || (download && !download->data && download->capacity)) return bad_output;
    WireRequest wire;
    if (!wire.parse({static_cast<const char *>(data), size})) return bad_output;
    try {
        return fetch(url, wire, timeoutMs ? timeoutMs : 60000, download, proceed, context, *output);
    } catch (const std::bad_alloc &) { return memory_limit; }
}
} // namespace

int HG_HttpFetch(const char *url, const char *data, uint32_t timeoutMs, HG_HttpContinue proceed,
                 void *context, HG_HttpResponse *output)
{
    return request(url, data, data && output ? std::strlen(data) : 0, timeoutMs, nullptr, proceed, context, output);
}

int HG_HttpFetchStream(const char *url, const void *data, size_t size, uint32_t timeoutMs,
    void *body, size_t capacity, HG_HttpContinue proceed, HG_HttpProgress progress, void *context, HG_HttpResponse *output)
{
    Transfer download{static_cast<uint8_t *>(body), capacity, progress};
    return request(url, data, size, timeoutMs, &download, proceed, context, output);
}

void HG_HttpResponseFree(HG_HttpResponse *response)
{
    if (response) { std::free(response->bytes); *response = {}; }
}
