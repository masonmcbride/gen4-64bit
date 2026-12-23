# Build and runtime reference

[Quick start](../README.md)

## macOS

Run `./build.sh` inside the checkout. Apple’s Command Line Tools include
Git, the macOS SDK and the linker. If macOS prompts you to install
them when you first use Git, accept the prompt. Full Xcode and Homebrew are
optional. The system Metal runtime compiles the embedded shaders.

The first build downloads uv, Python, CMake, Ninja and Clang/LLVM 23 into
`build/tools/`. The [source lock](../gen4/build/sources.lock.json) pins the
Apple silicon wheels and conda-forge archives. The build verifies their SHA-256
hashes and extracts the needed files directly. Subsequent builds reuse them.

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

### HeartGold EV training on macOS

After building HeartGold, run this from the repo root with Python 3.10 or later.

```sh
python3 gen4/training/train.py --macho-brace --fly --move 2
```

Continue your save, give Raikou the Macho Brace, put it first, and keep a
Pokémon that knows Fly in the party. This example uses Aura Sphere in move
slot 2. Omit `--move 2` for automatic move selection. Stand on foot and
release the controls to begin. A button press or touchscreen tap stops the
routine. **Save in game yourself** to keep the results. The trainer never
saves or changes party order. A normal `./run_cmd heartgold` launch leaves it off.

To train Impish Pineco, put a fully trained Staryu first and exactly one
Impish Pineco or Forretress elsewhere in the party. Staryu earns EVs too
until it reaches the cap. Give Pineco the Exp. Share or leave its item slot
empty and keep the Exp. Share in the Bag.

```sh
python3 gen4/training/train.py --pineco
```

This preset equips the Exp. Share if needed, checks Pineco's EVs after
each battle and aims for **252 HP, 252 Defense and 4 Special Defense**.
It fast-forwards, uses Fly when available, limits opponents to level 12,
and declines moves that would replace an existing move. Normal speed and
sound return when you take control.

For Staryu, start on foot in Sprout Tower with the Macho Brace and Water
Gun in slot 1. This preset resumes from the lead's existing EVs.

```sh
python3 gen4/training/train.py --sprout
```

It trains Speed on 2F, then looks for Mareep and Hoppip on Route 32.
At night it uses Gastly on 2F and Drowzee near Goldenrod, so keep a Fly
user in the party with Goldenrod unlocked. It limits foes to level 12,
declines new moves, and runs from roamers. Add `--target speed=252`
to stop after Speed. Save manually when control returns.

`--macho-brace` waits for the lead to hold the item. `--fly` checks the Storm
Badge, party moves, current field restrictions and unlocked destinations in
the same region. It invokes the game's Fly task with the normal cut-in,
skipping the party and map menus. Walking, battles and healing use controller
inputs. Omit both flags to train on foot with whatever item the lead holds.

The default goal is **252 Special Attack, 252 Speed, 4 Special Defense**.
Targets are final values. Other stats stay at their starting values. The
routine checks the actual wild species, current EVs, Pokérus, Macho Brace,
and Power items before choosing Fight or Run. It refuses gains that would
exceed any target or the 510 total. Remove a Power item or Macho Brace if
the remaining EVs need a smaller gain. Check your party for Exp. Share
holders if you don't want them to receive EVs too.

The planner estimates time per useful EV from land encounter rates, species
weights, the remaining spread, travel and healing. For example, from Olivine
with Ecruteak unlocked, a daytime run can Fly to Ecruteak, walk through
Mt. Mortar, and train just north of Mahogany on Route 43. With a Macho Brace
and no Pokérus, Flaaffy and Girafarig give 4 Special Attack each, Mareep
gives 2, and Pidgeotto gives 4 Speed. At night Venonat gives 2 Special
Defense. The routine can switch to Routes 38 or 39 for Speed and finish
Special Defense with Drowzee on Route 34 near Goldenrod. Actual choices
depend on time of day, current EVs and available paths.

```sh
# Train a different lead. Available stats are hp, atk, def, speed, spatk, spdef.
python3 gen4/training/train.py --species STARYU --target speed=252 --max-level 18
# Inspect a daytime route from Olivine without opening the game.
python3 gen4/training/train.py --start 77 279 255 --time day --macho-brace \
  --fly --visited OLIVINE ECRUTEAK GOLDENROD --script build/olivine.json
```

The offline preview assumes zero EVs, no item or Pokérus, and opponents
up to level 25. Supply `--current speed=252`, `--item ID`, `--pokerus`,
`--max-level N` or `--time morn|day|nite` to model another state. Preview
uses only the towns listed in `--visited` and assumes trainers are unbeaten.
The JSON lists actions keyed by map ID, X and Z for the approach, patrol,
healing trip and return. Fly actions include their landing coordinates.
Live runs read the save's trainer flags, avoid projected sight lines of
unbeaten trainers, and replan when new towns unlock or EV needs change.

The trainer prefers accurate damaging moves and opponents at least five
levels below the lead by default. It heads for a nurse below 75% HP, on a
status condition, or when usable moves are low on PP. It runs from encounters
on the way. Keep an eye on the game. A failed escape, an ability, or an
opponent's own move can still affect the outcome. Unexpected battle types,
an unreachable goal, a shiny encounter or a prolonged stall return control
to you. Both `--sprout` and `--pineco` flee roamers and keep existing moves.
Other runs stop for these decisions. Restart the trainer after handling
the interruption.

[HeartGold data and controls](../gen4/training/heartgold.py) read the local
source checkout. The first run caches the walking graph under `build/training/`.
Use `--index` to rebuild it. The graph covers ordinary land movement and
supported entrances, exits and stairs that lead to a Pokémon Center. It
cannot predict every story lock, NPC, terrain height or script, or use
field moves such as Surf. [Route search and the training loop](../gen4/training/routine.py)
can be reused with another game's map data, battle rules and input adapter.
Only HeartGold has a live adapter today.

## Windows x86-64

Use 64-bit Windows 10 or 11 with an Intel or AMD processor and a Vulkan 1.1 graphics driver.

When the build finishes, open the `games` folder and double-click
**HeartGold.exe** or **Platinum.exe**. Keep the `runtime` folder next to
them. For just one game, use `.\build.cmd heartgold` or `.\build.cmd platinum`.
The optional `.\play.cmd platinum` and `.\play.cmd heartgold` shortcuts
build a missing launcher and start the game with sound enabled by default.
Set `GEN4_MUTE=1` before launching to play silently.

### Get updates

Close both games, open a terminal in the same `gen4-64bit` folder and run

```bat
git pull
.\build.cmd
```

Saves and firmware stay in `profile\heartgold` and `profile\platinum`.
Keep this checkout when updating. If Git reports conflicting edits, save your
changes before trying the pull again. The build reads your working files,
including edits you have yet to commit.

The build retains Ninja's object files, dependency graph and logs. It reuses
the same Python, CMake, Ninja and compiler paths on every invocation, so only
affected targets rebuild after a pull. Pinned upstream sources are fetched
once and clean managed checkouts advance when their lock entries change.
Local dependency edits and commits are preserved. Use `.\build.cmd --clean`
to force a rebuild of the selected games. If setup fails,
check the error, close any open game and run the same command again.

### Downloads and disk space

Git is the only manual tool install. The script uses Windows PowerShell and
`curl.exe` to fetch [uv](https://docs.astral.sh/uv/), CMake and Ninja. uv
manages Python and the build environment inside `build\`. The script probes
existing x64 Clang 23 installations. On a stock PC it downloads only the
required parts of [LLVM-MinGW](https://github.com/mstorsjo/llvm-mingw/releases/tag/20261202).
The network must allow HTTPS byte ranges. SHA-256 hashes in the
[source lock](../gen4/build/sources.lock.json) check the downloads. The games
link C++ support statically and use the Universal C Runtime in Windows.
The build installs no Windows SDK, Visual Studio or separate Visual C++ package.
It leaves your system PATH unchanged.

| First build of both games | Approximate download |
| --- | ---: |
| Main Git clone | 11.54 MB |
| uv and managed Python | 42.19 MB |
| CMake and Ninja | 36.71 MB |
| x64 compiler, headers and libraries | 80.79 MB |
| Pinned upstream Git sources | 114.90 MB |
| **Total before protocol overhead** | **286 MB** |

The Git estimates use the pack sizes from a fresh clone and the nine source
checkouts. These include libntr, pokeheartgold, pokeplatinum, metang,
Vulkan-Headers, glslang, libpng, zlib and yyjson. Resource tools compile locally.

The default build keeps independent sources under `upstream\`, portable tools
under `build\tools\`, shared resource tools under `build\windows-inputs\`,
and Ninja outputs under `build\<target>\<game>\<configuration>\`. CMake and
Ninja share one small uv-managed environment without pip or seed packages.
Temporary uv extraction files are removed after each command. After a successful
build, verified installer downloads are discarded too; the expanded tools stay
available at stable paths for subsequent builds. The script applies transparent
NTFS compression to `build\tools\` when supported to reduce its disk allocation.
The batch file redirects temporary and application data paths into the project
for its own process and children. Keeping compiled objects uses more space
than a disposable build, but lets runtime updates rebuild incrementally.

For a fresh checkout where disk space matters more than rebuild time, use
`.\build.cmd --compact`. This checks each game before replacing its installed
files, then discards sources and intermediates. Updates require full builds
and source downloads. Existing upstream checkouts prevent compact mode so local
work is preserved. Its previous 500 MB target does not apply to incremental
builds. Saves and firmware remain in `profile\` in either mode.

### Developer options

- `.\build.cmd --check-tools` checks the toolchain without fetching game sources.
- `.\build.cmd --keep-build` is accepted for compatibility; retaining sources
  and incremental build trees is now the default. `--setup-only` fetches sources.
- `.\build.cmd --tests` requires an installed LLVM 23 development tree.
  Set `GEN4_LLVM_ROOT` to choose a particular compatible installation.
- Run `.\gen4\build\benchmark.ps1` in PowerShell to time a separate Platinum
  clone through its first muted frame. The default destination is inside
  `build\`. The script writes `build\first-frame.json` in that clone.
  The one-minute target remains unverified.

## Build and runtime options

Run `./build.sh --game platinum` to build one title. Use
`./run_cmd --game platinum` for terminal diagnostics or custom runtime files.
Use Z/X for A/B, Enter for Start, and the arrow keys for the D-pad.
On Windows, the last arrow you press takes priority. Hold Up, press Left to
turn, then release Left to resume moving up. You can switch directly between
Left and Right while holding either key.
Set `GEN4_RUNTIME_DIR` or the per-game `CARTRIDGE`, `SAVE`, and `FIRMWARE`
variables with a `HEARTGOLD_` or `PLATINUM_` prefix.

### Local Wi-Fi services

Run `./run_cmd platinum --wfc-server` in one terminal. In a second terminal,
run `PLATINUM_WFC_BACKEND=local ./run_cmd platinum`. For HeartGold, use
`./run_cmd heartgold --wfc-server` and `HEARTGOLD_WFC_BACKEND=local ./run_cmd heartgold`.
The server listens on loopback and stores Plaza data under
`profile/<game>/plaza-stats/`. Stop it with Ctrl+C before changing titles.
Use `--enroll-existing` on the server to accept an existing local identity
on its first login. The server supports a subset of Nintendo WFC services.
HeartGold's `--plaza` mode also starts CaseSignal.

Run `./run_cmd platinum --wfc-server --self-test` or
`./run_cmd heartgold --wfc-server --self-test` to exercise local services
with temporary data.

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

On Windows, `.\build.cmd --tests` requires LLVM development libraries and selects the original source, guest32, SDK, host,
and game checks, including Vulkan rendering. Each suite writes a JUnit XML
file under `logs/`. The results record the runtime used.

On macOS, run `build/tools/macos/bin/cmake --build build/macos-arm64/platinum/release/obj --target platinum_link_report`
to inspect static archive selection in `obj/logs/link-report/`. Substitute
`heartgold` in both places for HeartGold. The report models static inputs
only. The post-build check verifies imports in the linked game and overlays.

The corresponding targets `heartgold_image_report` and `platinum_image_report`
compare the native build with each game's original image inventory. Inspect
`obj/native-graph/report/report.md` for membership gaps and `graph.json` for
object paths, symbol providers, and binding failures. The executable exports
a selected API. The field `missing_required_exports` checks this list, while
`missing_exports` includes private object definitions. A missing direct
object match can indicate code compiled through a different representation.

The optional `--ds` comparison in the test runner accepts a separately
supplied reference build for research. The desktop build and normal test
suites have no dependency on it.

### Test fixtures

Archive probes skip when the local archive is absent and fail when a supplied
archive is incomplete. Keep these pairs under
`profile/test-fixtures/heartgold/distributions/`.

- `arceus-tru-2009-hgss.pcd` and `beacons/`
- `raikou-shinsegae-2010.pcd` and `beacons-raikou-shinsegae/`
- `raikou-cgv-2010.pcd` and `beacons-raikou-cgv/`

Each capture contains `00.bin` through `08.bin` and `09-title.bin`.

## Source layout

All game build rules live in this repository. The [source lock](../gen4/build/sources.lock.json)
pins three independent checkouts under `upstream/`. The two original game
trees stay clean. The SDK checkout stays on `main` and accepts local changes
and commits descended from the locked revision.

| Location | Responsibility |
| --- | --- |
| [gen4/build](../gen4/build) | Target selection, checkout validation, Windows build stages and launchers |
| [gen4/common](../gen4/common) | Shared CMake rules, Guest32, native runtime, Metal and Vulkan |
| [gen4/heartgold](../gen4/heartgold) | HeartGold CMake project, image compilation and ABI contracts |
| [gen4/platinum](../gen4/platinum) | Platinum CMake project, original image compilation and wireless integration |
| [gen4/tests](../gen4/tests) | Shared test runner, regression checks and game-specific fixtures |
| `upstream/pokeheartgold` and `upstream/pokeplatinum` | Original game sources and data |
| `upstream/libntr` | Nitro SDK headers and implementations, including portable memory, card, filesystem and OS services |

Each game builds from its own `CMakeLists.txt`. Each port keeps cartridge
inputs and generators in `assets/`, image assembly and linking in `overlays/`,
and connection code in `wireless/`. HeartGold's compiler directory holds its
image membership, layout proofs, source adaptations and provider selection.

Platinum reads `platinum.us/main.lsf.in` for image membership. Its
[SDK and overlay manifest](../gen4/platinum/overlays/libraries.json) records
library members, compiler definitions, guest memory ranges and initializer
counts for the pinned revision. Update these contracts when changing the pin.
Both platforms use Clang 23. Ninja tracks changes to the
[converter tools](../gen4/platinum/assets/tools.py) and their headers.
Both games use the same pinned libpng and zlib sources. Only Platinum needs
yyjson and metang. The [parallel resource pipeline](../gen4/platinum/assets/resources.py)
reads a [compressed recipe list](../gen4/platinum/assets/data.json.gz).
The list is gzip-compressed JSON. Each layer contains independent jobs
that run in parallel after the previous layer completes. To inspect it,
run `gzip -dc gen4/platinum/assets/data.json.gz`. Paths starting with
`@upstream/` are relative to the pinned checkout directory. Update the
list when changing the Platinum source revision.

Platinum caches the conversion as one batch. Changing a recipe or losing a
generated file reruns the batch. Every resource is checked against
`filesys.sha1` and the filename table is verified before packaging.
Unchanged headers keep their timestamps so Ninja can reuse native objects.
The runtime file
`generated/cartridge/platinum-source-cartridge.nds` contains 340 named
resources and 122 overlay descriptors. The executable and overlay code
live in the native binaries. No original ROM, DS game linker, Wine, Rosetta
or 32-bit host libraries are required.

Under [gen4/common](../gen4/common), `compiler/` owns the Clang frontend,
incremental compilation, SDK source adaptation, ARM7 wireless compilation,
assembly reader and Guest32 linker. `overlays/` owns native image linking,
loading and validation.
`cartridge/`, `graphics/`, `audio/`, `wireless/`, `firmware/` and `runtime/`
contain the implementations used by both games. Platform-specific files
live under the subsystem that uses them.

Both games use [gen4/common/guest32](../gen4/common/guest32) for LLVM lowering,
DS address translation, native bridges and ARM64 context switching. The
ARM7 bus in `common/runtime/` routes memory and register accesses to the
timers, interrupt controller and Wi-Fi device. The virtual radio and Wi-Fi
device live in `common/wireless/`. Each game supplies its original wireless
sources and ABI evidence. The target checks inspect Ninja's build graph for
references to the other port.

On macOS, each executable loads its overlays through `bin/native-overlays`,
a relative link to `obj/native-overlays`. Each overlay looks for its peers in
the same directory. Keep `bin/` and `obj/` together when moving a build.

On Windows, CMake builds the host libraries first, then builds the SDK
against them. Each stage exports its targets to the next stage in that
game's build directory. The game links the same libraries used by the
host and SDK tests. Run `.\build.cmd` to update the stages in dependency order.

Platinum still needs the pinned original `upstream/pokeheartgold` checkout.
It supplies matching SDK and Wi-Fi sources, assembly data and the fixed-point
constant generator. The shared assembly reader and SDK generators live in
[gen4/common/compiler](../gen4/common/compiler). You can build Platinum without
`gen4/heartgold/` or a previous HeartGold build.

Git ignores `build/`, `games/`, `profile/` and `upstream/`. Build products
and generated source adaptations go in `build/`. Edit `gen4/` for changes
to the ports, including the CMake rules for both games.

### How the heap example works

The [diagram](compilation.svg) uses two structs defined for the
[compiler test](../gen4/tests/heartgold/typed_heap.c). The small numbers
inside each field give its size in bytes. Each tick on the ruler spans one
byte inside an allocation. The double slashes compress intervening addresses.
Hatching marks alignment padding.

`P` is the DS address of a `Party`. The map `φ` takes each DS address in
the example to its native counterpart. Both pointers target the third
element of the same array, so `φ(P + 12) = φ(P) + 20`.

| Byte offset within `Party` | DS | Native |
| --- | ---: | ---: |
| `count` | 0 | 0 |
| `lead` | 4 | 8 |
| `hp[0]` | 8 | 16 |
| `hp[2]` | 8 + 2 × 2 = 12 | 16 + 2 × 2 = 20 |

Adding 12 to the new base would land **inside the native pointer**.
The 64-bit layout adds four bytes of alignment padding before `lead` and
four bytes to the pointer itself.

The [regression test](../gen4/tests/heartgold/typed_heap.c) compiles the
same declarations for both targets. The [LLVM pass](../gen4/common/guest32/lower.cpp)
keeps the DS offsets and rewrites loads and stores. For these two objects,
the test supplies the [runtime](../gen4/common/guest32/guest32.c) with a
field map built from native `offsetof` values. It checks that both native
pointers equal `&party->hp[2]`, both DS pointers still read as `P + 12`,
and only the intended HP value changes. Ordinary DS memory keeps its
original layout.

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
macOS audits dynamic bindings. Windows checks each overlay initializer count. Windows stage results are
local to `build/matrix.json`.

HeartGold generates the script and event constants under `asset-plans/`
from the pinned headers using the ARMv5TE target. The build checks the
catalogue digest before compiling the archives. To review changes after
an upstream update, run the `catalogue` task in
`gen4/heartgold/assets/asset_manifest.py` with a separate output path.

## Environment settings

Use `./run_cmd platinum --debug` on macOS to start LLDB. Set
`CTEST_PARALLEL_LEVEL` to control test concurrency. `GEN4_TRACE_BUILD=1`
records build diagnostics for either game on macOS. The existing
`HEARTGOLD_TRACE_BUILD=1` setting still works. Both games support audio capture.
Use `HEARTGOLD_AUDIO_RENDERER` or `PLATINUM_AUDIO_RENDERER` at build time to select
`original` or `enhanced` channel timing. `./build.sh` defaults to `enhanced` for
HeartGold on macOS and `original` for the other builds.
On Windows, `GEN4_LLVM_ROOT` selects native LLVM.

### Graphics and diagnostics

On Windows, both games default to 16× Vulkan rendering (4096×3072 for the
3D scene). The GPU averages samples to fit the window before transferring
the image. The original 2D artwork keeps its pixel grid. If the GPU cannot
allocate the default raster, the renderer retries at lower scales. To pick
a specific scale, run `set HEARTGOLD_RENDER_SCALE=8` in CMD before launching
either game from that terminal.

The Windows compositor runs at the configured display refresh rate. The
game keeps the original DS clock (about 60 updates per second). Each refresh
can show the latest complete frame. Faster monitors hold it until a new
frame is available. Input is sampled after the frame wait, just before the
game receives it.

Both games use Metal by default on macOS. To use the optional Tinygrad backend,
run `./run_cmd --setup-tinygrad` once, then `./run_cmd heartgold --tinygrad` or
`./run_cmd platinum --tinygrad`. The backend and its Python environment stay in
`build/tinygrad/`.
The `--tinygrad` option uses scale 16 unless you set `HEARTGOLD_RENDER_SCALE`.
Both games read the graphics settings with the `HEARTGOLD_` prefix.

| Variable | Values / default | Effect |
| --- | --- | --- |
| HEARTGOLD_RENDER_SCALE | Integer 1–16. Windows defaults to 16, Metal to 4 | Internal 3D rendering scale. |
| HEARTGOLD_GRAPHICS_BACKEND | Windows uses vulkan. macOS uses metal (default) or tinygrad | Graphics backend. |
| HEARTGOLD_TIMING_TRACE | 1 enables Windows diagnostics | Log raster dimensions, frame times, input delay, compositor refreshes and submitted frames to stderr. |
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
