# gen4-64bit

Native HeartGold and Platinum builds using the original game engines and the
shared libntr fork. Windows x86-64 uses Vulkan and Windows audio.

## Build and play

With `uv` installed, run `./build.sh` in WSL to build both games. Use
`./build.sh --bootstrap` on a fresh WSL installation to provision the pinned
compiler and DS build tools. The Python version is pinned in `.python-version`.

Open `games/HeartGold.exe` or `games/Platinum.exe` in Windows Explorer. The
launchers use the source-built cartridges. New saves and firmware go under
`games/.data/`. Existing saves are discovered in their original locations.
Use Z/X for A/B, Enter for Start, and the arrow keys for the D-pad.

Run `./build.sh --game platinum` to build one title. Use
`./run_cmd --game platinum` for terminal diagnostics or custom runtime files.
Set `GEN4_RUNTIME_DIR` or the per-game `CARTRIDGE`, `SAVE`, and `FIRMWARE`
variables with a `HEARTGOLD_` or `PLATINUM_` prefix. Set `PLATINUM_DS_BUILD`
to use an existing matching DS build.

## Apple Silicon

Install `uv`, the Xcode Metal tools, and the required Homebrew build
dependencies. Platinum also needs the upstream Nintendo DS toolchain or a
matching DS build on the Mac. [Platinum build instructions](.gen4/platinum/docs/BUILD.md)

```sh
./build.sh --target macos-arm64
./run_cmd --game heartgold --target macos-arm64
```

Copy `games/.data/heartgold/` separately to the same location in the Mac checkout
to keep your save and Mystery Gift broadcasts. The launcher can create local
firmware on first run. `--gift arceus`, `--gift raikou-shinsegae`, and
`--gift raikou-cgv` select the corresponding broadcasts. Metal uses 4× rendering
by default. `HEARTGOLD_LIGHTING=raytraced` enables optional lighting on supported
hardware. [HeartGold environment settings](.gen4/heartgold/docs/ENVIRONMENT.md)

The migrated macOS builds still need an end-to-end Apple Silicon test.

## Layout

- `games/` contains the launchers and local save data.
- `build/` contains generated files, toolchains, and logs.
- `upstream/` contains the independent pinned Git checkouts.

Git ignores those three folders. The port code, build scripts, tests, and
[dependency pins](.gen4/build/sources.lock.json) live under `.gen4/`.
The Silicon repositories are historical references. This workspace builds
and runs independently of them.
See the [build matrix](.gen4/build/matrix.json) for target verification.
