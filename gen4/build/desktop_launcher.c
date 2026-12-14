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

static int root_directory(wchar_t *path, DWORD capacity)
{
    DWORD size = GetModuleFileNameW(NULL, path, capacity);
    if (!size || size >= capacity) return 0;
    wchar_t *separator = wcsrchr(path, L'\\');
    if (!separator) return 0;
    *separator = 0;
    separator = wcsrchr(path, L'\\');
    if (!separator) return 0;
    *separator = 0;
    return 1;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR arguments, int show)
{
    (void)instance;
    (void)previous;
    (void)show;
    static wchar_t root[32768], executable[32768], command[32768];
    if (!root_directory(root, ARRAYSIZE(root)) || !SetCurrentDirectoryW(root))
        return report_error(L"Could not open the project folder.");
    if (!SetEnvironmentVariableW(L"GEN4_PROJECT_DIR", root))
        return report_error(L"Could not set the project folder for this launch.");
    DWORD executable_size = GetFullPathNameW(game_executable, ARRAYSIZE(executable), executable, NULL);
    if (!executable_size || executable_size >= ARRAYSIZE(executable))
        return report_error(L"Could not locate the native game.");

    for (unsigned i = 0; i < ARRAYSIZE(game_environment); ++i) {
        if (GetEnvironmentVariableW(game_environment[i][0], NULL, 0)) continue;
        if (!SetEnvironmentVariableW(game_environment[i][0], game_environment[i][1]))
            return report_error(L"Could not set the game environment.");
    }

    int size = swprintf(command, ARRAYSIZE(command), L"\"%ls\" %ls", executable, arguments);
    if (size < 0 || (size_t)size >= ARRAYSIZE(command))
        return report_error(L"The game command line is too long.");

    STARTUPINFOW startup = {.cb = sizeof(startup)};
    PROCESS_INFORMATION process;
    if (!CreateProcessW(executable, command, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, root, &startup, &process))
        return report_error(L"Could not start the native game. Rebuild it with build.sh.");
    CloseHandle(process.hThread);
    DWORD result = 1;
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &result);
    CloseHandle(process.hProcess);
    if (result) return report_error(L"The game stopped. Run it with run_cmd for diagnostics.");
    return 0;
}
