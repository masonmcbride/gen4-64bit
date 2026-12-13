# HeartGold Silicon reference audit

The local reference is HeartGold Silicon `07ab315b32e2bd1a3538a995105710fabd016869`. Its two dependency checkouts were clean at the configured pins. `upstream/pokeheartgold` uses `ctrl-cheeb-del/pokeheartgold` at `6d2947303134256e90144b6aaedc5c3cf6a593d2`. `upstream/libntr` uses `masonmcbride/libntr` at `3e9746c2ec48929af1657abc610869491d08b1bb`. HeartGold uses managed Git clones, with no Git submodules at these pins. `heartgold-mx` is a separate project and does not supply HeartGold Silicon's production build.

| HeartGold path | Responsibility | Platinum evidence and adaptation |
| --- | --- | --- |
| `build.sh`, `run_cmd`, `cmake/profile_build.py` | LLVM 23 and Apple platform tools, CMake and Ninja, pinned Python, staged logs, CTest and LLDB | Same compiler split, canonical build path, entry points and stage logs. The profiling and cached test-proof pipeline depends on HeartGold's complete build graph. |
| `cmake/heartgold.cmake`, `native_image_graph.py`, `native_sources.py` | Linker-spec member selection, guarded generated sources and Clang VFS include redirects | Platinum's build checks its own linker spec against the matching DS compile commands. Its 1,012 C members compile into their original image groups with an external, hash-guarded adaptation catalogue and a shared PCH. |
| `compiler/guest32/`, `cmake/guest32.cmake` | DS-width frontend and layout, LLVM lowering to native ARM64, runtime bridge and whole-image admission | The reused lowerer emits native ARM64 from the DS layout for three original character-code routines. The guest arena, range and callback runtime is also tested. Placement, data relocation and provider closure for Platinum's complete images still need validation. |
| `cmake/native_overlays.cmake`, `hardware_drivers/os/overlay_native.c` | Overlay membership, native Mach-O inspection and startup, guest-arena lifecycle | The native lifecycle and 32-byte overlay-record parser are reused. Platinum's IDs come from its matching binary. Its native initializer entries use the existing `__ntr_sinit` section contract. Asynchronous reload uses an initialized NitroFS handle so the original application manager can wait for and close the operation. |
| `hardware_drivers/metal/`, `hardware_drivers/g2d/`, `hardware_drivers/graphics/` | DS fixed-point command translation, tile and geometry state, Metal raster/resolve/composition, native descriptors for serialized resources | The shared tests exercise the GPU. Platinum's NitroSystem makes direct FIFO writes which the adaptation sends through the libntr GX command path. Its animation sidecar keeps the ROM offsets and native pointers separate. The original opening and title screen render on Metal with matched cartridge resources. |
| `hardware_drivers/wireless/arm7/`, `audio/`, `firmware/`, `cartridge/` | Original ARM7 wireless and sound services, PXI/IRQ, NVRAM and cartridge/save backend | Platinum's matching DS build uses the Ichneumon ARM7 image and separately pinned NitroWiFi, NitroDWC and libvct. Its 62 original wireless C members compile to ARM32-layout IR, which HeartGold's lowerer uses for the channel-mask routine. The packet and interrupt runtime needs Platinum's own image map. The native mixer supplies the PCM capture used by Platinum's NitroSystem effects and reverb. |
| `hardware_drivers/wireless/native_network.c`, `native_http.mm`, `native_http_trust.mm` | Native macOS socket handles, HTTP transport and certificate verification | Platinum uses the shared transport from the pinned reference. Its adapters preserve the original socket layouts and DWC result interfaces. The download engine keeps the original NHTTP queue, request serialization, and response parsing and streams the HTTP entity into SDK buffers. Nintendo Spot uses Platinum's WDS beacon format and requires the ARM7 radio runtime. |
| `cmake/assets/`, `compiler/assets/`, `cmake/source_cartridge.py` | Original converter recipes, fixed-width generation, archive ordering and native CARD image | Platinum uses `res/meson.build`, `platinum.us/filesys.csv`, `nitrorom`, generated enums and NitroFS outputs. The shared CARD bridge validates Platinum's `CPUE01` header and its observed file and overlay table sizes. Tests cover the SDK filesystem path and readback from the matched Revision 1 cartridge. |
| `tests/`, `tools/`, `reports/`, `local-runtime/`, `data silo/` | Host and hardware regressions, source/ABI audits, replay, build logs, local runtime media and archived investigations | Initial tests use platform fixtures and original Platinum code. Keep Platinum's runtime inputs and historical evidence local. Retain exact source and toolchain provenance for new verification evidence. |

The reused platform files in `hardware_drivers/metal`, `hardware_drivers/os`, `hardware_drivers/guest32` and their corresponding tests come from the reference commit above. The negative overlay fixture uses a volatile access so LLVM 23 preserves a loader-visible constructor under optimization. The shared `HG_` interfaces preserve the names expected by pinned libntr. `compiler/guest32/` carries the lowerer's reference rule catalogue. The game-specific HeartGold placement and provider data have no authority for Platinum. The freestanding frontend uses a hash-guarded build copy of `charcode_util.c` that omits its unused `string.h` include. The direct native C target compiles the original file.

`cmake/libntr.cmake` uses HeartGold's CMake manifest selection, SDK 4 definitions, and fixed-point generator. The generated `fx_const.h` matches HeartGold's byte for byte. `cmake/libntr_runtime.cmake` builds the shared graphics, desktop, PXI and sound sources with the original PCM renderer. The desktop bridge excludes HeartGold's game-specific automation and name-entry hooks. Platinum's generated `std_sprintf.c` reads promoted integer arguments with their Darwin ABI types. The fork checkout remains pristine.

HeartGold's runtime ledger records bugs from pointer widening, in-place asset relocation, alignment, allocation extents, assertions with side effects and interrupt progress. Assess those boundaries using Platinum's actual call sites, layouts and wire formats. HeartGold also documents limits in Metal rasterization and display capture. A reused renderer does not establish DS visual, scanline or display-capture equivalence.

## Interoperability findings

| Boundary | Source evidence and consequence |
| --- | --- |
| Pokémon and party | Both projects define `BoxPokemon` and a party-specific record. HeartGold's `Party` includes `PartyExtra` with six Aprijuice modifier records. Platinum's `include/party.h` has no corresponding data. Verify field order, encrypted block layout, checksums and migration rules before any interchange. |
| Saves and trainer state | Platinum `include/savedata.h` has `SaveBlockFooter` and `SaveBlockInfo`. HeartGold `include/save.h` defines `SaveArrayFooter`, `SaveChunkFooter` and `SaveSlotSpec`. Verify the actual block offsets, revision counters, CRC ranges and trainer record layout before sharing data. |
| Item and map IDs | Treat each title's generated IDs and database recipes as separate namespaces. Check corresponding IDs and their meaning from both compiled tables, including key items and map event dispatch. |
| Battle, scripts and resources | Platinum uses its own `res/battle`, `res/field`, trainer-AI object and `platinum.us/filesys.csv`. HeartGold has separate battle and event recipes and cartridge ordering. Compare script opcode tables, overlay ownership, resource IDs and battle-state layouts independently. |
| Engine lifecycle and services | Platinum `NitroMain` queues applications through `ApplicationManager` and selects overlay load behavior in `src/game_overlay.c`. Reuse runtime services where the SDK and serialized ABI agree. Keep each game's lifecycle and global state under its original ownership. |

Platinum's native game heaps reserve a pointer-width capacity allowance at every
level of the original hierarchy; allocation payload sizes keep their original
meaning. The native sprite header uses typed animation storage so wider SDK
records cannot overwrite the following image proxies. The measured field-entry
failure, source deviations and verification limits are recorded in the original
Platinum Silicon `reports/NATIVE_FIELD_HEAP.md`.

The battle character-sprite loader retains its NCGR owner until decryption and
copying finish. Native decoded descriptors borrow that file and are destroyed
with it; releasing it in the loading helper left the encounter task with a stale
pointer. The original Platinum Silicon `reports/NATIVE_RIVAL_BATTLE.md` records
the matching crash, direct reproduction and cartridge-backed pixel checks.
