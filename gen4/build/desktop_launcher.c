#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#include "launcher_config.h"

static int report_error(const wchar_t *message)
{
    MessageBoxW(NULL, message, game_title, MB_OK | MB_ICONERROR);
    return 1;
}

static int enter_launcher_directory(wchar_t *path, DWORD capacity)
{
    DWORD size = GetModuleFileNameW(NULL, path, capacity);
    if (!size || size >= capacity) return 0;
    wchar_t *separator = wcsrchr(path, L'\\');
    if (!separator) return 0;
    *separator = 0;
    return SetCurrentDirectoryW(path);
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR arguments, int show)
{
    (void)instance;
    (void)previous;
    (void)show;
    static wchar_t root[32768], executable[32768], command[32768];
    if (!enter_launcher_directory(root, ARRAYSIZE(root)))
        return report_error(L"Could not open the game folder.");
    // Keep saves alongside the games folder, independent of the launcher's name or working directory.
    DWORD root_size = GetFullPathNameW(L"..", ARRAYSIZE(root), root, NULL);
    if (!root_size || root_size >= ARRAYSIZE(root) || !SetEnvironmentVariableW(L"GEN4_PROJECT_DIR", root))
        return report_error(L"Could not locate the player profile folder.");
    DWORD executable_size = GetFullPathNameW(game_executable, ARRAYSIZE(executable), executable, NULL);
    if (!executable_size || executable_size >= ARRAYSIZE(executable))
        return report_error(L"Could not locate the native game.");

    int size = swprintf(command, ARRAYSIZE(command), L"\"%ls\" %ls", executable, arguments);
    if (size < 0 || (size_t)size >= ARRAYSIZE(command))
        return report_error(L"The game command line is too long.");

    STARTUPINFOW startup = {.cb = sizeof(startup)};
    PROCESS_INFORMATION process;
    if (!CreateProcessW(executable, command, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, root, &startup, &process))
        return report_error(L"Could not start the game. Keep the runtime folder next to the launcher.");
    CloseHandle(process.hThread);
    DWORD result = 1;
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &result);
    CloseHandle(process.hProcess);
    if (result) return report_error(L"The game stopped. Check the game files and Vulkan graphics driver.");
    return 0;
}
