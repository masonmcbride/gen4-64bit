/* SPDX-License-Identifier: MIT */
#include "desktop.h"
#include <ntr_host.h>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <system_error>
#include <thread>
#include <utility>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include "image_file.h"
#include <process.h>
#include <climits>
#else
#include <CoreFoundation/CoreFoundation.h>
#include <pthread.h>
#endif

using Clock = std::chrono::steady_clock;
using Milliseconds = std::chrono::milliseconds;

static uint64_t monotonic_ns()
{
#ifdef _WIN32
    static const auto origin = Clock::now();
    return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - origin).count();
#else
    // The presentation timestamps use the macOS system monotonic clock.
    return clock_gettime_nsec_np(CLOCK_MONOTONIC);
#endif
}

int HG_StartupTracing()
{
    const char *value = std::getenv("HEARTGOLD_STARTUP_TRACE");
    return value && std::strcmp(value, "1") == 0;
}

void HG_StartupMark(const char *stage)
{
    if (!HG_StartupTracing()) return;
    auto elapsed = monotonic_ns();
#ifdef _WIN32
    if (std::strcmp(stage, "main") == 0) {
        FILETIME time;
        GetSystemTimePreciseAsFileTime(&time);
        uint64_t ticks = (uint64_t(time.dwHighDateTime) << 32) | time.dwLowDateTime;
        auto origin = (ticks - 116444736000000000ull) * 100 - elapsed;
        std::fprintf(stderr, "HG_STARTUP_CLOCK unix_ns=%llu\n", origin);
    }
#endif
    std::fprintf(stderr, "HG_STARTUP stage=%s ns=%llu\n", stage, (unsigned long long)elapsed);
}

void HG_StartupPresented(double seconds)
{
    if (HG_StartupTracing() && seconds > 0)
        std::fprintf(stderr, "HG_STARTUP stage=first_present ns=%llu presented_ns=%llu\n",
                     (unsigned long long)monotonic_ns(), (unsigned long long)(seconds * 1e9));
}

uint64_t HG_GetTicks64()
{
#ifdef _WIN32
    return monotonic_ns() / 1000000;
#else
    static const uint64_t origin = monotonic_ns();
    return (monotonic_ns() - origin) / 1000000;
#endif
}

void HG_Delay(uint32_t ms)
{
#ifdef _WIN32
    Sleep(ms);
#else
    std::this_thread::sleep_for(Milliseconds(ms));
#endif
}

struct HG_Thread {
    std::thread worker;
    char name[64]{};
    int status = 0;
};

HG_Thread *HG_CreateThread(int (*entry)(void *), const char *name, void *arg)
{
    if (!entry) { errno = EINVAL; return nullptr; }
    try {
        auto thread = std::make_unique<HG_Thread>();
        if (name) std::snprintf(thread->name, sizeof(thread->name), "%s", name);
        thread->worker = std::thread([t = thread.get(), entry, arg] {
#ifndef _WIN32
            if (t->name[0] && pthread_setname_np(t->name)) std::abort();
#endif
            t->status = entry(arg);
        });
        return thread.release();
    } catch (const std::system_error &error) {
        errno = error.code().value();
    } catch (const std::bad_alloc &) {
        errno = ENOMEM;
    }
    return nullptr;
}

HG_ThreadID HG_GetThreadID(HG_Thread *thread)
{
#ifdef _WIN32
    return thread ? GetThreadId(thread->worker.native_handle()) : GetCurrentThreadId();
#else
    uint64_t id;
    if (pthread_threadid_np(thread ? thread->worker.native_handle() : nullptr, &id)) std::abort();
    return id;
#endif
}

void HG_WaitThread(HG_Thread *thread, int *status)
{
    if (!thread) return;
    thread->worker.join();
    if (status) *status = thread->status;
    delete thread;
}

struct HG_Mutex { std::recursive_mutex lock; };

HG_Mutex *HG_CreateMutex()
{
    try {
        return new (std::nothrow) HG_Mutex;
    } catch (const std::system_error &) {
        return nullptr;
    }
}

int HG_LockMutex(HG_Mutex *mutex)
{
    try {
        mutex->lock.lock();
        return 0;
    } catch (const std::system_error &) {
        return -1;
    }
}

int HG_UnlockMutex(HG_Mutex *mutex)
{
    mutex->lock.unlock();
    return 0;
}

int HG_TryLockMutex(HG_Mutex *mutex) { return mutex->lock.try_lock() ? 0 : 1; }
void HG_DestroyMutex(HG_Mutex *mutex) { delete mutex; }

// The SDK allows the full unsigned token range and reserves UINT32_MAX for infinite waits.
struct HG_Semaphore {
    std::mutex lock;
    std::condition_variable ready;
    uint32_t count;
    explicit HG_Semaphore(uint32_t initial) : count(initial) {}
};

HG_Semaphore *HG_CreateSemaphore(uint32_t count)
{
    try {
        return new (std::nothrow) HG_Semaphore(count);
    } catch (const std::system_error &) {
        return nullptr;
    }
}

int HG_SemPost(HG_Semaphore *sem)
{
    std::lock_guard guard(sem->lock);
    if (sem->count == UINT32_MAX) return -1;
    ++sem->count;
    sem->ready.notify_one();
    return 0;
}

int HG_SemWaitTimeout(HG_Semaphore *sem, uint32_t ms)
{
    const auto deadline = Clock::now() + Milliseconds(ms);
    std::unique_lock guard(sem->lock);
    auto available = [sem] { return sem->count != 0; };
    if (ms == UINT32_MAX)
        sem->ready.wait(guard, available);
    else if (!sem->ready.wait_until(guard, deadline, available))
        return 1;
    --sem->count;
    return 0;
}

int HG_SemWait(HG_Semaphore *sem) { return HG_SemWaitTimeout(sem, UINT32_MAX); }
void HG_DestroySemaphore(HG_Semaphore *sem) { delete sem; }

// The worker owns its timer. The registry only holds a pointer until cancellation
// or expiry. Callbacks run outside the lock and can remove their own timer.
struct Timer {
    HG_TimerID id;
    Timer *next;
    std::thread worker;
    std::condition_variable changed;
    bool cancelled = false;
};

static std::mutex timers_lock;
static Timer *timers;
static HG_TimerID next_timer_id;

static Timer **find_timer(HG_TimerID id)
{
    Timer **link = &timers;
    while (*link && (*link)->id != id) link = &(*link)->next;
    return link;
}

static void run_timer(std::unique_ptr<Timer> timer, uint32_t interval,
                      uint32_t (*callback)(uint32_t, void *), void *arg)
{
    std::unique_lock guard(timers_lock);
    while (!timer->cancelled && interval) {
        if (timer->changed.wait_for(guard, Milliseconds(interval), [&] { return timer->cancelled; }))
            break;
        guard.unlock();
        interval = callback(interval, arg);
        guard.lock();
    }
    if (!timer->cancelled) {
        *find_timer(timer->id) = timer->next;
        timer->worker.detach();
    }
}

HG_TimerID HG_AddTimer(uint32_t interval, uint32_t (*callback)(uint32_t, void *), void *arg)
{
    if (!callback) { errno = EINVAL; return 0; }
    try {
        auto owner = std::make_unique<Timer>();
        std::lock_guard guard(timers_lock);
        Timer *timer = owner.get();
        if (++next_timer_id == 0) std::abort();
        timer->id = next_timer_id;
        timer->next = timers;
        timer->worker = std::thread(run_timer, std::move(owner), interval ? interval : 1, callback, arg);
        timers = timer;
        return timer->id;
    } catch (const std::system_error &error) {
        errno = error.code().value();
    } catch (const std::bad_alloc &) {
        errno = ENOMEM;
    }
    return 0;
}

int HG_RemoveTimer(HG_TimerID id)
{
    std::unique_lock guard(timers_lock);
    Timer **link = find_timer(id);
    Timer *timer = *link;
    if (!timer) return 0;
    *link = timer->next;
    timer->cancelled = true;
    auto worker = std::move(timer->worker);
    timer->changed.notify_one();
    guard.unlock();
    if (worker.get_id() == std::this_thread::get_id())
        worker.detach();
    else
        worker.join();
    return 1;
}

#ifdef _WIN32
using WideText = std::unique_ptr<wchar_t, decltype(&std::free)>;

static WideText wide(const char *text)
{
    return WideText(HG_WindowsPath(text), std::free);
}

int HG_ShowMessage(const char *title, const char *message)
{
    auto heading = wide(title), body = wide(message);
    return heading && body && MessageBoxW(nullptr, body.get(), heading.get(), MB_OK | MB_ICONINFORMATION) ? 0 : -1;
}

int HG_HostUtf16ToUtf8(const uint16_t *text, size_t units, char *output, size_t capacity)
{
    if (!text || !output || !capacity || units > INT_MAX || capacity > INT_MAX) return -1;
    if (!units) { output[0] = 0; return 0; }
    int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, (const wchar_t *)text, (int)units,
                                   output, (int)capacity - 1, NULL, NULL);
    if (!count || (size_t)count >= capacity) return -1;
    output[count] = 0;
    return count;
}

static std::unique_ptr<wchar_t[]> executable_path()
{
    constexpr DWORD capacity = 32768;
    std::unique_ptr<wchar_t[]> path(new (std::nothrow) wchar_t[capacity]);
    if (!path) {
        errno = ENOMEM;
        return nullptr;
    }
    DWORD size = GetModuleFileNameW(nullptr, path.get(), capacity);
    if (!size || size >= capacity) {
        errno = ENAMETOOLONG;
        return nullptr;
    }
    return path;
}

int HG_GetExecutablePath(char *buffer, uint32_t *size)
{
    if (!size) {
        errno = EINVAL;
        return -1;
    }
    auto path = executable_path();
    if (!path) return -1;
    int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path.get(), -1, nullptr, 0, nullptr, nullptr);
    if (!bytes) {
        errno = EINVAL;
        return -1;
    }
    if (!buffer || *size < static_cast<uint32_t>(bytes)) {
        *size = bytes;
        return -1;
    }
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path.get(), -1,
                               buffer, bytes, nullptr, nullptr) == bytes ? 0 : -1;
}

void HG_RestartProcess()
{
    auto path = executable_path();
    if (!path) return;
    // The Windows CRT joins argv with spaces. Supply the original quoted UTF-16
    // command as one string so a reset preserves every argument boundary.
    const wchar_t *arguments[] = {GetCommandLineW(), nullptr};
    _wexecv(path.get(), arguments);
}

int HG_SetEnv(const char *name, const char *value, int overwrite)
{
    if (!name || !*name || !value) {
        errno = EINVAL;
        return -1;
    }
    if (!overwrite && std::getenv(name)) return 0;
    auto key = wide(name), text = wide(value);
    if (!key || !text) return -1;
    if (int error = _wputenv_s(key.get(), text.get())) {
        errno = error;
        return -1;
    }
    return 0;
}

int HG_UnsetEnv(const char *name) { return HG_SetEnv(name, "", 1); }
#else
int HG_ShowMessage(const char *title, const char *message)
{
    CFStringRef heading = CFStringCreateWithCString(NULL, title, kCFStringEncodingUTF8);
    CFStringRef body = CFStringCreateWithCString(NULL, message, kCFStringEncodingUTF8);
    if (!heading || !body) {
        if (heading) CFRelease(heading);
        if (body) CFRelease(body);
        return -1;
    }
    SInt32 error = CFUserNotificationDisplayAlert(0, kCFUserNotificationNoteAlertLevel,
        NULL, NULL, NULL, heading, body, CFSTR("OK"), NULL, NULL, NULL);
    CFRelease(heading);
    CFRelease(body);
    return error ? -1 : 0;
}
#endif
