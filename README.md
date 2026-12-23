# gen4-64bit

**gen4-64bit** uses Clang and LLVM to compile 32-bit Nintendo DS source code
into native 64-bit executables for **macOS** and **Windows**. It builds
Pokémon HeartGold and Pokémon Platinum. Linux support is coming soon.

![Two pointers reach the same HP value on the DS and host.](docs/compilation.svg)

In this [compiler test](gen4/tests/heartgold/typed_heap.c), both pointers
grow from 4 to 8 bytes. They still reach **35 HP** after the value
[moves from byte 12 to byte 20](docs/reference.md#how-the-heap-example-works).

<details>
<summary>See the C example</summary>

These are the complete structs from the test. The games use their own layouts.

```c
typedef unsigned short u16;
typedef unsigned int u32;
typedef struct { u32 id; u16 *hp; } HUD;
typedef struct { u32 count; u16 *lead; u16 hp[4]; } Party;

u32 hit(HUD *hud, Party *party) {
    hud->hp = party->lead = &party->hp[2];
    *hud->hp -= 7;
    return *party->lead;
}
```

The test starts `hp[2]` at 42, subtracts 7 through `hud->hp` and reads 35
through `party->lead`.

</details>

## Build

Start with Git. The build downloads its tools and pinned sources. Rerun the
second command for an incremental Ninja build. No ROM required.

### Windows · x86-64

```powershell
git clone https://github.com/masonmcbride/gen4-64bit.git
.\gen4-64bit\build.cmd
```

### macOS · Apple silicon

```sh
git clone https://github.com/masonmcbride/gen4-64bit.git
./gen4-64bit/build.sh
```

## Play

Double-click a game in `gen4-64bit/games/` or run a command from `gen4-64bit/`.

| Launch from | HeartGold | Platinum |
| --- | --- | --- |
| Windows · File Explorer | `HeartGold.exe` | `Platinum.exe` |
| Windows · Terminal | `.\play.cmd heartgold` | `.\play.cmd platinum` |
| macOS · Finder | `HeartGold.app` | `Platinum.app` |
| macOS · Terminal | `./run_cmd heartgold` | `./run_cmd platinum` |

With no arguments, `.\play.cmd` opens Platinum and `./run_cmd` opens HeartGold.
Saves live in `profile/heartgold/` and `profile/platinum/`.

[Controls, saves and developer reference](docs/reference.md)
