# Build and verification

## Apple Silicon

```sh
./build.sh
```

CMake reads exact pins from the root `.gen4/build/sources.lock.json`. The
`upstream/pokeplatinum` checkout of `pret/pokeplatinum` supplies the sources for
both builds at `518e4067ae03e4ebf92da7682b238d1e5be8cbd5`.
Use `./build.sh --setup-only` from the repository root to fetch missing inputs.

The native build uses LLVM 23 for C and C++, Apple Clang for Objective-C++, and Xcode's Metal compiler and linker. `masonmcbride/libntr` is pinned to the same commit as HeartGold Silicon. CMake selects the SDK 4 members from the fork's manifests and applies the shared native source adaptations under `build/game/native-sdk`. CTest exercises the actual GX-to-Metal command path, 2D compositor, ARM7 PCM mixer, SDK filesystem and backup worker, shared overlay lifecycle, and original Platinum character-code routines.

`build/game/logs/` holds build, source inventory and CTest output. The Metal tests require a host session with GPU access. Keep local inputs and saves under `local-runtime/` before cleaning the build tree.

After [building the matching US Revision 1 DS target](#nintendo-ds), compile the original game C images:

```sh
./build.sh --compile-game
```

This builds `platinum_arm9` and writes 117 game image archives and the native middleware archives under `build/game/native-game`. The native source preparation uses the verified DS build for generated headers, confirms each C member against the pinned linker spec, and confirms the 122 overlay IDs against the matching Metrowerks link. The archives include `NitroMain` and the original trainer AI bytecode. The middleware build uses the pinned NitroSystem, NitroDWC, NitroWiFi and VCT sources and reuses shared providers from the read-only HeartGold checkout.

The build also runs `platinum_arm7_wireless_ir`. It compiles the original Ichneumon wireless library sources with ARM32 layout and uses HeartGold's guest32 lowerer for the channel-mask routine. The WM callback test lowers two more routines and exercises callback acknowledgement across the guest-memory boundary. The intermediate files and source inventory are in `build/game/native-game/arm7-wireless`. The full ARM7 radio runtime and its interrupt services remain pending.

The native game build links the executable used by `./run_cmd` and checks its overlays and binding providers before gameplay starts. Original overlay initializers run when the game loads their images. To rerun the separate strict archive link after configuring the build, use this command.

```sh
SDKROOT="$(xcrun --sdk macosx --show-sdk-path)" \
  cmake --build build/game --target platinum_link_check
```

The strict link includes the original Wi-Fi settings call path through `DWC_StartUtility`. A runtime diagnostic called the Platinum settings wrapper with the matching cartridge, opened the original menu on Metal, and returned to the caller after a Back-button press. Tests cover the cartridge resources, preparation of the Download Play child image, and WM data sharing with local fixtures. Live DS radio features remain unverified.

## Nintendo DS

Run the pinned upstream build from `upstream/pokeplatinum`. On macOS, put GCC 14, `arm-none-eabi-gcc`, `wget`, Ninja, a Python 3.10 or newer, and Wine on `PATH`. The Makefile selects the pinned Meson and metroskrew versions and invokes the original Metrowerks compiler and linker through Wine. Use a separate local Wine prefix if sharing a machine with other Wine applications.

```sh
cd upstream/pokeplatinum
make PYTHON="$(uv python find --managed-python)" check
```

Revision 1 is the upstream default. Use a fresh DS build directory for revision 0 so Meson takes the new ROM revision. The native build consumes the same pinned pret checkout. The overlay table names are applied to the generated native source alongside the existing overlay adaptations.

The generated ROM, linked images, extracted data and the Wine prefix are local
build artifacts. The original Platinum Silicon
`reports/DECOMPILATION_BASELINE.md` records the verified revisions. [Upstream installation](https://github.com/pret/pokeplatinum/blob/518e4067ae03e4ebf92da7682b238d1e5be8cbd5/INSTALL.md)

## Cross-check selected original routines

After building both the DS target and the native tests, run the optional ARM9 comparison using CPython with `unicorn==2.1.4` and GNU `arm-none-eabi-readelf` on `PATH`.

```sh
uv run --managed-python --script tests/verify_ds_charcode.py ../../upstream/pokeplatinum ../../upstream/pokeplatinum/build \
  build/game/test_platinum_charcode
```

The comparison checks the ARM9 checksum, resolves symbols from the Metrowerks link, and calls the original Thumb routines under an ARM946 instruction runner. It compares returned offsets and scalar values and the character codes written in memory. The native executable runs as Mach-O ARM64. The ARM instruction runner is exclusive to the differential test.

## Windows

See the [root build instructions](../../../README.md) for the Windows x86-64
launcher and matching DS build inputs.
