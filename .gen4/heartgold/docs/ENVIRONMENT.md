# Environment settings

Show this catalogue with either command, without building or starting the game:

```sh
./run_cmd --help-env
./build.sh --help-env
```

Apply settings to one command by placing them before it:

```sh
HEARTGOLD_RENDER_SCALE=8 ./run_cmd
HEARTGOLD_LIGHTING=raytraced HEARTGOLD_SHADOW_SAMPLES=16 ./run_cmd
HEARTGOLD_AUDIO_RENDERER=original ./build.sh
CTEST_PARALLEL_LEVEL=4 ./build.sh
```

The repository's `run_cmd` looks for HeartGold files in `games/.data/heartgold/`.
It also recognizes the prior runtime directories and honors
`GEN4_RUNTIME_DIR`. Optional Tinygrad and Plaza modes require their own
dependencies.

## Runtime: graphics, transitions and diagnostics

| Variable | Values / default | Effect |
| --- | --- | --- |
| HEARTGOLD_RENDER_SCALE | Integer 1–16; default 4 | Internal rendering scale. |
| HEARTGOLD_GRAPHICS_BACKEND | metal (default), tinygrad | Graphics backend. |
| HEARTGOLD_LIGHTING | original (default), raytraced | Lighting mode; raytraced requires supported hardware and render scale >= 2. |
| HEARTGOLD_LIGHTING_SAMPLES | Integer 1–64; default 4 | Samples for raytraced lighting. |
| HEARTGOLD_SHADOW_SAMPLES | Integer 1–64; default 32 | Samples for raytraced shadows. |
| HEARTGOLD_SHADOW_ANGLE | Number 0–15; default 3 | Light emitter half-angle in degrees; 0 gives hard shadows. |
| HEARTGOLD_FAST_TRANSITIONS | 1 (launcher default), 0 | Shorten supported fades/wipes, or retain original durations. |
| HEARTGOLD_STARTUP_TRACE | 1 enables; otherwise off | Log startup stage timestamps and first Metal presentation. |
| HEARTGOLD_CAPTURE_DIR | Existing directory; unset by default | Capture audio.wav and periodic frame images. |
| HEARTGOLD_TINYGRAD_DEBUG | Integer; default 0 | Tinygrad diagnostics. |
| HEARTGOLD_TINYGRAD_PYTHON_LIBRARY | Shared-library path | Override the managed CPython 3.12 library used by Tinygrad. |
| HEARTGOLD_TINYGRAD_SITE_PACKAGES | Directory | Override build/game/tinygrad-env/lib/python3.12/site-packages. |

Lighting and shadow sample settings apply when raytraced lighting is selected.
The Tinygrad overrides apply when the Tinygrad backend is selected. A direct
binary launch retains original transition durations unless FAST_TRANSITIONS=1
is explicitly set; run_cmd supplies that default.

## Runtime: files, wireless and Plaza

| Variable | Default / accepted values | Effect |
| --- | --- | --- |
| HEARTGOLD_CARTRIDGE | games/.data/heartgold/source-cartridge.nds | Cartridge image path. |
| HEARTGOLD_SAVE | games/.data/heartgold/source-cartridge.nds.sav | Save file path. |
| HEARTGOLD_FIRMWARE | games/.data/heartgold/firmware.bin | Firmware path. |
| HEARTGOLD_RADIO_STATION | games/.data/heartgold/distributions/beacons | Broadcast station directory; an empty value disables virtual wireless. |
| HEARTGOLD_WFC_BACKEND | Unset (original routing), local, wiimmfi | Nintendo WFC network routing. --plaza selects local. |
| HEARTGOLD_LOCAL_AUTH_CONFIG | games/.data/heartgold/casesignal-plaza-auth.json | Local Plaza authentication configuration. |
| HEARTGOLD_CASESIGNAL | 1 enables; otherwise off | CaseSignal Plaza demo integration. |
| HEARTGOLD_NO_BROWSER | Unset by default; any set value suppresses opening | Disable automatic browser opening. Even a value of 0 counts as set. |
| CASESIGNAL_ROOT | ~/w/cs/fun/casesignal | CaseSignal project used by --plaza. |
| CASESIGNAL_MODEL | qwen3:4b | Local model used by the CaseSignal launcher. |

`--gift arceus`, `--gift raikou-shinsegae`, and `--gift raikou-cgv` explicitly
select their station and override HEARTGOLD_RADIO_STATION for that launch.

## Build settings

| Variable | Values / default | Effect |
| --- | --- | --- |
| HEARTGOLD_AUDIO_RENDERER | enhanced (build.sh default), original | Select the compiled audio renderer. Requires rebuilding; setting it only on run_cmd does not switch renderers. |
| HEARTGOLD_TRACE_BUILD | 1 enables; otherwise off | Record build command traces, timings and work inventories. |
| HEARTGOLD_FULL_TESTS | 1 forces execution | Run the entire test suite instead of reusing a complete prior result. Compiled fixtures can still be reused. |
| CTEST_PARALLEL_LEVEL | Default CPU count; positive integer, or 0 | Test concurrency. 0 allows all dependency-ready tests to start. Native build parallelism is fixed at 8. |

An inherited HEARTGOLD_CARTRIDGE also enables the build runner's runtime
diagnostic after its checks. File overrides otherwise belong on run_cmd.

Advanced compiler/toolchain inputs: DEVELOPER_DIR selects Xcode for xcrun;
MACOSX_DEPLOYMENT_TARGET sets the deployment target; CPATH, C_INCLUDE_PATH,
CPLUS_INCLUDE_PATH and LIBRARY_PATH supply compiler/header/library search paths.
The entrypoint selects its compilers and sets SDKROOT and the build-local uv
cache/interpreter locations itself.

## Internal instrumentation and test variables

These are implementation controls used by the build/test harness rather than
ordinary game settings. They are listed for completeness; the owning tools
normally set them automatically.

| Variable | Meaning |
| --- | --- |
| HEARTGOLD_RUN_TRACE | Trace output directory for a build session. |
| HEARTGOLD_COMMAND_TRACE | Native command trace output directory. |
| HEARTGOLD_TRACE_PHASE | Label for the current traced build phase. |
| HEARTGOLD_BOOTSTRAP_SECONDS | Bootstrap timing passed from build.sh to its runner. |
| HEARTGOLD_INPUT_SNAPSHOT | Validated compiler/input fingerprint snapshot path. |
| HEARTGOLD_TEST_STATE | Shared fixture mode: prepare or consume. |
| HEARTGOLD_TEST_BINARY_DIR | Canonical build directory supplied to tests. |
| HG_SLOT_TRACE | Any set value enables compiler slot-access diagnostics. |
| HG_SLOT_RANGE_TRACE | Any set value enables compiler selector-range diagnostics. |
