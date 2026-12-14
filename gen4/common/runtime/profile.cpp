#include "runtime.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace {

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

fs::path project_directory(const char *executable)
{
    auto directory = environment_path("GEN4_PROJECT_DIR");
    if (!directory.empty()) return directory;
    // A directly opened native binary can inherit an unrelated working directory.
    // Only accept the root that owns this build tree.
    directory = fs::canonical(fs::u8path(executable)).parent_path();
    while (directory.has_relative_path()) {
        if (directory.filename() == "build") {
            auto root = directory.parent_path();
            if (fs::is_directory(root / "gen4") && fs::is_regular_file(root / "run_cmd"))
                return root;
        }
        directory = directory.parent_path();
    }
    throw std::runtime_error("cannot locate the checkout that owns the executable");
}

std::string utf8(const fs::path &path)
{
    auto value = path.u8string();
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

void import_legacy(const fs::path &project, const std::string &game, const fs::path &directory)
{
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
        if (!project.empty()) {
            std::vector<fs::path> legacy = {
                project / "games/.data" / game, project / "data" / game,
                project / "local-runtime" / game, project / "gen4" / game / "local-runtime",
                project / ".gen4" / game / "local-runtime",
            };
            if (game == "platinum") legacy.push_back(project / "platinum-silicon/local-runtime");
            for (auto name : {save_name, firmware_name}) {
                auto destination = directory / name;
                if (path_exists(destination)) continue;
                for (const auto &previous : legacy) {
                    auto source = previous / name;
                    if (!fs::is_regular_file(source)) continue;
                    fs::copy_file(source, staging / name);
                    publish(staging / name, destination);
                    break;
                }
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

} // namespace

const char *Gen4_DefaultCartridge(const char *game, const char *executable)
{
    static std::string filename;
    try {
        const auto output = fs::canonical(fs::u8path(executable)).parent_path().parent_path();
        auto runtime = environment_path("GEN4_RUNTIME_DIR");
        const std::string title(game);
        const auto name = title == "platinum" ? "pokeplatinum.us.nds" : title + "-source-cartridge.nds";
        auto cartridge = output / "generated/cartridge" / name;
        if (!runtime.empty() && fs::is_regular_file(runtime / "source-cartridge.nds")) {
            cartridge = runtime / "source-cartridge.nds";
        } else if (fs::is_regular_file(output / "obj/cartridge" / name)) {
            cartridge = output / "obj/cartridge" / name;
        } else if (!fs::is_regular_file(cartridge)) {
            cartridge = project_directory(executable) / "profile" / title / "source-cartridge.nds";
        }
        if (!fs::is_regular_file(cartridge) || !fs::file_size(cartridge)) {
            std::fprintf(stderr, "No cartridge found. Run ./build.sh --game %s first.\n", game);
            return nullptr;
        }
        filename = utf8(cartridge);
        return filename.c_str();
    } catch (const std::exception &error) {
        std::fprintf(stderr, "Could not locate the %s cartridge: %s\n", game, error.what());
        return nullptr;
    }
}

int Gen4_ResolveProfile(const char *game, const char *prefix, const char *executable, Gen4Profile *profile)
{
    static std::string save_path, firmware_path;
    try {
        auto save = environment_path(std::string(prefix) + "_SAVE");
        auto firmware = environment_path(std::string(prefix) + "_FIRMWARE");
        if (save.empty() || firmware.empty()) {
            auto directory = environment_path("GEN4_RUNTIME_DIR");
            if (directory.empty()) {
                auto project = project_directory(executable);
                directory = project / "profile" / game;
                fs::create_directories(directory);
                import_legacy(project, game, directory);
            } else {
                fs::create_directories(directory);
            }
            if (save.empty()) save = directory / save_name;
            if (firmware.empty()) firmware = directory / firmware_name;
        }
        save_path = utf8(save);
        firmware_path = utf8(firmware);
        *profile = {save_path.c_str(), firmware_path.c_str()};
        return 1;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "Could not prepare the %s player profile: %s\n", game, error.what());
        return 0;
    }
}
