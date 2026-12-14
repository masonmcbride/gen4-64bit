# gen4-64bit

Native HeartGold and Platinum builds using the original game engines and the
shared libntr fork.

Fresh checkouts fetch libntr from the fork's `main` branch at the exact
revision in the [source lock](gen4/build/sources.lock.json). When updating
the SDK, publish that commit on the fork before sharing the updated lock.
The root repository excludes `upstream/`.

## Apple Silicon

Install `uv`, CMake, Ninja, Homebrew LLVM 23.1.6, libpng, and Xcode with the
Metal tools.
To build Platinum’s matching DS cartridge, also install GCC 14, the
`arm-none-eabi` tools, `wget`, Wine, and Rosetta. Set `WINE` to the Wine
executable if it lives outside `PATH`, or set `PLATINUM_DS_BUILD` to an existing
matching US Revision 1 DS build.

```sh
./build.sh
./run_cmd heartgold
./run_cmd platinum
```

`./build.sh` selects `macos-arm64` on Apple Silicon and builds both games.
Double-click `games/HeartGold.app` or `games/Platinum.app` in Finder. Both
launchers use the same save and firmware paths as `run_cmd`.
The build checks native startup. Use `./build.sh --tests` to run the full
development suites. HeartGold's archive regressions use the original local
cards and captured beacons in `profile/test-fixtures/heartgold/distributions/`.
[Fixture filenames](#test-fixtures)

Put local HeartGold Mystery Gift broadcasts in `profile/heartgold/distributions/`.
`--gift arceus`, `--gift raikou-shinsegae`, and
`--gift raikou-cgv` select the corresponding broadcasts. Metal uses 4×
rendering by default. `HEARTGOLD_LIGHTING=raytraced` enables optional lighting
on supported hardware. [Environment settings](#environment-settings)

## Windows x86-64

Build once from x86-64 WSL with Windows executable interop enabled.
Use a filesystem that supports symbolic links. With `uv` installed, run
`./build.sh --bootstrap` to download the pinned compiler and DS tools
for Ubuntu 22.04 x86-64, then build both titles. Later builds use `./build.sh`.
The host also needs Git, a C/C++ compiler, Make, Ninja, pkg-config and libpng
development headers. The Windows games require Windows audio and a
Vulkan-capable graphics driver.

Open `games/HeartGold.exe` or `games/Platinum.exe` in Explorer, or run
`./run_cmd heartgold` or `./run_cmd platinum` in WSL. The Windows binaries
have also been tested under Wine on Apple Silicon. Physical Ryzen and NVIDIA
systems, Windows ARM64, Linux gameplay and SoulSilver remain unverified.

## Build and runtime options

Run `./build.sh --game platinum` to build one title. Use
`./run_cmd --game platinum` for terminal diagnostics or custom runtime files.
Use Z/X for A/B, Enter for Start, and the arrow keys for the D-pad.
Set `GEN4_RUNTIME_DIR` or the per-game `CARTRIDGE`, `SAVE`, and `FIRMWARE`
variables with a `HEARTGOLD_` or `PLATINUM_` prefix.

## Saves and firmware

The build supplies the cartridge. Finder, Windows Explorer, and `run_cmd`
use `profile/heartgold/` or `profile/platinum/` in this checkout. The game
creates firmware and a blank save on first launch when needed.

The first launch also looks for an existing `source-cartridge.nds.sav` and
`firmware.bin` in the checkout's previous runtime folders and copies them into
your profile when those files are absent there. Git ignores `profile/`, so
each checkout keeps its saves across pulls and rebuilds. To start over, close
the game, move or delete only
`source-cartridge.nds.sav` from your profile, and launch again. Leave
the `initialized/` directory in place so the game remembers that migration
has already happened. Run `./run_cmd heartgold --check-profile` to print
the resolved paths and perform any first-run migration without playing.

## Development and tests

| Command | Scope |
| --- | --- |
| `./build.sh --setup-only` | Fetch missing checkouts and validate the lock |
| `./build.sh --tests` | Build both games, check startup and run regressions |
| `./build.sh --metrics` | Print the repository inventory and fail if any size or sharing target is missed |
| `./test.sh --goal` | Check the inventory and the full regression reports for both platforms |
| `./test.sh` | Rebuild changed checks and run both configured macOS suites |
| `./test.sh --game heartgold --match "guest32|overlay"` | Run a CTest name filter |
| `./run_cmd platinum --check-startup` | Validate native image registration without opening a save or window |

The runner prints failures with diagnostics, the slowest checks and the log
path. Each macOS build writes `logs/tests/ctest.log` and `logs/tests/tests.xml`
under `build/<target>/<game>/<configuration>/`. Metal checks require GPU
access. Network tests use local sockets. The profile tests use synthetic
saves. Pass `--jobs N` to limit macOS test parallelism.

Windows `./build.sh --tests` runs the original source, guest32, SDK, host,
and game checks, including Vulkan rendering. Each suite writes a JUnit XML
file under `logs/`. To run cross-built programs under Wine, set
`GEN4_WINDOWS_WINE` to the Wine executable and `WINEPREFIX` to a prefix
whose Z drive points to `/`. The results record the runtime used.

For a deeper Platinum check, compare native string routines with the original
ARM9 code after a release build. This optional test needs Unicorn and
`arm-none-eabi-readelf`.

```sh
UV_CACHE_DIR="$PWD/build/uv" uv run --managed-python --python 3.12.12 --with unicorn \
  --script gen4/tests/run.py --ds upstream/pokeplatinum build/reference-ds/platinum-build \
  --native build/macos-arm64/platinum/release/obj/test_platinum_charcode \
  --output build/checked-ds.json
```

### Test fixtures

Archive probes skip when the local archive is absent and fail when a supplied
archive is incomplete. Keep these pairs under
`profile/test-fixtures/heartgold/distributions/`.

- `arceus-tru-2009-hgss.pcd` and `beacons/`
- `raikou-shinsegae-2010.pcd` and `beacons-raikou-shinsegae/`
- `raikou-cgv-2010.pcd` and `beacons-raikou-cgv/`

Each capture contains `00.bin` through `08.bin` and `09-title.bin`.

## Source layout

All game build rules live in this repository. The [source lock](gen4/build/sources.lock.json)
pins three independent checkouts under `upstream/`. The two original game
trees stay clean. The SDK checkout stays on `main` and accepts local changes
and commits descended from the locked revision.

| Location | Responsibility |
| --- | --- |
| [gen4/build](gen4/build) | Target selection, checkout validation, Windows build stages and launchers |
| [gen4/common](gen4/common) | Shared CMake rules, Guest32, native runtime, Metal and Vulkan |
| [gen4/heartgold](gen4/heartgold) | HeartGold CMake project, image compilation and ABI contracts |
| [gen4/platinum](gen4/platinum) | Platinum CMake project, original image compilation and wireless integration |
| [gen4/tests](gen4/tests) | Shared test runner, regression checks and game-specific fixtures |
| `upstream/pokeheartgold` and `upstream/pokeplatinum` | Original game sources and data |
| `upstream/libntr` | Nitro SDK headers and implementations, including portable memory, card, filesystem and OS services |

Each game builds from its own `CMakeLists.txt`. Each port keeps cartridge
inputs and generators in `assets/`, image assembly and linking in `overlays/`,
and connection code in `wireless/`. HeartGold also has its own compiler,
Guest32 runtime, audio, graphics and OS integration.

Under [gen4/common](gen4/common), `compiler/` contains the source generators
and assembly reader. `overlays/` owns linking, loading and validation.
`cartridge/`, `graphics/`, `audio/`, `wireless/`, `firmware/` and `runtime/`
contain the implementations used by both games. Platform-specific files
live under the subsystem that uses them.

Both games use the Guest32 compiler
and lowering rules in [gen4/common/guest32](gen4/common/guest32) to connect
32-bit DS addresses to native code. Each port owns its image layout and
source adaptations. The target checks inspect Ninja's build graph for
references to the other port.

Platinum still needs the pinned original `upstream/pokeheartgold` checkout.
It supplies matching SDK and Wi-Fi sources, assembly data and the fixed-point
constant generator. The shared assembly reader and SDK generators live in
[gen4/common/compiler](gen4/common/compiler). You can build Platinum without
`gen4/heartgold/` or a previous HeartGold build.

Git ignores `build/`, `games/`, `profile/` and `upstream/`. Build products
and generated source adaptations go in `build/`. Edit `gen4/` for changes
to the ports, including the CMake rules for both games.

### Checking the cleanup goal

Run `./test.sh --goal` after full release tests on macOS arm64 and Windows
x86-64. It requires all 124 baseline cases and four port independence checks. Missing,
stale, skipped or failed tests fail the check. Each report records a SHA-256
digest of the input paths and contents at test start. A filtered run can replace
a full report, so rerun the complete suite on that target before checking.

The inventory uses all tracked files still on disk and nonignored additions.
Every file counts toward the limit of 50. The 12,000-line budget includes
tests, build scripts, shaders, templates and source emitted from JSON and
gzip catalogues. Documentation, Git configuration, reference data and
original dependency checkouts do not count as source lines. Patches,
symlinks and unclassified binaries fail the check.

The 66% target uses production lines as its denominator. The build and launch scripts,
`gen4/build/` and `gen4/common/` provide a directory-based estimate of
shared code, excluding title-specific SDK adaptations. The goal check verifies
that every native source in the common directory appears in each game's
release compilation databases. Review script and header use separately. A passing inventory alone cannot show
that both games exercise an implementation or that coverage is unchanged.

Both builds compile the original engine images. Keep SDK adaptation input
and output checksums together. Changes to guest layouts must preserve 32-bit
offsets, native pointer widths, overlay ownership and initialization order.
The linker audits bindings before installation. Windows stage results are
local to `build/matrix.json`.

## Environment settings

Use `./run_cmd platinum --debug` on macOS to start LLDB. Set
`CTEST_PARALLEL_LEVEL` to control test concurrency. `HEARTGOLD_TRACE_BUILD=1`
records build diagnostics. `HEARTGOLD_AUDIO_RENDERER=original` selects
the original mixer at build time. The default is `enhanced`.
`GEN4_WINDOWS_TOOLCHAIN` and `GEN4_LLVM_ROOT` select existing WSL tools.

### HeartGold graphics and diagnostics

| Variable | Values / default | Effect |
| --- | --- | --- |
| HEARTGOLD_RENDER_SCALE | Integer 1–16. default 4 | Internal rendering scale. |
| HEARTGOLD_GRAPHICS_BACKEND | metal (default), tinygrad | Graphics backend. |
| HEARTGOLD_LIGHTING | original (default), raytraced | Lighting mode. raytraced requires supported hardware and render scale >= 2. |
| HEARTGOLD_LIGHTING_SAMPLES | Integer 1–64. default 4 | Samples for raytraced lighting. |
| HEARTGOLD_SHADOW_SAMPLES | Integer 1–64. default 32 | Samples for raytraced shadows. |
| HEARTGOLD_SHADOW_ANGLE | Number 0–15. default 3 | Light emitter half-angle in degrees. 0 gives hard shadows. |
| HEARTGOLD_FAST_TRANSITIONS | 1 (launcher default), 0 | Shorten supported fades/wipes, or retain original durations. |
| HEARTGOLD_STARTUP_TRACE | 1 enables. otherwise off | Log startup stage timestamps and first Metal presentation. |
| HEARTGOLD_CAPTURE_DIR | Existing directory. unset by default | Capture audio.wav and periodic frame images. |
| HEARTGOLD_TINYGRAD_DEBUG | Integer. default 0 | Tinygrad diagnostics. |
| HEARTGOLD_TINYGRAD_PYTHON_LIBRARY | Shared-library path | Override the managed CPython 3.12 library used by Tinygrad. |
| HEARTGOLD_TINYGRAD_SITE_PACKAGES | Directory | Override build/tinygrad/venv/lib/python3.12/site-packages. |

Lighting and shadow sample settings apply when raytraced lighting is selected.
The Tinygrad overrides apply when the Tinygrad backend is selected. A direct
binary launch retains original transition durations unless FAST_TRANSITIONS=1
is explicitly set. run_cmd supplies that default.

### HeartGold wireless and Plaza

| Variable | Default / accepted values | Effect |
| --- | --- | --- |
| HEARTGOLD_CARTRIDGE | Source-built cartridge | Cartridge image path. |
| HEARTGOLD_SAVE | `source-cartridge.nds.sav` in the player profile | Save file path. |
| HEARTGOLD_FIRMWARE | `firmware.bin` in the player profile | Firmware path. |
| HEARTGOLD_RADIO_STATION | `profile/heartgold/distributions/beacons` if present | Broadcast station directory. An empty value disables virtual wireless. |
| HEARTGOLD_WFC_BACKEND | Unset (original routing), local, wiimmfi | Nintendo WFC network routing. --plaza selects local. |
| HEARTGOLD_LOCAL_AUTH_CONFIG | `profile/heartgold/casesignal-plaza-auth.json` | Local Plaza authentication configuration. |
| HEARTGOLD_CASESIGNAL | 1 enables. otherwise off | CaseSignal Plaza demo integration. |
| HEARTGOLD_NO_BROWSER | Unset by default. any set value suppresses opening | Disable automatic browser opening. Even a value of 0 counts as set. |
| CASESIGNAL_ROOT | ~/w/cs/fun/casesignal | CaseSignal project used by --plaza. |
| CASESIGNAL_MODEL | qwen3:4b | Local model used by the CaseSignal launcher. |

`--gift arceus`, `--gift raikou-shinsegae`, and `--gift raikou-cgv` explicitly
select their station and override HEARTGOLD_RADIO_STATION for that launch.
