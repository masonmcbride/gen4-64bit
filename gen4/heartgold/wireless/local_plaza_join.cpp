#include "native_access.h"
#include "native_network.h"
#include "cJSON.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <filesystem>
#include <iterator>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <cmath>
#include "native_http.h"
#ifndef _WIN32
#include <strings.h>
#endif

namespace {
using Json = std::unique_ptr<cJSON, decltype(&cJSON_Delete)>;
using JsonText = std::unique_ptr<char, decltype(&cJSON_free)>;
enum class JoinState { idle, pending, authorized, denied };
std::mutex joinLock;
JoinState state = JoinState::idle;
unsigned generation;
double expires;

bool same_attempt(const char *received, const char *expected)
{
#ifdef _WIN32
    return received && _stricmp(received, expected) == 0;
#else
    return received && strcasecmp(received, expected) == 0;
#endif
}

double now()
{
    return std::chrono::duration<double>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

const char *string_value(const Json &object, const char *key)
{
    return cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(object.get(), key));
}

double number_value(const Json &object, const char *key)
{
    return cJSON_GetNumberValue(cJSON_GetObjectItemCaseSensitive(object.get(), key));
}

bool current(unsigned request)
{
    std::lock_guard<std::mutex> lock(joinLock);
    return generation == request;
}

Json post(const char *url, const char *key, const char *value)
{
    if (!HG_HttpIsLoopbackUrl(url)) return {nullptr, cJSON_Delete};
    Json payload(cJSON_CreateObject(), cJSON_Delete);
    if (!payload || !cJSON_AddStringToObject(payload.get(), key, value))
        return {nullptr, cJSON_Delete};
    JsonText body(cJSON_PrintUnformatted(payload.get()), cJSON_free);
    if (!body) return {nullptr, cJSON_Delete};
    std::string request = "POST / HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n\r\n";
    request += body.get();
    HG_HttpResponse response{};
    const int result = HG_HttpFetch(url, request.c_str(), 10000, nullptr, nullptr, &response);
    Json json(nullptr, cJSON_Delete);
    if (!result && response.status == 200 && response.bytes) {
        const char *bytes = reinterpret_cast<const char *>(response.bytes);
        const char *data = std::strstr(bytes, "\r\n\r\n");
        if (data) {
            data += 4;
            // Both transports supply a terminating byte after the wire response.
            json.reset(cJSON_ParseWithLengthOpts(data, response.size - (data - bytes) + 1, nullptr, true));
        }
    }
    if (!json) std::fprintf(stderr, "Plaza request failed (transport %d, HTTP %d)\n", result, response.status);
    HG_HttpResponseFree(&response);
    return json;
}

double authorize(unsigned request)
{
#ifdef _WIN32
    const wchar_t *path = _wgetenv(L"HEARTGOLD_LOCAL_AUTH_CONFIG");
#else
    const char *path = std::getenv("HEARTGOLD_LOCAL_AUTH_CONFIG");
#endif
    if (!path) {
        std::fputs("Plaza sign-in requires a local authorization configuration.\n", stderr);
        return 0;
    }
    std::ifstream input(std::filesystem::path(path), std::ios::binary);
    if (!input) return 0;
    const std::string raw(std::istreambuf_iterator<char>(input), {});
    Json config(cJSON_ParseWithOpts(raw.c_str(), nullptr, true), cJSON_Delete);
    const char *beginUrl = string_value(config, "beginUrl");
    const char *statusBaseUrl = string_value(config, "statusBaseUrl");
    if (!HG_HttpIsLoopbackUrl(beginUrl) || !HG_HttpIsLoopbackUrl(statusBaseUrl)) return 0;
    char attempt[37];
    if (!HG_CreateUuidString(attempt)) return 0;
    Json begin = post(beginUrl, "attemptId", attempt);
    const auto login = string_value(begin, "loginUrl");
    const auto token = string_value(begin, "pollToken");
    double until = number_value(begin, "expiresAtUnixSeconds");
    if (!HG_HttpIsLoopbackUrl(login) || !token || !*token || !std::isfinite(until) || until <= now() || !current(request))
        return 0;
    std::fprintf(stderr, "Native Plaza auth: employee browser sign-in required: %s\n", login);
    if (!std::getenv("HEARTGOLD_NO_BROWSER") && !HG_HttpOpenLoopbackUrl(login)) return 0;
    const std::string pollUrl = std::string(statusBaseUrl) + attempt + "/status";
    const double limit = now() + 180;
    if (until > limit) until = limit;
    while (now() < until && current(request)) {
        Json grant = post(pollUrl.c_str(), "pollToken", token);
        const char *status = string_value(grant, "status");
        if (!status || !current(request)) return 0;
        if (!std::strcmp(status, "authorized")) {
            const auto returnedId = string_value(grant, "attemptId");
            const double expiry = number_value(grant, "expiresAtUnixSeconds");
            if (!same_attempt(returnedId, attempt) || !std::isfinite(expiry) || expiry <= now()) return 0;
            std::fputs("Plaza sign-in succeeded. Original lobby login is still required.\n", stderr);
            return expiry;
        }
        if (std::strcmp(status, "pending")) {
            std::fputs("Plaza sign-in denied.\n", stderr);
            return 0;
        }
        std::this_thread::sleep_for(std::chrono::seconds(1));
    }
    return 0;
}

void authorize_async(unsigned request)
{
    double deadline = 0;
    try { deadline = authorize(request); }
    catch (...) { std::fputs("Native Plaza auth: request failed\n", stderr); }
    std::lock_guard<std::mutex> lock(joinLock);
    if (generation == request) {
        expires = deadline;
        state = deadline ? JoinState::authorized : JoinState::denied;
    }
}
}

int HG_LocalPlazaJoinPoll(void)
{
    if (!HG_NetUseLocal()) return 1;
    std::lock_guard<std::mutex> lock(joinLock);
    if (state == JoinState::authorized && now() >= expires) state = JoinState::idle;
    if (state == JoinState::idle) {
        state = JoinState::pending;
        try { std::thread(authorize_async, generation).detach(); }
        catch (...) { state = JoinState::denied; }
    }
    if (state == JoinState::authorized) return 1;
    return state == JoinState::denied ? -1 : 0;
}

void HG_LocalPlazaJoinReset(void)
{
    std::lock_guard<std::mutex> lock(joinLock);
    ++generation;
    expires = 0;
    state = JoinState::idle;
}

int HG_LocalPlazaJoinIsPending(void)
{
    std::lock_guard<std::mutex> lock(joinLock);
    return HG_NetUseLocal() && state == JoinState::pending;
}

const char *HG_LocalPlazaCaseSignalMessage(int bank, int message)
{
    const char *enabled = std::getenv("HEARTGOLD_CASESIGNAL");
    if (!HG_NetUseLocal() || !enabled || std::strcmp(enabled, "1") || bank != 1) return nullptr;
    if (message == 34) return "CaseSignal";
    if (message != 19) return nullptr;
    if (!std::getenv("HEARTGOLD_NO_BROWSER") &&
        !HG_HttpOpenLoopbackUrl("http://127.0.0.1:5081/?interaction=plaza.info.news"))
        std::fputs("Could not open the CaseSignal browser.\n", stderr);
    return "Checking September tickets.\nSee the answer in your browser.";
}
