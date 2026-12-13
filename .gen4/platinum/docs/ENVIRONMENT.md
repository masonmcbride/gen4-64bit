# Environment settings

`./build.sh` uses Apple Silicon macOS, Xcode with Metal tools, Homebrew LLVM 23, CMake 3.30 or newer, Ninja and Git. It uses uv to provision the Python version in `.python-version` under `build/game/bootstrap`.

`./build.sh --compile-game` uses `PLATINUM_DS_BUILD` to locate the matching US Revision 1 DS build. The Apple Silicon build defaults to `build` inside the shared `PLATINUM_SOURCE` checkout. `PLATINUM_SOURCE` defaults to the repository's `upstream/pokeplatinum` and must match the clean commit in the root `.gen4/build/sources.lock.json`.

`HEARTGOLD_SILICON_SOURCE` defaults to `.gen4/heartgold` in this repository. The
game build reads the shared port sources and applies its adaptations in the
selected build directory.

The repository's `./run_cmd --game platinum` looks for the following files
and honors `GEN4_RUNTIME_DIR` and existing runtime directories.

| Setting | Default |
| --- | --- |
| `PLATINUM_CARTRIDGE` | `games/.data/platinum/source-cartridge.nds` |
| `PLATINUM_SAVE` | `games/.data/platinum/source-cartridge.nds.sav` |
| `PLATINUM_FIRMWARE` | `games/.data/platinum/firmware.bin` |

The default save is `source-cartridge.nds.sav`, a 512 KiB cartridge save. A blank save contains `0xff` in every byte. `./run_cmd --debug` launches the same executable under LLDB. Use `./build.sh --verbose` for live build output. Both entry points accept `--help-env`.
