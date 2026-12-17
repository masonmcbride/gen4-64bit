/* SPDX-License-Identifier: MIT
 * Desktop x64 ABI used by the two ports. Only on the include path for
 * builds without Windows SDK headers. GEN4_IMPORT also names the DLL used
 * to generate the corresponding import library. */
#pragma once
#if !defined(_WIN64) || !defined(_M_X64)
#error This interface requires the Windows x64 ABI
#endif
#include <stddef.h>
#include <stdint.h>
#include <wchar.h>
#define WINAPI __stdcall
#define CALLBACK WINAPI
#ifdef __cplusplus
#define GEN4_IMPORT(dll, ret, name, ...) extern "C" __declspec(dllimport) ret WINAPI name(__VA_ARGS__)
#else
#define GEN4_IMPORT(dll, ret, name, ...) __declspec(dllimport) ret WINAPI name(__VA_ARGS__)
#endif

typedef int BOOL;
typedef unsigned int UINT, UINT32;
typedef unsigned char BYTE, *PUCHAR;
typedef unsigned short WORD;
typedef long LONG, HRESULT;
typedef unsigned long DWORD, ULONG;
typedef uintptr_t DWORD_PTR, WPARAM;
typedef intptr_t LPARAM, LRESULT;
typedef wchar_t *PWSTR;
typedef const wchar_t *LPCWSTR;
typedef void *HANDLE, *HINSTANCE, *HMODULE, *HWND, *HDC, *HFONT, *HBITMAP, *HGDIOBJ;
typedef intptr_t (WINAPI *FARPROC)(void);
typedef struct { DWORD a; WORD b, c; BYTE d[8]; } GUID;
typedef struct { DWORD dwLowDateTime, dwHighDateTime; } FILETIME;
typedef struct { int64_t QuadPart; } LARGE_INTEGER;
typedef struct { uintptr_t state; } SRWLOCK, CONDITION_VARIABLE;
typedef struct { DWORD arch, page; void *min, *max; uintptr_t mask; DWORD count, type, dwAllocationGranularity; WORD level, revision; } SYSTEM_INFO;
typedef struct { DWORD cb; void *reserved[3]; DWORD settings[8]; WORD show, bytes; void *extra, *input, *output, *error; } STARTUPINFOW;
typedef struct { HANDLE hProcess, hThread; DWORD pid, tid; } PROCESS_INFORMATION;
typedef struct { DWORD attributes; FILETIME times[3]; DWORD dwVolumeSerialNumber, high, low, links, nFileIndexHigh, nFileIndexLow; } BY_HANDLE_FILE_INFORMATION;
typedef struct { DWORD FileAttributes, tag; } FILE_ATTRIBUTE_TAG_INFO;
typedef struct { BYTE DeleteFile; } FILE_DISPOSITION_INFO;
typedef struct { uintptr_t status, bytes; uint64_t offset; HANDLE hEvent; } OVERLAPPED;
#ifndef TRUE
#define TRUE 1
#define FALSE 0
#endif
#define FAILED(hr) ((HRESULT)(hr) < 0)
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
#define ARRAYSIZE(arr) (sizeof(arr) / sizeof((arr)[0]))
#define INFINITE 0xffffffffUL
#define INVALID_HANDLE_VALUE ((HANDLE)(intptr_t)-1)
#define INVALID_FILE_ATTRIBUTES 0xffffffffUL
#define SRWLOCK_INIT {0}
#define CONDITION_VARIABLE_INIT {0}
#define GENERIC_READ 0x80000000u
#define GENERIC_WRITE 0x40000000u
enum {
    MAX_PATH = 260, WM_KEYDOWN = 256, WM_KEYUP = 257, VK_TAB = 9, VK_RETURN = 13,
    VK_LEFT = 37, VK_UP = 38, VK_RIGHT = 39, VK_DOWN = 40,
    WAIT_OBJECT_0 = 0, WAIT_TIMEOUT = 258, ERROR_SUCCESS = 0, ERROR_FILE_NOT_FOUND = 2,
    ERROR_PATH_NOT_FOUND = 3, ERROR_ACCESS_DENIED = 5, ERROR_SHARING_VIOLATION = 32,
    ERROR_LOCK_VIOLATION = 33, ERROR_FILE_EXISTS = 80, ERROR_DISK_FULL = 112,
    ERROR_ALREADY_EXISTS = 183, ERROR_IO_PENDING = 997, CP_UTF8 = 65001,
    MB_ERR_INVALID_CHARS = 8, WC_ERR_INVALID_CHARS = 128, EVENT_MODIFY_STATE = 2,
    CREATE_NO_WINDOW = 0x08000000, LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800,
    GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 4, GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT = 2,
    PAGE_READONLY = 2, PAGE_READWRITE = 4, MEM_COMMIT = 0x1000, MEM_RESERVE = 0x2000,
    MEM_TOP_DOWN = 0x100000, MEM_RELEASE = 0x8000, HANDLE_FLAG_INHERIT = 1,
    CREATE_NEW = 1, OPEN_EXISTING = 3, FILE_SHARE_READ = 1, FILE_SHARE_WRITE = 2,
    FILE_SHARE_DELETE = 4, DELETE = 0x10000, FILE_READ_ATTRIBUTES = 128, FILE_BEGIN = 0,
    FILE_FLAG_OPEN_REPARSE_POINT = 0x200000, FILE_ATTRIBUTE_NORMAL = 128, FILE_MAP_READ = 4,
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400, FILE_ATTRIBUTE_DIRECTORY = 16, FILE_TYPE_DISK = 1,
    FileAttributeTagInfo = 9, FileDispositionInfo = 4, NormalizationC = 1,
    MB_OK = 0, MB_ICONERROR = 16, MB_ICONINFORMATION = 64, SW_SHOWNORMAL = 1
};
GEN4_IMPORT(kernel32, DWORD, GetLastError, void);
GEN4_IMPORT(kernel32, HANDLE, GetCurrentProcess, void);
GEN4_IMPORT(kernel32, DWORD, GetCurrentProcessId, void);
GEN4_IMPORT(kernel32, DWORD, GetCurrentThreadId, void);
GEN4_IMPORT(kernel32, DWORD, GetThreadId, HANDLE);
GEN4_IMPORT(kernel32, void, GetSystemInfo, SYSTEM_INFO *);
GEN4_IMPORT(kernel32, void, GetSystemTimePreciseAsFileTime, FILETIME *);
GEN4_IMPORT(kernel32, DWORD, GetTickCount, void);
GEN4_IMPORT(kernel32, uint64_t, GetTickCount64, void);
GEN4_IMPORT(kernel32, void, Sleep, DWORD);
GEN4_IMPORT(kernel32, HANDLE, CreateEventW, void *, BOOL, BOOL, LPCWSTR);
GEN4_IMPORT(kernel32, HANDLE, OpenEventW, DWORD, BOOL, LPCWSTR);
GEN4_IMPORT(kernel32, HANDLE, OpenEventA, DWORD, BOOL, const char *);
GEN4_IMPORT(kernel32, BOOL, SetEvent, HANDLE);
GEN4_IMPORT(kernel32, DWORD, WaitForSingleObject, HANDLE, DWORD);
GEN4_IMPORT(kernel32, BOOL, CloseHandle, HANDLE);
GEN4_IMPORT(kernel32, BOOL, SetHandleInformation, HANDLE, DWORD, DWORD);
GEN4_IMPORT(kernel32, void, AcquireSRWLockExclusive, SRWLOCK *);
GEN4_IMPORT(kernel32, void, ReleaseSRWLockExclusive, SRWLOCK *);
GEN4_IMPORT(kernel32, BOOL, SleepConditionVariableSRW, CONDITION_VARIABLE *, SRWLOCK *, DWORD, ULONG);
GEN4_IMPORT(kernel32, void, WakeAllConditionVariable, CONDITION_VARIABLE *);
GEN4_IMPORT(kernel32, void *, VirtualAlloc, void *, size_t, DWORD, DWORD);
GEN4_IMPORT(kernel32, BOOL, VirtualFree, void *, size_t, DWORD);
GEN4_IMPORT(kernel32, BOOL, FlushInstructionCache, HANDLE, const void *, size_t);
GEN4_IMPORT(kernel32, HMODULE, LoadLibraryExW, LPCWSTR, HANDLE, DWORD);
GEN4_IMPORT(kernel32, HMODULE, LoadLibraryA, const char *);
GEN4_IMPORT(kernel32, BOOL, FreeLibrary, HMODULE);
GEN4_IMPORT(kernel32, FARPROC, GetProcAddress, HMODULE, const char *);
GEN4_IMPORT(kernel32, HMODULE, GetModuleHandleW, LPCWSTR);
GEN4_IMPORT(kernel32, BOOL, GetModuleHandleExW, DWORD, LPCWSTR, HMODULE *);
GEN4_IMPORT(kernel32, DWORD, GetModuleFileNameW, HMODULE, PWSTR, DWORD);
GEN4_IMPORT(kernel32, PWSTR, GetCommandLineW, void);
GEN4_IMPORT(kernel32, DWORD, GetFullPathNameW, LPCWSTR, DWORD, PWSTR, PWSTR *);
GEN4_IMPORT(kernel32, BOOL, SetCurrentDirectoryW, LPCWSTR);
GEN4_IMPORT(kernel32, BOOL, SetEnvironmentVariableW, LPCWSTR, LPCWSTR);
GEN4_IMPORT(kernel32, BOOL, CreateProcessW, LPCWSTR, PWSTR, void *, void *, BOOL, DWORD, void *, LPCWSTR, STARTUPINFOW *, PROCESS_INFORMATION *);
GEN4_IMPORT(kernel32, BOOL, GetExitCodeProcess, HANDLE, DWORD *);
GEN4_IMPORT(kernel32, int, MultiByteToWideChar, UINT, DWORD, const char *, int, PWSTR, int);
GEN4_IMPORT(kernel32, int, WideCharToMultiByte, UINT, DWORD, LPCWSTR, int, char *, int, const char *, BOOL *);
GEN4_IMPORT(kernel32, HANDLE, CreateFileW, LPCWSTR, DWORD, DWORD, void *, DWORD, DWORD, HANDLE);
GEN4_IMPORT(kernel32, HANDLE, CreateFileA, const char *, DWORD, DWORD, void *, DWORD, DWORD, HANDLE);
GEN4_IMPORT(kernel32, BOOL, DeleteFileA, const char *);
GEN4_IMPORT(kernel32, DWORD, GetFileAttributesA, const char *);
GEN4_IMPORT(kernel32, UINT, GetTempFileNameA, const char *, const char *, UINT, char *);
GEN4_IMPORT(kernel32, HANDLE, ReOpenFile, HANDLE, DWORD, DWORD, DWORD);
GEN4_IMPORT(kernel32, HANDLE, CreateFileMappingW, HANDLE, void *, DWORD, DWORD, DWORD, LPCWSTR);
GEN4_IMPORT(kernel32, void *, MapViewOfFile, HANDLE, DWORD, DWORD, DWORD, size_t);
GEN4_IMPORT(kernel32, BOOL, UnmapViewOfFile, const void *);
GEN4_IMPORT(kernel32, BOOL, GetFileInformationByHandle, HANDLE, BY_HANDLE_FILE_INFORMATION *);
GEN4_IMPORT(kernel32, BOOL, GetFileInformationByHandleEx, HANDLE, int, void *, DWORD);
GEN4_IMPORT(kernel32, BOOL, SetFileInformationByHandle, HANDLE, int, void *, DWORD);
GEN4_IMPORT(kernel32, DWORD, GetFileType, HANDLE);
GEN4_IMPORT(kernel32, BOOL, GetFileSizeEx, HANDLE, LARGE_INTEGER *);
GEN4_IMPORT(kernel32, BOOL, SetFilePointerEx, HANDLE, LARGE_INTEGER, LARGE_INTEGER *, DWORD);
GEN4_IMPORT(kernel32, BOOL, FlushFileBuffers, HANDLE);
GEN4_IMPORT(kernel32, BOOL, MoveFileW, LPCWSTR, LPCWSTR);
GEN4_IMPORT(kernel32, BOOL, ReadFile, HANDLE, void *, DWORD, DWORD *, OVERLAPPED *);
GEN4_IMPORT(kernel32, BOOL, WriteFile, HANDLE, const void *, DWORD, DWORD *, OVERLAPPED *);
GEN4_IMPORT(kernel32, BOOL, CancelIoEx, HANDLE, OVERLAPPED *);
GEN4_IMPORT(normaliz, int, NormalizeString, int, LPCWSTR, int, PWSTR, int);
GEN4_IMPORT(user32, int, MessageBoxW, HWND, LPCWSTR, LPCWSTR, UINT);
GEN4_IMPORT(user32, BOOL, EnumThreadWindows, DWORD, BOOL (CALLBACK *)(HWND, LPARAM), LPARAM);
GEN4_IMPORT(user32, int, GetClassNameW, HWND, PWSTR, int);
GEN4_IMPORT(user32, BOOL, PostMessageW, HWND, UINT, WPARAM, LPARAM);

/* PE32+ fields used by the overlay reader. */
typedef struct { WORD e_magic; BYTE reserved[58]; LONG e_lfanew; } IMAGE_DOS_HEADER;
typedef struct { WORD machine, NumberOfSections; DWORD reserved[3]; WORD SizeOfOptionalHeader, Characteristics; } IMAGE_FILE_HEADER;
typedef struct {
    WORD Magic;
    BYTE layout[54];
    DWORD SizeOfImage;
    BYTE loader[48];
    DWORD NumberOfRvaAndSizes;
    struct { DWORD rva, Size; } DataDirectory[16];
} IMAGE_OPTIONAL_HEADER64;
typedef struct { DWORD Signature; IMAGE_FILE_HEADER FileHeader; IMAGE_OPTIONAL_HEADER64 OptionalHeader; } IMAGE_NT_HEADERS64;
typedef struct { BYTE Name[8]; struct { DWORD VirtualSize; } Misc; DWORD VirtualAddress, raw[5], Characteristics; } IMAGE_SECTION_HEADER;
#define IMAGE_FIRST_SECTION(h) ((const IMAGE_SECTION_HEADER *)((const BYTE *)&(h)->OptionalHeader + (h)->FileHeader.SizeOfOptionalHeader))
#define IMAGE_DOS_SIGNATURE 0x5a4d
#define IMAGE_NT_SIGNATURE 0x4550
#define IMAGE_NT_OPTIONAL_HDR64_MAGIC 0x20b
#define IMAGE_FILE_DLL 0x2000
#define IMAGE_DIRECTORY_ENTRY_TLS 9
#define IMAGE_SCN_MEM_WRITE 0x80000000u
