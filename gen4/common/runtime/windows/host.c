/* Native Win32 implementation of the Silicon ports' ntr_host.h contract.
 * Reference: HeartGold Silicon hardware_drivers/os/os.c at 07ab315b.
 * SPDX-License-Identifier: MIT */
#define WIN32_LEAN_AND_MEAN
#include "file.h"
#include <ntr_process.h>
#include <stdint.h>
#include <errno.h>
#include <limits.h>
#include <ntr_host.h>
#include <process.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

/* DS offsets are 32-bit. Use high pages for guest memory so a truncated
 * native pointer can never look like a valid offset, even on low Win32 heaps. */
int Gen4_AllocateGuestMemory(void **result, size_t alignment, size_t size)
{
    SYSTEM_INFO info;
    GetSystemInfo(&info);
    *result = NULL;
    if (!size || !alignment || info.dwAllocationGranularity % alignment)
        return EINVAL;

    void *pages = VirtualAlloc(NULL, size, MEM_COMMIT | MEM_RESERVE | MEM_TOP_DOWN, PAGE_READWRITE);
    if (!pages) return ENOMEM;
    if ((uintptr_t)pages <= UINT32_MAX) {
        VirtualFree(pages, 0, MEM_RELEASE);
        return ENOMEM;
    }
    *result = pages;
    return 0;
}

void Gen4_ReleaseGuestMemory(void *pages)
{
    if (!VirtualFree(pages, 0, MEM_RELEASE)) abort();
}

struct HG_Thread {
  HANDLE worker;
  unsigned id;
  int (*entry)(void *);
  void *arg;
  int status;
};
struct HG_Mutex {
  CRITICAL_SECTION value;
};
/* A condition and unsigned count preserve the full uint32 token range. */
struct HG_Semaphore {
  CRITICAL_SECTION lock;
  CONDITION_VARIABLE ready;
  uint32_t count;
};
typedef struct HG_Timer HG_Timer;
struct HG_Timer {
  HG_TimerID id;
  HG_Timer *next;
  HANDLE worker;
  unsigned thread_id;
  CRITICAL_SECTION lock;
  CONDITION_VARIABLE changed;
  uint32_t interval;
  uint32_t (*callback)(uint32_t, void *);
  void *arg;
  int cancelled, self_removed;
};

static void checked(BOOL ok) {
  if (!ok) {
    fprintf(stderr, "Win32 host error %lu\n", GetLastError());
    abort();
  }
}
static INIT_ONCE clock_once = INIT_ONCE_STATIC_INIT;
static uint64_t clock_origin, clock_frequency;
static BOOL CALLBACK start_clock(PINIT_ONCE once, PVOID arg, PVOID *context) {
  (void)once;
  (void)arg;
  (void)context;
  LARGE_INTEGER frequency, now;
  checked(QueryPerformanceFrequency(&frequency));
  checked(QueryPerformanceCounter(&now));
  clock_frequency = (uint64_t)frequency.QuadPart;
  clock_origin = (uint64_t)now.QuadPart;
  return TRUE;
}
static uint64_t monotonic_ns(void) {
  checked(InitOnceExecuteOnce(&clock_once, start_clock, NULL, NULL));
  LARGE_INTEGER now;
  checked(QueryPerformanceCounter(&now));
  uint64_t ticks = (uint64_t)now.QuadPart - clock_origin;
  return ticks / clock_frequency * 1000000000ull +
         ticks % clock_frequency * 1000000000ull / clock_frequency;
}
int HG_StartupTracing(void) {
  const char *s = getenv("HEARTGOLD_STARTUP_TRACE");
  return s && !strcmp(s, "1");
}
void HG_StartupMark(const char *stage) {
  if (!HG_StartupTracing())
    return;
  uint64_t elapsed = monotonic_ns();
  if (!strcmp(stage, "main")) {
    // Correlate Windows QPC stages with the launching shell's wall clock.
    FILETIME time;
    GetSystemTimePreciseAsFileTime(&time);
    uint64_t ticks = ((uint64_t)time.dwHighDateTime << 32) | time.dwLowDateTime;
    uint64_t origin = (ticks - 116444736000000000ull) * 100 - elapsed;
    fprintf(stderr, "HG_STARTUP_CLOCK unix_ns=%llu\n", (unsigned long long)origin);
  }
  fprintf(stderr, "HG_STARTUP stage=%s ns=%llu\n", stage, (unsigned long long)elapsed);
}
void HG_StartupPresented(double seconds) {
  if (HG_StartupTracing() && seconds > 0)
    fprintf(stderr,
            "HG_STARTUP stage=first_present ns=%llu presented_ns=%llu\n",
            (unsigned long long)monotonic_ns(),
            (unsigned long long)(seconds * 1e9));
}
uint64_t HG_GetTicks64(void) { return monotonic_ns() / 1000000; }
void HG_Delay(uint32_t ms) { Sleep(ms); }

static unsigned __stdcall run_thread(void *arg) {
  HG_Thread *t = arg;
  t->status = t->entry(t->arg);
  return 0;
}
HG_Thread *HG_CreateThread(int (*entry)(void *), const char *name, void *arg) {
  (void)name;
  if (!entry) {
    errno = EINVAL;
    return NULL;
  }
  HG_Thread *t = calloc(1, sizeof(*t));
  if (!t)
    return NULL;
  t->entry = entry;
  t->arg = arg;
  t->worker = (HANDLE)_beginthreadex(NULL, 0, run_thread, t, 0, &t->id);
  if (!t->worker) {
    free(t);
    return NULL;
  }
  return t;
}
HG_ThreadID HG_GetThreadID(HG_Thread *t) {
  return t ? t->id : GetCurrentThreadId();
}
void HG_WaitThread(HG_Thread *t, int *status) {
  if (!t)
    return;
  checked(WaitForSingleObject(t->worker, INFINITE) == WAIT_OBJECT_0);
  if (status)
    *status = t->status;
  CloseHandle(t->worker);
  free(t);
}
HG_Mutex *HG_CreateMutex(void) {
  HG_Mutex *m = malloc(sizeof(*m));
  if (m)
    InitializeCriticalSection(&m->value);
  return m;
}
int HG_LockMutex(HG_Mutex *m) {
  EnterCriticalSection(&m->value);
  return 0;
}
int HG_UnlockMutex(HG_Mutex *m) {
  LeaveCriticalSection(&m->value);
  return 0;
}
int HG_TryLockMutex(HG_Mutex *m) {
  return TryEnterCriticalSection(&m->value) ? 0 : 1;
}
void HG_DestroyMutex(HG_Mutex *m) {
  if (m) {
    DeleteCriticalSection(&m->value);
    free(m);
  }
}
HG_Semaphore *HG_CreateSemaphore(uint32_t value) {
  HG_Semaphore *s = calloc(1, sizeof(*s));
  if (s) {
    InitializeCriticalSection(&s->lock);
    InitializeConditionVariable(&s->ready);
    s->count = value;
  }
  return s;
}
int HG_SemPost(HG_Semaphore *s) {
  EnterCriticalSection(&s->lock);
  int rc = s->count == UINT32_MAX ? -1 : 0;
  if (!rc) {
    ++s->count;
    WakeConditionVariable(&s->ready);
  }
  LeaveCriticalSection(&s->lock);
  return rc;
}
static int wait_until(CONDITION_VARIABLE *cv, CRITICAL_SECTION *lock,
                      uint64_t deadline) {
  uint64_t now = monotonic_ns();
  if (now >= deadline)
    return 1;
  uint64_t ms = (deadline - now + 999999) / 1000000;
  DWORD timeout = (DWORD)(ms >= INFINITE ? INFINITE - 1 : ms);
  if (SleepConditionVariableCS(cv, lock, timeout))
    return 0;
  return GetLastError() == ERROR_TIMEOUT ? 1 : -1;
}
int HG_SemWaitTimeout(HG_Semaphore *s, uint32_t ms) {
  uint64_t deadline = monotonic_ns() + (uint64_t)ms * 1000000;
  EnterCriticalSection(&s->lock);
  int rc = 0;
  while (!s->count && !rc) {
    if (ms == UINT32_MAX)
      rc = SleepConditionVariableCS(&s->ready, &s->lock, INFINITE) ? 0 : -1;
    else {
      rc = wait_until(&s->ready, &s->lock, deadline);
      if (rc == 1 && monotonic_ns() < deadline)
        rc = 0;
    }
  }
  if (s->count) {
    --s->count;
    rc = 0;
  }
  LeaveCriticalSection(&s->lock);
  return rc;
}
int HG_SemWait(HG_Semaphore *s) { return HG_SemWaitTimeout(s, UINT32_MAX); }
void HG_DestroySemaphore(HG_Semaphore *s) {
  if (s) {
    DeleteCriticalSection(&s->lock);
    free(s);
  }
}

static SRWLOCK timers_lock = SRWLOCK_INIT;
static HG_Timer *timers;
static HG_TimerID next_timer_id;
static HG_Timer **find_timer(HG_TimerID id) {
  HG_Timer **p = &timers;
  while (*p && (*p)->id != id)
    p = &(*p)->next;
  return p;
}
static void destroy_timer(HG_Timer *t) {
  DeleteCriticalSection(&t->lock);
  CloseHandle(t->worker);
  free(t);
}
static unsigned __stdcall run_timer(void *arg) {
  HG_Timer *t = arg;
  EnterCriticalSection(&t->lock);
  while (!t->cancelled && t->interval) {
    uint64_t deadline = monotonic_ns() + (uint64_t)t->interval * 1000000;
    while (!t->cancelled && monotonic_ns() < deadline)
      checked(wait_until(&t->changed, &t->lock, deadline) >= 0);
    if (t->cancelled)
      break;
    uint32_t interval = t->interval;
    LeaveCriticalSection(&t->lock);
    uint32_t next = t->callback(interval, t->arg);
    EnterCriticalSection(&t->lock);
    t->interval = next;
  }
  LeaveCriticalSection(&t->lock);
  AcquireSRWLockExclusive(&timers_lock);
  HG_Timer **p = find_timer(t->id);
  int dispose = t->self_removed;
  if (*p) {
    *p = t->next;
    dispose = 1;
  }
  ReleaseSRWLockExclusive(&timers_lock);
  if (dispose)
    destroy_timer(t);
  return 0;
}
HG_TimerID HG_AddTimer(uint32_t interval,
                       uint32_t (*callback)(uint32_t, void *), void *arg) {
  if (!callback) {
    errno = EINVAL;
    return 0;
  }
  HG_Timer *t = calloc(1, sizeof(*t));
  if (!t)
    return 0;
  InitializeCriticalSection(&t->lock);
  InitializeConditionVariable(&t->changed);
  t->interval = interval ? interval : 1;
  t->callback = callback;
  t->arg = arg;
  AcquireSRWLockExclusive(&timers_lock);
  HG_TimerID id = ++next_timer_id;
  if (!id)
    abort();
  t->id = id;
  t->next = timers;
  timers = t;
  /* Publish the handle and ID before a callback can remove its own timer. */
  t->worker = (HANDLE)_beginthreadex(NULL, 0, run_timer, t, CREATE_SUSPENDED,
                                     &t->thread_id);
  int failed = !t->worker;
  if (failed)
    timers = t->next;
  if (!failed)
    checked(ResumeThread(t->worker) != (DWORD)-1);
  ReleaseSRWLockExclusive(&timers_lock);
  if (failed) {
    destroy_timer(t);
    return 0;
  }
  return id;
}
int HG_RemoveTimer(HG_TimerID id) {
  AcquireSRWLockExclusive(&timers_lock);
  HG_Timer **p = find_timer(id), *t = *p;
  if (!t) {
    ReleaseSRWLockExclusive(&timers_lock);
    return 0;
  }
  *p = t->next;
  EnterCriticalSection(&t->lock);
  t->cancelled = 1;
  int self = GetCurrentThreadId() == t->thread_id;
  if (self)
    t->self_removed = 1;
  WakeConditionVariable(&t->changed);
  LeaveCriticalSection(&t->lock);
  ReleaseSRWLockExclusive(&timers_lock);
  if (!self) {
    checked(WaitForSingleObject(t->worker, INFINITE) == WAIT_OBJECT_0);
    destroy_timer(t);
  }
  return 1;
}
static wchar_t *wide(const char *s) {
  if (!s)
    return NULL;
  int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, -1, NULL, 0);
  if (!n)
    return NULL;
  wchar_t *v = malloc((size_t)n * sizeof(*v));
  if (v && !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, -1, v, n)) {
    free(v);
    return NULL;
  }
  return v;
}
int HG_ShowMessage(const char *title, const char *message) {
  wchar_t *a = wide(title), *b = wide(message);
  int rc =
      a && b && MessageBoxW(NULL, b, a, MB_OK | MB_ICONINFORMATION) ? 0 : -1;
  free(a);
  free(b);
  return rc;
}


int HG_GetExecutablePath(char *buffer, uint32_t *size) {
  if (!size) {
    errno = EINVAL;
    return -1;
  }
  wchar_t *path = malloc(32768 * sizeof(*path));
  if (!path)
    return -1;
  DWORD count = GetModuleFileNameW(NULL, path, 32768);
  if (!count || count >= 32768) {
    free(path);
    errno = ENAMETOOLONG;
    return -1;
  }
  int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, -1, NULL,
                                  0, NULL, NULL);
  if (!bytes) {
    free(path);
    errno = EINVAL;
    return -1;
  }
  if (!buffer || *size < (uint32_t)bytes) {
    *size = (uint32_t)bytes;
    free(path);
    return -1;
  }
  int ok = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, -1, buffer,
                               bytes, NULL, NULL);
  free(path);
  return ok ? 0 : -1;
}
int HG_ExecV(const char *path, char *const arguments[]) {
  if (!arguments) {
    errno = EINVAL;
    return -1;
  }
  wchar_t *name = HG_WindowsPath(path);
  if (!name)
    return -1;
  size_t count = 0;
  while (arguments[count])
    ++count;
  if (count > SIZE_MAX / sizeof(wchar_t *) - 1) {
    free(name);
    errno = EOVERFLOW;
    return -1;
  }
  wchar_t **values = calloc(count + 1, sizeof(*values));
  if (!values) {
    free(name);
    return -1;
  }
  size_t i = 0;
  for (; i < count; ++i)
    if (!(values[i] = HG_WindowsPath(arguments[i])))
      break;
  if (i == count)
    _wexecv(name, (const wchar_t *const *)values);
  int saved = errno;
  for (size_t j = 0; j < i; ++j)
    free(values[j]);
  free(values);
  free(name);
  errno = saved;
  return -1;
}
int HG_SetEnv(const char *name, const char *value, int overwrite) {
  if (!name || !value || !*name) {
    errno = EINVAL;
    return -1;
  }
  if (!overwrite && getenv(name))
    return 0;
  wchar_t *a = HG_WindowsPath(name), *b = HG_WindowsPath(value);
  int rc = a && b ? _wputenv_s(a, b) : EINVAL;
  free(a);
  free(b);
  if (rc) {
    errno = rc;
    return -1;
  }
  return 0;
}
int HG_UnsetEnv(const char *name) { return HG_SetEnv(name, "", 1); }

/* Win32 I/O for the unchanged Silicon backup mutation/verification algorithms.
 * Reference: HeartGold Silicon hardware_drivers/cartridge/backup.c, 07ab315b.
 * SPDX-License-Identifier: MIT */

static SRWLOCK lock = SRWLOCK_INIT;
static HANDLE descriptor = INVALID_HANDLE_VALUE;
static uint32_t capacity;
static unsigned char *contents;

int HG_BackupOpen(const char *path, uint32_t size) {
  AcquireSRWLockExclusive(&lock);
  int ok = 0, created = 0;
  HANDLE fd = INVALID_HANDLE_VALUE;
  wchar_t *name = NULL;
  if (descriptor != INVALID_HANDLE_VALUE || !path || !*path || !size) {
    errno = EINVAL;
    goto done;
  }
  name = HG_WindowsPath(path);
  if (!name)
    goto done;
  fd = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, NULL,
                   CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
  if (fd != INVALID_HANDLE_VALUE)
    created = 1;
  else if (GetLastError() == ERROR_FILE_EXISTS ||
           GetLastError() == ERROR_ALREADY_EXISTS)
    fd = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, NULL,
                     OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
  if (fd == INVALID_HANDLE_VALUE) {
    HG_WindowsFileError();
    goto done;
  }
  LARGE_INTEGER length;
  if (GetFileType(fd) != FILE_TYPE_DISK || !GetFileSizeEx(fd, &length)) {
    errno = EINVAL;
    goto done;
  }
  if (created) {
    unsigned char blank[4096];
    memset(blank, 0xff, sizeof blank);
    for (uint32_t offset = 0; offset < size;) {
      uint32_t n = size - offset < sizeof blank ? size - offset : sizeof blank;
      if (!HG_WindowsTransfer(fd, offset, blank, n, 1))
        goto done;
      offset += n;
    }
    if (!FlushFileBuffers(fd)) {
      HG_WindowsFileError();
      goto done;
    }
  } else if (length.QuadPart != size) {
    errno = EINVAL;
    goto done;
  }
  // The SDK reads the flash image in small transfers. A bulk snapshot keeps
  // those reads local, particularly when the save lives on a WSL share.
  contents = malloc(size);
  if (contents) {
    if (created)
      memset(contents, 0xff, size);
    else if (!HG_WindowsTransfer(fd, 0, contents, size, 0)) {
      free(contents);
      contents = NULL;
    }
  }
  descriptor = fd;
  capacity = size;
  ok = 1;
done:
  if (!ok && fd != INVALID_HANDLE_VALUE) {
    int saved = errno;
    CloseHandle(fd);
    if (created)
      DeleteFileW(name);
    errno = saved;
  }
  free(name);
  ReleaseSRWLockExclusive(&lock);
  return ok;
}
int HG_BackupSync(void) {
  AcquireSRWLockExclusive(&lock);
  int ok = descriptor != INVALID_HANDLE_VALUE && FlushFileBuffers(descriptor);
  ReleaseSRWLockExclusive(&lock);
  return ok;
}
void HG_BackupClose(void) {
  AcquireSRWLockExclusive(&lock);
  if (descriptor != INVALID_HANDLE_VALUE)
    CloseHandle(descriptor);
  descriptor = INVALID_HANDLE_VALUE;
  capacity = 0;
  free(contents);
  contents = NULL;
  ReleaseSRWLockExclusive(&lock);
}
uint32_t HG_BackupSize(void) {
  AcquireSRWLockShared(&lock);
  uint32_t result = capacity;
  ReleaseSRWLockShared(&lock);
  return result;
}

static int valid(uint32_t offset, const void *data, uint32_t length) {
  if (descriptor == INVALID_HANDLE_VALUE || offset > capacity ||
      length > capacity - offset || (length && !data) ||
      length > UINTPTR_MAX - (uintptr_t)data) {
    errno = EINVAL;
    return 0;
  }
  return 1;
}

int HG_BackupRead(uint32_t offset, void *data, uint32_t length) {
  AcquireSRWLockExclusive(&lock);
  int ok = valid(offset, data, length);
  if (ok && length) {
    if (contents)
      memcpy(data, contents + offset, length);
    else
      ok = HG_WindowsTransfer(descriptor, offset, data, length, 0);
  }
  ReleaseSRWLockExclusive(&lock);
  return ok;
}

/* Write commands replace a page (the device's erase/write operation). Program
 * commands can only clear bits. Erasing restores all bits to one. */
static int modify(uint32_t offset, const void *data, uint32_t length,
                  int mode) {
  AcquireSRWLockExclusive(&lock);
  unsigned char bytes[4096];
  int ok = valid(offset, mode == 2 ? bytes : data, mode == 2 ? 0 : length);
  if (offset > capacity || length > capacity - offset)
    ok = 0;
  const unsigned char *input = data;
  while (ok && length) {
    uint32_t n = length < sizeof bytes ? length : sizeof bytes;
    if (mode == 2)
      memset(bytes, 0xff, n);
    else if (mode == 1) {
      ok = HG_WindowsTransfer(descriptor, offset, bytes, n, 0);
      for (uint32_t i = 0; i < n && ok; ++i)
        bytes[i] &= input[i];
    } else
      memcpy(bytes, input, n);
    if (ok)
      ok = HG_WindowsTransfer(descriptor, offset, bytes, n, 1);
    if (ok && contents)
      memcpy(contents + offset, bytes, n);
    offset += n;
    length -= n;
    if (input)
      input += n;
  }
  if (ok)
    ok = FlushFileBuffers(descriptor) != 0;
  if (!ok && contents) {
    // A failed partial write can leave the snapshot stale.
    free(contents);
    contents = NULL;
  }
  ReleaseSRWLockExclusive(&lock);
  return ok;
}

int HG_BackupWrite(uint32_t offset, const void *data, uint32_t length,
                   int program) {
  return modify(offset, data, length, program ? 1 : 0);
}
int HG_BackupErase(uint32_t offset, uint32_t length) {
  return modify(offset, NULL, length, 2);
}

int HG_BackupVerify(uint32_t offset, const void *data, uint32_t length) {
  AcquireSRWLockExclusive(&lock);
  int ok = valid(offset, data, length);
  unsigned char bytes[4096];
  const unsigned char *expected = data;
  while (ok && length) {
    uint32_t n = length < sizeof bytes ? length : sizeof bytes;
    ok = HG_WindowsTransfer(descriptor, offset, bytes, n, 0);
    if (ok && memcmp(bytes, expected, n)) {
      errno = EIO;
      ok = 0;
    }
    offset += n;
    expected += n;
    length -= n;
  }
  ReleaseSRWLockExclusive(&lock);
  return ok;
}
