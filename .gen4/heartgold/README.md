# HeartGold-Silicon

Pokémon HeartGold, rebuilt for Apple Silicon. Original game logic, native ARM64
execution, explicit models of the DS hardware and its 32-bit address space.

The interesting boundary is the machine: serialized DS data stays serialized;
native pointers stay native. The compiler and runtime make that boundary explicit.

```sh
./build.sh
./run_cmd
```

Apple Silicon macOS, Homebrew, Git and Xcode Command Line Tools are required.
The script selects the toolchain, builds the complete game and runs the maintained
tests. One build directory: `build/game`. One executable: `build/game/heartgold`.

**Development build. Gameplay and graphics still have known defects.** Build
success does not establish gameplay correctness. See the
[runtime ledger](docs/NATIVE_RUNTIME_PATTERNS.md).

| Follow the code | Responsibility |
| --- | --- |
| `upstream/pokeheartgold/` | Original engine, pinned upstream revision |
| `upstream/libntr/` | Native SDK from our fork, currently pinned |
| `compiler/` | Guest ABI, lowering, native images and assets |
| `hardware_drivers/` | Desktop hardware, graphics, audio and runtime adapters |
| `cmake/` | Source selection, dependencies and build orchestration |

[Build and run](docs/BUILD.md) ·
[Build optimization](docs/BUILD_CONTROLLABLE_WORK.md) ·
[Local network support](docs/GLOBAL_TERMINAL_NATIVE.md)

Bluetooth or USB DualSense controllers can connect while the game is running.
[Pairing and controls](docs/BUILD.md#dualsense-controller).

The optimization direction: prepare shared data once, give it compact identities,
and pass it through the build without rediscovering or reconstructing it.

See the [gen4-64bit README](../../README.md) for the shared launcher and runtime
paths. Active test inputs live in `tests/fixtures/`. The reference archives are
in the original HeartGold Silicon checkout.
