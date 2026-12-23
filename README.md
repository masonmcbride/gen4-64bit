# gen4-64bit

**gen4-64bit** compiles 32-bit Nintendo DS source code into native 64-bit
executables for **macOS** and **Windows**. It builds Pokémon HeartGold and
Pokémon Platinum. Linux support is coming soon.

Clang turns DS code into LLVM IR. Here, two pointers share one HP value.

```c
typedef struct { u32 id;    u16 *hp;              } HUD;
typedef struct { u32 count; u16 *lead; u16 hp[4]; } Party;

hud->hp = party->lead = &party->hp[2];
*hud->hp -= 7;  // 42 → 35
```

![Both pointers reach the same HP value at byte 12 of the DS Party and byte 20 of the native Party.](docs/compilation.svg)

`Party` starts at `P` on the DS and `φ(P)` on the host. As the blue pointers
widen, the red HP value [moves from byte 12 to byte 20](docs/reference.md#how-the-heap-example-works).
[The test](gen4/tests/heartgold/typed_heap.c) writes through `hud->hp`
and reads **35** through `party->lead`.

Start with Git. The build downloads its tools and pinned sources, then installs
both games in `gen4-64bit/games/`. Rerun the second command for an incremental
Ninja build. No ROM required.

## Windows · x86-64

```powershell
git clone https://github.com/masonmcbride/gen4-64bit.git
.\gen4-64bit\build.cmd
```

## macOS · Apple silicon

```sh
git clone https://github.com/masonmcbride/gen4-64bit.git
./gen4-64bit/build.sh
```

[Controls, saves and developer reference](docs/reference.md)
