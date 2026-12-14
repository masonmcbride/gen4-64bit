/* WinHTTP implementation of the game NAS and download transport. */
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <winhttp.h>
#include <objbase.h>
#include <shellapi.h>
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
        const auto original = utf8(host);
        bool local = HG_NetUseLocal(), wiimmfi = HG_NetUseWiimmfi();
        bool conntest = _stricmp(original.c_str(), "conntest.nintendowifi.net") == 0;
        if (!local && (!wiimmfi || conntest)) return complete;
        char addressed[256];
        int mapped = HG_NetServiceHost(original.c_str(), addressed, sizeof(addressed));
        if (mapped < 0) return local ? no_connection : no_dns;
        if (mapped) {
            host = utf16(addressed);
            if (local) {
                port = 9000;
                secure = false;
                if (conntest) path = L"/conntest";
            } else if (_stricmp(original.c_str(), "nas.nintendowifi.net") == 0) {
                host = L"naswii.wiimmfi.de";
                port = INTERNET_DEFAULT_HTTP_PORT;
                secure = false;
            }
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

bool headers(std::string_view text, std::string &output, bool request)
{
    while (!text.empty()) {
        size_t end = text.find("\r\n");
        const auto line = text.substr(0, end);
        if (line.empty()) break;
        size_t colon = line.find(':');
        if (colon == line.npos || !colon) return false;
        if (!skip_header(line.substr(0, colon), request)) {
            output.append(line);
            output.append("\r\n");
        }
        if (end == text.npos) break;
        text.remove_prefix(end + 2);
    }
    return true;
}

int fetch(const char *urlText, std::string_view request, uint32_t timeoutMs, uint8_t *stream,
          size_t capacity, bool streaming, HG_HttpContinue proceed, HG_HttpProgress progress,
          void *context, HG_HttpResponse &output)
{
    if (!urlText || (streaming && !stream && capacity)) return bad_output;
    size_t first = request.find("\r\n"), end = request.find("\r\n\r\n");
    size_t space = request.find(' ');
    if (first == request.npos || end == request.npos || space >= first || !space || end > 65536)
        return bad_output;
    auto verb = utf16(request.substr(0, space));
    std::string requestedHeaders;
    if (verb.empty() || (end > first && !headers(request.substr(first + 2, end - first - 2), requestedHeaders, true)))
        return bad_output;
    requestedHeaders.append("Accept-Encoding: identity\r\n");
    auto headerText = utf16(requestedHeaders);
    if (headerText.empty()) return bad_output;
    const auto outgoing = request.substr(end + 4);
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
    uint64_t deadline = GetTickCount64() + (timeoutMs ? timeoutMs : 60000);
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
    if (!rawSize || rawSize > 65536 * sizeof(wchar_t)) return memory_limit;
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
    if (!headers(std::string_view(rawHeaders).substr(statusLine + 2), response, false)) return bad_output;
    DWORD expected = 0, extent = sizeof(expected);
    BOOL knownLength = WinHttpQueryHeaders(h, WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER,
                                           WINHTTP_HEADER_NAME_BY_INDEX, &expected, &extent, WINHTTP_NO_HEADER_INDEX);
    size_t length = 0;
    std::vector<uint8_t> collected;
    for (;;) {
        if (proceed && !proceed(context)) return cancelled;
        if (GetTickCount64() >= deadline) return timeout;
        result = wait(WinHttpReadData(h, buffer.data(), DWORD(buffer.size()), nullptr));
        if (result) return result;
        size_t bytes = transaction.bytes;
        if (!bytes) break;
        if (streaming) {
            if (bytes > capacity - length) return capacity_limit;
            std::memcpy(stream + length, buffer.data(), bytes);
        } else {
            if (bytes > 16 * 1024 * 1024 - length) return memory_limit;
            collected.insert(collected.end(), buffer.begin(), buffer.begin() + bytes);
        }
        length += bytes;
        if (progress) progress(context, length, knownLength ? int64_t(expected) : -1);
    }
    response.append("Content-Length: " + std::to_string(length) + "\r\n\r\n");
    if (response.size() > 65536) return memory_limit;
    size_t total = response.size() + collected.size();
    auto *payload = static_cast<uint8_t *>(std::malloc(total + 1));
    if (!payload) return memory_limit;
    std::memcpy(payload, response.data(), response.size());
    if (!collected.empty()) std::memcpy(payload + response.size(), collected.data(), collected.size());
    payload[total] = 0;
    output = {payload, total, int(status)};
    return complete;
}
} // namespace

extern "C" int HG_HttpFetch(const char *url, const char *request, uint32_t timeoutMs,
    HG_HttpContinue proceed, void *context, HG_HttpResponse *output)
{
    if (!output) return bad_output;
    *output = {};
    if (!request) return bad_output;
    try { return fetch(url, request, timeoutMs, nullptr, 0, false, proceed, nullptr, context, *output); }
    catch (const std::bad_alloc &) { return memory_limit; }
}

extern "C" int HG_HttpFetchStream(const char *url, const void *request, size_t size, uint32_t timeoutMs,
    void *body, size_t capacity, HG_HttpContinue proceed, HG_HttpProgress progress, void *context, HG_HttpResponse *output)
{
    if (!output) return bad_output;
    *output = {};
    if (!request) return bad_output;
    try {
        return fetch(url, {static_cast<const char *>(request), size}, timeoutMs, static_cast<uint8_t *>(body),
                     capacity, true, proceed, progress, context, *output);
    } catch (const std::bad_alloc &) { return memory_limit; }
}

extern "C" void HG_HttpResponseFree(HG_HttpResponse *response)
{
    if (response) { std::free(response->bytes); *response = {}; }
}

extern "C" int HG_HttpIsLoopbackUrl(const char *text)
{
    if (!text) return 0;
    try { return Url{}.parse(text, true) == complete; }
    catch (const std::bad_alloc &) { return 0; }
}

extern "C" int HG_HttpOpenLoopbackUrl(const char *text)
{
    if (!HG_HttpIsLoopbackUrl(text)) return 0;
    const auto wide = utf16(text);
    auto result = ShellExecuteW(nullptr, L"open", wide.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
    return reinterpret_cast<intptr_t>(result) > 32;
}

extern "C" int HG_CreateUuidString(char out[37])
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
