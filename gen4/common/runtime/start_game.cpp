/* Shared native launcher. NitroMain remains in the original engine.
 * SPDX-License-Identifier: MIT */
#include "arm7.h"
#include "../audio/native_audio.h"
#include "desktop.h"
#include "nvram.h"
#include "wireless/native_network.h"
#include <ntr_host.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <mach-o/dyld.h>
#include <unistd.h>
#endif

extern "C" {
void NitroMain(void);
void SIM_pxiInit(void);
int SIM_procPxiThread(void *);
int SIM_procPxi7to9Thread(void *);
int HG_BackupSync(void);
extern volatile unsigned short s_reg_PAD_KEYINPUT;
#ifdef GEN4_GAME_OVERLAYS
int HG_PrepareGameOverlays(void);
#endif
}

namespace fs = std::filesystem;

namespace {

#ifdef GEN4_PLATINUM
constexpr auto game = "platinum";
constexpr auto prefix = "PLATINUM";
constexpr auto cartridge_name = "platinum-source-cartridge.nds";
constexpr auto reset_key = "PLATINUM_RESET_PARAMETER";
#else
#ifndef GEN4_GAME_NAME
#define GEN4_GAME_NAME "heartgold"
#endif
constexpr auto game = GEN4_GAME_NAME;
constexpr auto prefix = "HEARTGOLD";
constexpr auto cartridge_name = GEN4_GAME_NAME "-source-cartridge.nds";
#endif

char executable[4096];
#ifndef _WIN32
char **launch_arguments;
constexpr auto HG_GetExecutablePath = _NSGetExecutablePath;
#ifdef GEN4_PLATINUM
constexpr auto HG_SetEnv = setenv;
constexpr auto HG_UnsetEnv = unsetenv;
#endif
#endif

constexpr auto save_name = "source-cartridge.nds.sav";
constexpr auto firmware_name = "firmware.bin";

fs::path environment_path(const std::string &name)
{
#ifdef _WIN32
    std::wstring key(name.begin(), name.end());
    const wchar_t *value = _wgetenv(key.c_str());
#else
    const char *value = std::getenv(name.c_str());
#endif
    return value ? fs::path(value) : fs::path();
}

fs::path project_directory()
{
    auto directory = environment_path("GEN4_PROJECT_DIR");
    if (!directory.empty()) return directory;
    // Finder and a directly opened binary can inherit an unrelated working directory.
    // Only accept the checkout that owns this app bundle or build tree.
    directory = fs::canonical(fs::u8path(executable)).parent_path();
    while (directory.has_relative_path()) {
        if (directory.filename() == "build" || directory.filename() == "games") {
            auto root = directory.parent_path();
            if (fs::is_directory(root / "gen4") && fs::is_regular_file(root / "run_cmd"))
                return root;
        }
        directory = directory.parent_path();
    }
    return {};
}

std::string utf8(const fs::path &path)
{
    const auto value = path.u8string();
    return std::string(value.begin(), value.end());
}

bool path_exists(const fs::path &path)
{
    return fs::exists(fs::symlink_status(path));
}

void publish(const fs::path &staged, const fs::path &destination)
{
#ifdef _WIN32
    if (MoveFileW(staged.c_str(), destination.c_str())) return;
    auto status = GetLastError();
    std::error_code error(status, std::system_category());
#else
    std::error_code error;
    fs::create_hard_link(staged, destination, error);
#endif
    if (error && error != std::errc::file_exists && !path_exists(destination))
        throw fs::filesystem_error("publish profile file", staged, destination, error);
}

using Directories = std::vector<fs::path>;

// The first entry owns all new files. Older locations are read-only inputs.
// An explicit runtime directory is isolated even when an old save exists.
Directories runtime_directories()
{
    auto runtime = environment_path("GEN4_RUNTIME_DIR");
    if (!runtime.empty()) return {runtime};
    auto root = project_directory();
    if (root.empty()) return {};
    Directories paths = {root / "profile" / game, root / "games/.data" / game, root / "data" / game,
                         root / "local-runtime" / game, root / "gen4" / game / "local-runtime",
                         root / ".gen4" / game / "local-runtime"};
#ifdef GEN4_PLATINUM
    paths.push_back(root / "platinum-silicon/local-runtime");
#endif
    return paths;
}

fs::path find_input(const Directories &paths, const char *name)
{
    for (const auto &directory : paths)
        if (fs::exists(directory / name)) return directory / name;
    return paths.empty() ? fs::path() : paths.front() / name;
}

void import_legacy(const Directories &paths)
{
    const auto &directory = paths.front();
    // Keep this after save deletion so starting over cannot restore the old save.
    auto marker = directory / "initialized";
    if (path_exists(marker)) return;
    auto old_marker = directory / ".initialized";
    if (path_exists(old_marker)) {
        // A previous launch already imported the save, even if the player later reset it.
        std::error_code error;
        if (fs::is_directory(fs::symlink_status(old_marker)))
            fs::rename(old_marker, marker, error);
        if (!path_exists(marker)) fs::create_directory(marker);
        return;
    }

#ifdef _WIN32
    auto pid = GetCurrentProcessId();
#else
    auto pid = getpid();
#endif
    auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    auto staging = directory / ("import-" + std::to_string(pid) + "-" + std::to_string(stamp));
    if (!fs::create_directory(staging)) throw std::runtime_error("could not create profile staging directory");
    try {
        for (auto name : {save_name, firmware_name}) {
            auto destination = directory / name;
            if (path_exists(destination)) continue;
            for (size_t i = 1; i < paths.size(); ++i) {
                auto source = paths[i] / name;
                if (!fs::is_regular_file(source)) continue;
                fs::copy_file(source, staging / name);
                publish(staging / name, destination);
                break;
            }
        }
        fs::create_directory(marker);
    } catch (...) {
        std::error_code ignored;
        fs::remove_all(staging, ignored);
        throw;
    }
    fs::remove_all(staging);
}

#ifndef GEN4_PLATINUM
void default_setting(const char *key, const fs::path &value)
{
#ifdef _WIN32
    std::wstring name(key, key + std::strlen(key));
    if (!_wgetenv(name.c_str()) && _wputenv_s(name.c_str(), value.c_str()))
#else
    if (setenv(key, value.c_str(), 0))
#endif
        throw std::runtime_error(std::string("could not set ") + key);
}
#endif

fs::path built_cartridge(const Directories &paths)
{
    if (paths.size() == 1 && fs::is_regular_file(paths.front() / "source-cartridge.nds"))
        return paths.front() / "source-cartridge.nds";
    const auto output = fs::canonical(fs::u8path(executable)).parent_path().parent_path();
#ifndef _WIN32
    if (output.filename() == "Contents")
        return output / "Resources" / cartridge_name;
#endif
    for (auto directory : {"obj/cartridge", "generated/cartridge"})
        if (fs::is_regular_file(output / directory / cartridge_name)) return output / directory / cartridge_name;
    return find_input(paths, "source-cartridge.nds");
}

struct Profile {
    std::string save, firmware;
};

Profile resolve_profile(const Directories &paths)
{
    auto save = environment_path(std::string(prefix) + "_SAVE");
    auto firmware = environment_path(std::string(prefix) + "_FIRMWARE");
    if (save.empty() || firmware.empty()) {
        if (paths.empty()) throw std::runtime_error("cannot locate the checkout that owns the executable");
        const auto &directory = paths.front();
        fs::create_directories(directory);
        if (paths.size() > 1) import_legacy(paths);
        if (save.empty()) save = directory / save_name;
        if (firmware.empty()) firmware = directory / firmware_name;
    }
    return {utf8(save), utf8(firmware)};
}

std::string resolve_cartridge(const Directories &paths, const char *argument)
{
    auto path = argument && *argument ? fs::u8path(argument) : environment_path(std::string(prefix) + "_CARTRIDGE");
    if (path.empty()) path = built_cartridge(paths);
#ifndef GEN4_PLATINUM
    if (!paths.empty()) {
        default_setting("HEARTGOLD_FAST_TRANSITIONS", "1");
        default_setting("HEARTGOLD_LOCAL_AUTH_CONFIG", find_input(paths, "casesignal-plaza-auth.json"));
        auto station = find_input(paths, "distributions/beacons");
        if (fs::is_directory(station)) default_setting("HEARTGOLD_RADIO_STATION", station);
    }
#endif
    if (!fs::is_regular_file(path) || !fs::file_size(path))
        throw std::runtime_error(std::string("No cartridge found. Run ./build.sh --game ") + game + " first.");
    return utf8(path);
}

bool initialize_runtime()
{
    HG_SoundInitialize();
    HG_StartupMark("sound_ready");
    s_reg_PAD_KEYINPUT = 0x03FF;
    *(vu16 *)HW_BUTTON_XY_BUF = 0x2C00;

    if (!HG_RuntimeInitialize(HG_SoundRenderPCM)) return false;
    HG_StartupMark("desktop_ready");

#ifdef HG_ORIGINAL_ARM7_WIRELESS
    HG_InitializeArm7Wireless();
#endif

    if (!HG_CreateThread(SIM_procPxiThread, "PXI ARM7", nullptr)
        || !HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", nullptr)) return false;
#ifndef GEN4_PLATINUM
    /* Hardware inputs are active-low. Verify the SDK reset combination. */
    if (PAD_Read() != 0 || PAD_DetectFold()) return false;
    s_reg_PAD_KEYINPUT &= (u16)~0x030C;
    if ((PAD_Read() & 0x030C) != 0x030C) return false;
    s_reg_PAD_KEYINPUT = 0x03FF;
    if (PAD_Read() != 0) return false;
#endif
    return true;
}

// Construct each guard only after its corresponding device opens. Cartridge,
// backup and firmware then close in reverse order on every exit path.
template<void (*Close)()> struct OpenDevice {
    ~OpenDevice() { Close(); }
};

int play(const char *argument)
{
    const auto paths = runtime_directories();
    auto cartridge = resolve_cartridge(paths, argument);
    if (!HG_CartridgeInitialize(cartridge.c_str(), (void *)HW_ROM_HEADER_BUF)) {
        perror(cartridge.c_str());
        return 2;
    }
    OpenDevice<HG_CartridgeShutdown> rom;
    auto profile = resolve_profile(paths);
    if (!HG_BackupOpen(profile.save.c_str(), 512 * 1024)) {
        perror(profile.save.c_str());
        return 2;
    }
    OpenDevice<HG_BackupClose> backup;
    fprintf(stderr, "%s save: %s\n", game, profile.save.c_str());
    HG_StartupMark("cartridge_save_ready");
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
#ifdef GEN4_PLATINUM
    const char *reset = getenv(reset_key);
    *(vu32 *)HW_RESET_PARAMETER_BUF = reset && !strcmp(reset, "1");
    HG_UnsetEnv(reset_key);
#endif
    SIM_pxiInit();
    HG_NativeWirelessInitialize();
    if (!HG_NVRAM_Initialize(profile.firmware.c_str())) {
        perror(profile.firmware.c_str());
        return 2;
    }
    OpenDevice<HG_NVRAM_Shutdown> firmware;
    if (!initialize_runtime()) {
        fputs("Native runtime startup failed\n", stderr);
        return 2;
    }
    HG_StartupMark("nitro_main");
    NitroMain();
    CARD_WaitRomAsync();
    CARD_WaitBackupAsync();
    return 0;
}

} // namespace

extern "C" [[noreturn]] void HG_NativeResetCartridge(u32 parameter)
{
#ifdef GEN4_PLATINUM
    /* Preserve the reason for a clean or error reset across exec. */
    if (parameter > 1 || HG_SetEnv(reset_key, parameter ? "1" : "0", 1)) {
#else
    if (parameter != 0) {
#endif
        fprintf(stderr, "Unsupported native reset parameter: 0x%08x\n", parameter);
        abort();
    }
    CARD_WaitRomAsync();
    CARD_WaitBackupAsync();
    if (!HG_BackupSync()) {
        perror("Native reset: save synchronization");
        abort();
    }
    HG_BackupClose();
    fflush(nullptr);
#ifdef _WIN32
    HG_RestartProcess();
#else
    execv(executable, launch_arguments);
#endif
    perror("Native reset");
    abort();
}

int main(int argc, char **argv)
{
    HG_StartupMark("main");
    uint32_t size = sizeof(executable);
    if (HG_GetExecutablePath(executable, &size) != 0) {
        fputs("Cannot resolve native executable path\n", stderr);
        return 2;
    }
    if (argc == 2 && !strcmp(argv[1], "--check-profile")) {
        try {
            auto profile = resolve_profile(runtime_directories());
            puts(profile.save.c_str());
            puts(profile.firmware.c_str());
            return 0;
        } catch (const std::exception &error) {
            fprintf(stderr, "Could not prepare the %s player profile: %s\n", game, error.what());
            return 1;
        }
    }
#ifndef _WIN32
    launch_arguments = argv;
#endif
#ifdef GEN4_GAME_OVERLAYS
    if (!HG_PrepareGameOverlays()) {
        perror("native overlay registration");
        return 1;
    }
#endif
    HG_StartupMark("bindings_ready");
    if (argc == 2 && !strcmp(argv[1], "--check-startup")) {
        puts("Native startup check: resident images and every binding verified");
        return 0;
    }
#ifdef GEN4_PLATINUM
    if (argc != 1) return 2;
#endif
    try {
        return play(argc > 1 ? argv[1] : nullptr);
    } catch (const std::exception &error) {
        fprintf(stderr, "Could not start %s: %s\n", game, error.what());
        return 2;
    }
}
