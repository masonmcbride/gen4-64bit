# Build the machine

```sh
./build.sh
./build.sh --verbose
```

Use `./build.sh --help-env` or `./run_cmd --help-env` to list supported
environment settings, values and defaults. See [the complete catalogue](ENVIRONMENT.md).

Use Apple Silicon macOS with Homebrew, Git and Xcode with its Metal compiler
and library linker installed.
The entrypoint selects LLVM 23 for C/C++, Apple's Objective-C++/Metal tools,
Ninja, CMake 3.30+, PNG and ZLIB. It bootstraps uv and managed CPython 3.12.12
under `build/game/bootstrap`; generators need no pip packages.
Repository tools use uv with the pinned, managed CPython 3.12.12. Xcode's Metal
compiler and library linker compile the renderer shaders during the build;
the executable embeds that library and does not compile Metal source at launch.

## Build contract

`./build.sh` configures the complete production graph, builds the native game,
checks image/symbol closure and runs the maintained tests. Partial production
graphs are rejected. Failures retain diagnostics and their exit status.

There is exactly one production directory: `build/game`. Use it for ordinary
builds, cold builds and traces. Keep saves, firmware and cartridge inputs outside
it. Before cleaning, preserve logs, traces, counters and reports needed for
comparison. Do not keep historical executables or alternate build trees.

The final program is `build/game/heartgold`. A passing build establishes the
checked compiler/runtime contracts; it does not establish complete gameplay.
Current runtime limits and observed fixes are in the
[runtime ledger](NATIVE_RUNTIME_PATTERNS.md).

Force every test to execute when measuring the harness:

```sh
HEARTGOLD_FULL_TESTS=1 ./build.sh
```

Tests reuse content-checked compiled fixtures and asset-tool configuration.
Executables, sanitizer checks and expected failures still run. Clearing
`build/game` also clears those fixtures, so report cold and warm runs separately.
An unchanged build may reuse the previous complete test result; its timing is
not a fresh suite measurement.

Tests share a worker budget based on the CPU count, including declared internal
worker pools. Required fixture and producer dependencies still apply.
`CTEST_PARALLEL_LEVEL=0` starts every dependency-ready test at once; a positive
value sets an explicit budget. Total time follows the longest dependency chain
under the available CPU and memory capacity.

`heartgold_test_state`, included in the normal build, prepares shared native
fixtures under `build/game/test-state`. Its input snapshot reuses unchanged
compiler/library/header fingerprints. Consumer tests run assertions and sanitizer
binaries afresh, reject stale positive fixtures, and rerun deliberate compiler
rejections. O0/O2 and sanitizer variants retain separate compiled artifacts.

## Run your story save

From the repository root, launch immediately with your existing local runtime configuration:

```sh
./run_cmd
```

This executes `build/game/heartgold` directly without rebuilding or opening a
debugger. Title and Continue screens remain. `./run_cmd --debug` launches under LLDB and starts the game automatically. Existing environment overrides for save, cartridge, firmware,
and networking are respected. The canonical firmware is
`local-runtime/firmware.bin`, combining virtual radio and local WFC settings.

The launcher enables `HEARTGOLD_FAST_TRANSITIONS=1`: normal palette fades and
screen wipes are capped at four visual steps with one frame per step. This
keeps a short brightness ramp instead of a one-frame flash, and preserves
already shorter effects. Their setup, final state, HBlank/VBlank work and
cleanup still execute; this is not a global game speed change. Restore original durations with:

```sh
HEARTGOLD_FAST_TRANSITIONS=0 ./run_cmd
```

This preference covers `BeginNormalPaletteFade` effects. Scripted pauses,
camera motion, sprite panel slides, battle sequences and resource loading retain
their own timing. Direct executable launches retain original fades unless the
variable is explicitly set to `1`.

Virtual wireless is enabled by default. The original ARM7/ARM9 scan, reception,
distribution decoding and Mystery Gift redemption paths remain in the game.
Select a compatible 856-byte Wonder Card by encoding it into a station directory:

```sh
uv run tools/radio/encode_distribution.py event.pcd local-runtime/distributions/beacons
./run_cmd
```

Use `HEARTGOLD_RADIO_STATION=/path/to/station ./run_cmd` to select another station,
or `HEARTGOLD_RADIO_STATION= ./run_cmd` to disable virtual wireless.
The encoder preserves event contents; it does not convert incompatible events.
Archived decoded `.wc4` Pokemon cards are re-encoded into their original Gen IV
PK4 wire representation before beacon generation.

The two Korean shiny Raikou events are also installed as separate stations:

```sh
./run_cmd --gift raikou-shinsegae
./run_cmd --gift raikou-cgv
```

Launch one at a time. At the title menu select **Mystery Gift → Receive Gift →
Get via Wireless**, confirm the gift, and let the original game finish saving.
After returning to the game, speak to the deliveryman in a Poké Mart with room
in your party and save normally. Quit before launching the other station.
The Shinsegae card is ID 28 / OT trainer ID 09180; the later CGV card is ID 30 /
OT trainer ID 12160. Their distinct receipt IDs allow both on the same save.
They retain their Korean names, OT, title and text. The native text renderer
uses macOS font fallback for characters missing from the cartridge font,
including the Korean titles and names. No card metadata, Pokemon identity, moves,
shiny status or recipient compatibility was translated or changed.

`./run_cmd --gift arceus` explicitly selects the original Arceus station;
plain `./run_cmd` retains that default. `HEARTGOLD_RADIO_STATION` still selects
arbitrary external stations when `--gift` is not passed. These launches use the
same canonical save and firmware, without clearing existing gifts or editing
party/PC data. The event provenance and verification report is
`reports/raikou-distributions/README.md` in HeartGold Silicon.

Local Wi-Fi Plaza remains opt-in:

```sh
./run_cmd --plaza
# Add --debug to use LLDB with the same local services.
```

For the local CaseSignal demo, run `HEARTGOLD_CASESIGNAL=1 ./run_cmd --plaza`.
At the general-inquiries counter, choose **CaseSignal** (the normal Plaza News
slot). This submits the September-ticket question in the local browser and
shows the generated answer and sources there. You can edit the question, add
the correction email, and query again. The original lobby admission still runs.
The launcher starts or reuses Ollama and the ASP.NET Core CaseSignal application.
The old port 5081 URL redirects to its authenticated browser on port 5076.
In the CaseSignal project, run `dotnet run --project CaseSignal.Api -- prepare-model`
and `dotnet run --project CaseSignal.Api -- ingest`, and install the answer model
with `ollama pull qwen3:4b`. `CASESIGNAL_ROOT` selects that project and
`CASESIGNAL_MODEL` overrides the local model. Other Plaza modes retain their
original dialogue.
CaseSignal's `dotnet run --project CaseSignal.Api -- help` lists its native .NET
query, repeat-demo, benchmark, trace, and counter commands. `dotnet test` runs
the embedding-parity and retrieval regression suite.

This starts missing CaseSignal and Nintendo WFC services, waits for readiness,
and launches the game with the local backend. Existing services are reused; only
services started by the launcher are stopped when the game exits. Service logs
are in `build/game/logs/plaza-*.log`. Keycloak must already be running with the
local Plaza browser client provisioned by `uv run tools/setup_local_plaza_auth.py`.
CaseSignal must be built at `CASESIGNAL_ROOT` (default: `~/w/cs/fun/casesignal`).
The existing private JSON configuration files remain in `local-runtime/`.

Entering Plaza opens employee browser sign-in. Authorization requires the local
HR employee role; it does not bypass the original Nintendo lobby login. Browser
and native admission have automated integration coverage; entering a working
in-game lobby still requires gameplay verification. For services you manage
separately, `HEARTGOLD_WFC_BACKEND=local ./run_cmd` remains available.

`local-runtime/` holds one cartridge (`source-cartridge.nds`), the canonical save
(`source-cartridge.nds.sav`), firmware, distributions, local service configuration
and persistent Plaza state. Only the canonical save and distribution inputs are
tracked; cartridge, firmware and private service configuration remain local.

Validate the corrected native save layout and sector/Mystery Gift checksums:

```sh
uv run tools/migrate_pokemon_abi_save.py local-runtime/source-cartridge.nds.sav
```

For older native saves with the widened Pokémon layout, pass an unused output
path as a second argument to migrate without overwriting the input. This utility
is specific to that legacy layout; authentic DS saves should not be migrated.
Pokémon and Wonder Card sizes now match their DS serialized layouts, but no
independent authentic DS save fixture has been tested here. The bounded audit
found `SysInfo` still occupies 104 native bytes versus 92 with the original ARM32
headers, so complete save compatibility is not established. The original game
automatically saves a successfully received card. To
repeat wireless reception while keeping your current story progress, close the
game and clear Mystery Gift before each attempt:

```sh
uv run tools/clear_mystery_gift.py
./run_cmd
```

The tool edits the canonical save by default; pass another save path to edit that
file instead. It clears all Wonder Cards, pending gifts and event receipt flags
in both banks, repairs checksums, and preserves menu unlock state and all other
save data. Already redeemed Pokemon remain in your party or PC. Invalid saves
are rejected before writing. Only the migrated native save layout is supported.

To remove just the Raikou cards and allow receiving those events again, close
the game first, then run:

```sh
uv run tools/clear_mystery_gift.py --event raikou
```

Use `--event raikou-shinsegae`, `--event raikou-cgv`, or `--event arceus` for one
event. Other cards, pending gifts, and receipt flags are preserved. In the game,
**Mystery Gift → Check Card → select a card → Trash** uses the original game's
confirmation and save process; it retains receipt history, as on the cartridge.

## Names and multilingual text

The original cartridge font remains in use for its supported characters. Missing
glyphs use cached CoreText font fallback, converted into the game's normal tiled
text and palette format. Korean, Japanese, Chinese and Latin text can appear
together. Coverage depends on installed macOS fonts; this does not provide full
complex-script shaping, right-to-left layout, or multi-character emoji shaping.

On a naming screen, press **⌘U** to open the native text field and use any macOS
keyboard/input method, or **⌘V** to paste a name. Confirm the entry in the game
normally. This supports future Ho-Oh nicknames such as `鳳王` or `凤王`; no Pokémon
is renamed automatically. Names retain the game's existing storage limits
(normally ten 16-bit slots for Pokémon; supplementary characters use two slots).
Input is normalized to NFC and rejected if it exceeds the limit or contains
control characters. Native text extensions retain all original game IDs and
reserve unused IDs for additional Unicode characters. Extended names are for
this native port; stock DS games do not have these added glyphs or mappings.

## DualSense controller

Pair once in macOS **System Settings → Bluetooth**: with the controller off and
USB unplugged, hold **Create + PS** until its light bar flashes, then connect
**DualSense Wireless Controller**. See [Sony's pairing guide](https://www.playstation.com/en-us/support/hardware/pair-dualsense-controller-bluetooth/).

The game detects controllers already connected at launch and controllers connected
later. After pairing, press **PS** to reconnect, then focus the HeartGold window.
Disconnecting or turning the controller off releases its inputs; reconnecting
does not require restarting the game. USB controllers work through the same path.

| DualSense | DS input |
| --- | --- |
| D-pad / left stick | Movement |
| Cross / Circle | A (confirm) / B (back, run) |
| Triangle / Square | X (menu) / Y (registered item) |
| L1 / R1 | L / R |
| Options / Create | Start / Select |

Keyboard and mouse/touch controls remain available. The left stick has a dead
zone; controller inputs are ignored while the game window is unfocused.

## Source ownership

`CMakeLists.txt` records repository URLs and exact revisions. HeartGold stays
pinned. The SDK comes from our `masonmcbride/libntr` fork and is also currently
pinned; automatic tracking of its main branch is not implemented.
SDK implementations and SDK_PORT corrections belong in that fork. HeartGold
integration and native hardware implementations live in this repository.

Managed checkouts are reused at matching revisions. CMake fetches missing commits
and refuses to switch a dirty checkout; it does not reset or stash your edits.
The original image graph drives source membership. Generated source, ABI data,
objects, bindings and receipts belong in the build directory.

## Measure what changed

```sh
HEARTGOLD_TRACE_BUILD=1 ./build.sh
```

This traces the current canonical build. It is cold only if its generated outputs
were cleaned first. Preserve runtime inputs and earlier evidence before cleanup.
Compare cold with cold and traced with traced: instrumentation has a cost.

Full output and stage timings live in `build/game/logs/`, including
`timings.json`. The original HeartGold Silicon `data silo/README.md` indexes
the historical evidence.

The optimization contract is in
[BUILD_CONTROLLABLE_WORK.md](BUILD_CONTROLLABLE_WORK.md): eliminate repeated
file/path discovery, description parsing, dependency reconstruction, overlapping
hashes and intermediate publication. Prepare one authoritative snapshot and reuse
compact shared data. Compiler time and orchestration time need separate accounting.

The folder reorganization and shared lowering-catalog snapshot pass all 136
maintained tests. Eight SDK adapter variants and all 595 replayed production
lowering outputs match their previous bytes. Runtime gameplay was not exercised
by that build. Measurement details are in the optimization ledger.

## Ray-traced lighting (experimental)

```sh
HEARTGOLD_LIGHTING=raytraced ./run_cmd
```

The optional Metal path follows the game's active directional lights, light
colors and material settings, including area/time-of-day changes. It adds
geometry visibility shadows and one diffuse bounce to opaque, lit, modulated
3D surfaces. Existing ambient lighting remains; dark or disabled sources do
not become a new sun. Original lighting remains the default. Use
`HEARTGOLD_LIGHTING=original` to select it explicitly.

Requires Metal ray tracing in render pipelines and render scale 2 or higher
(the default is 4). `HEARTGOLD_LIGHTING_SAMPLES=1..64` selects deterministic
hemisphere samples per shaded fragment; default 4. More samples increase GPU
cost and reduce quadrature artifacts. There is no temporal denoiser, neural
network, or ReSTIR implementation in this version.

Shadows sample a disk around each authored light direction. The default emitter
half-angle is 3 degrees with 32 visibility samples per directly shaded fragment.
This produces contact-hardening penumbras rather than blurring the finished
image. `HEARTGOLD_SHADOW_ANGLE=0..15` controls softness (0 restores hard shadows),
and `HEARTGOLD_SHADOW_SAMPLES=1..64` controls shadow sample count. For example:

```sh
HEARTGOLD_LIGHTING=raytraced HEARTGOLD_SHADOW_ANGLE=5 HEARTGOLD_SHADOW_SAMPLES=64 ./run_cmd
```

In enhanced mode the known `tree01_un`, `tree_en2_un`, `d05tree01_un`, and snowy
tree-ground palette layouts replace their painted shadow ramps with their
existing unshadowed ground color when the surface has an active traced light.
Unlit surfaces retain their painted shadows. The trunk pixels, ground geometry, native
readback, and source assets are retained. Matching requires the complete palette
signature and texture layout; unrecognized palettes and other authored shadows
are unchanged. This prevents the supported baked tree shadows from overlapping
the traced shadow without removing the tree's ground plane.

Geometry is captured in camera space before CPU clipping and face culling, so
submitted offscreen surfaces can cast shadows and reflect light. Objects the
game never submits cannot contribute. Different projection groups are isolated.
Surface normals are geometric, not artist-authored smooth normals. Texture
alpha is tested during ray traversal; translucent polygons do not block rays.
The emitter half-angle is an enhancement setting because the game supplies no
emitter size. Bright windows and lamps are not automatically converted into emitters.
Night palettes and ambient choices remain authored inputs, not calibrated
physical radiance. A better image at every time of day is not guaranteed.

Only the enhanced presentation is relit. Native-resolution readback remains
the original rendering for game-visible behavior. The GPU fixture checks
shadow visibility, diffuse color transfer from an edge-on surface, transparent
cutouts, soft and hard penumbras, cartridge tree-shadow removal with preserved
trunk pixels, night colors, zero-light darkness, and unchanged native readback.

## Record-and-replay Hoothoot HP training

Launch under LLDB with `./run_cmd --debug`. On the field in National Park,
pause the process and import the existing trainer:

```text
command script import tools/hg_teach.py
teach hp probe
```

The probe continues to the next field-input entry, verifies coordinates against
native getters, and stops. Record one pass along a grass strip:

```text
teach hp record farm
```

Walk the strip normally, pause in LLDB at the other endpoint, then run
`teach hp save`. From that same endpoint, start the second recording:

```text
teach hp record heal
```

Walk to Nurse Joy, heal once through the normal dialogue, and walk back to the
same farming endpoint. The script detects the healing command and records the
nurse tile and facing automatically. Pause and run `teach hp save` again.
This one recording stores both outward and return legs, including actual warp
directions. No coordinate entry or separate return recording is needed.

Start the repeat loop with `teach hp`. It walks back and forth along the strip,
uses Giratina's DragonBreath (any move slot) on Hoothoot, checks HP EV gains,
visits the nurse when HP/status/PP require it, and returns to farming. The
original National Park night encounter table is all Hoothoot; other species
are fled from. Keep Giratina first in the party. The trainer stops at 252 HP
EVs or before a boosted gain would overshoot that target or the 510 total cap.
Macho Brace, Power Weight and active/cured Pokerus are accounted for; other
Power items are rejected because they add unwanted EVs. Move-learning and
unknown battle decisions pause for manual handling.

`teach hp status` inspects progress; `teach hp routes` shows recorded paths.
Pause LLDB and run `teach hp stop` to stop. Record while walking one simple
path per leg; farming encounters during recording remain under manual control.
Routes are stored in `local-runtime/teach_hoothoot_hp_routes.json`, separately
from the existing Defense trainer's `teach_routes.json`. The script automates
controller/menu input and reads native getters; it does not edit Pokemon/save
data or automatically save the game.
