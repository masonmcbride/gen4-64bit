# Staryu / Starmie: inspect, record and train through LLDB

This profile targets **4 HP / 0 Attack / 0 Defense / 252 Special Attack /
0 Special Defense / 252 Speed**: 508 EVs, leaving the final two unused.
It accepts Staryu (120) and Starmie (121), prefers Timid and Natural Cure, and
uses Surf. Nature and ability preferences are reported, not imposed or edited.
Catch Staryu, teach Surf, equip Macho Brace and obtain/use the Water Stone through
normal gameplay. These commands never create items or Pokemon, evolve them,
change their data, force encounters, or manufacture battle results.

Development did not attach to the user's game or start production training.
The commands below are for the player to run after catching Staryu.

## Load and interrupt

Use the existing debugger launch, from the repository root:

```sh
./run_cmd --debug
```

Stop any previous trainer using its own stop command before switching profiles.
To regain the LLDB prompt while the game runs, use a **different terminal**:

```sh
pkill -INT -x heartgold
```

`-INT` delivers an interrupt; `-x` matches the executable name exactly. This
does not kill the game. It affects every process named `heartgold`, so run one
game instance. At the paused `(lldb)` prompt:

```text
command script import tools/hg_teach.py
teach staryu help
```

The import registers `teach`; `staryu` selects this command family. No additional
LLDB package or model is needed. Loading, help, inspection and selection do not
continue the game or arm input. Every diagnostic command, including caught errors,
calls the existing `pbcopy` reporter. If macOS denies clipboard access, its failure
is printed; the diagnostic remains in the terminal.

Do not reload modules during an active session. Interrupt and run
`teach staryu stop` first. This profile uses the existing LLDB input/battle/route
controller, not the Ecruteak-only native input controller. Per-frame debugger
overhead and audio stuttering remain possible; this change makes no unrelated
engine/audio modifications.

## Inspect inventory and evaluate a catch

```text
teach staryu inventory
teach staryu inspect 2
teach staryu select 2
```

`inventory` has no arguments. It reads bag quantities for HM03 Surf, Good Rod,
Water Stone, Macho Brace and all ball-pocket item types, plus party slots holding
a Macho Brace. A held brace is reported separately from the bag quantity. Having
HM03 does not itself teach Surf or prove that a route is currently accessible.

`inspect SLOT` reads that Pokemon's species, personality/original-trainer identity,
nature, ability, six IVs, six EVs, level, experience-derived level field, all four
moves and current/maximum PP, HP, status, held item and raw Pokerus byte. It reports
whether Timid and Natural Cure preferences are met. `SLOT` is **1-based**, from 1
through the current party size, up to 6. Without an argument, inspection uses the
selected slot, or slot 1 if none has been selected. Inspection works for other
species too; it does not choose a training target.

`select SLOT` records a non-egg Staryu/Starmie's identity in tool metadata. It does
not move it, change nature/ability/IVs, or start training. The same identity remains
valid after legitimate evolution. Before training, move it to the lead through
the normal party menu, then explicitly select its new slot:

```text
teach staryu select 1
teach staryu inspect
```

Training requires Surf in any move slot and either Macho Brace (215) or no held
item. Macho Brace is the intended setup; removing it legitimately is supported
when a boosted gain cannot fill an odd remainder exactly. Existing EVs in Attack,
Defense or Special Defense, HP above 4, or Speed/Special Attack above 252 prevent
training. Correct such conflicts using ordinary gameplay first; the tools do not
edit or silently reset them.

## Stages and encounter checks

| `STAGE` argument | Where to record the farm strip | Accepted opponent | Base yield |
| --- | --- | --- | --- |
| `speed` | Sprout Tower 2F/3F, walking, morning/day encounter period | Rattata (19) | 1 Speed |
| `spatk` | Route 35, already surfing | Psyduck (54), Golduck (55) | 1 or 2 Sp. Attack |
| `spatk-night` | Sprout Tower 2F/3F, walking, night encounter period | Gastly (92) | 1 Sp. Attack |
| `hp` | Slowpoke Well B1F/B2F, already surfing | Slowpoke (79) | 1 HP |

Sprout Tower's first floor has no matching grass encounter table; use 2F or 3F.
The original game's `GF_RTC_GetTimeOfDayWildParam` determines morning/day/night;
the profile does not change the clock. Well B1F has only Slowpoke while surfing;
B2F also has Slowbro, which is rejected. It also rejects encounters during travel,
on the wrong map, in the wrong Surf state/time period, or with unwanted yields.
No encounter table is modified and no encounter is forced.

With Macho Brace and no Pokerus, yields are **2 Speed per Rattata, 2 Sp. Attack per
Psyduck/Gastly, 4 per Golduck, and 2 HP per Slowpoke**. All actual gains are derived
from the pinned species and held-item tables. Any nonzero Pokerus byte doubles
them again, including cured Pokerus. The reporter distinguishes contagious days
from the lasting EV multiplier.

## Record farm and healing routes for each stage

Use a short, simple strip entirely within the stage map. For a Surf stage,
start in the water with Surf already active. Recording does not run battles for
you; flee incidental encounters manually. Walk normally rather than running,
cycling or skipping tiles. Do not double back within either route leg.

Example for Speed:

```text
teach staryu route speed record farm
```

This continues to the next native field-input entry, checks the coordinate layout
against original engine getters, then records your ordinary movement. Walk one
pass along the farming strip and release movement at its endpoint. Interrupt
externally, then:

```text
teach staryu route speed save
teach staryu route speed record heal
```

The healing recording starts at the **saved farm endpoint**. Walk to the Pokemon
Center, use Nurse Joy **once**, finish her dialogue, and walk back to the exact
starting map/X/Z tile. Both directions, including warps, are recorded separately.
Facing Nurse Joy is captured at the original `ScrCmd_HealParty` entry. If the
return requires Surf, activate it normally by interacting with the water; the
original `ScrCmd_Surf` hook marks that route action for replay. Other field moves,
teleportation, elevators and arbitrary menu actions are not recorded.

Interrupt externally and save:

```text
teach staryu route speed save
teach staryu route speed show
```

`route STAGE record farm|heal` starts the corresponding recording and continues
the process. `route STAGE save` validates and saves the active recording without
continuing. `route STAGE show` only displays that stage's saved coordinates.
Re-recording a farm strip invalidates its old healing trip. A failed save retains
the recording, so you can `continue`, finish returning to the anchor, interrupt
and save again. Do not stop or reload before saving a recording you want to keep.

Repeat those same commands with `spatk`, `spatk-night` or `hp` in place of `speed`
for each stage you intend to use. Only one Special Attack route is necessary.
The tool never guesses coordinates or reverses a one-way warp.

## Start each training stage explicitly

Stand on the stage's recorded farm strip, close menus, interrupt into LLDB:

```text
teach staryu train speed --limit 3
```

`train STAGE` arms that stage and continues the game. `--limit N` bounds the number
of **verified KOs in this invocation**; N must be 1..10000, default 200. Start with
a small bound while verifying the live route. Unwanted encounters and cancelled
battles do not increment this counter. The target EV total always takes priority
over the KO bound. No automatic travel between different stage areas is attempted.

Once the live route/controller has been checked, use the appropriate stage:

```text
teach staryu train speed
teach staryu train spatk
teach staryu train hp
```

These are separate invocations in separate locations, not a block to paste all
at once. For the alternative night route use `teach staryu train spatk-night`.
The two Special Attack stages share the same 252-EV budget.

Surf is resisted by Psyduck, Golduck and Slowpoke. If Staryu cannot defeat them
comfortably, legitimate switch-training is available:

```text
teach staryu train spatk --switch-slot 2 --limit 3
```

`--switch-slot N` identifies Giratina's **1-based party slot**, 2..6. Staryu must
still lead each encounter. Its active command entry is observed before the normal
party menu switches to Giratina; the helper's actual identity and selected slot
are checked. Giratina uses an available Dragon Claw, DragonBreath or Surf, in that
order, with real PP. It must know at least one of those moves. The helper can also
receive EVs through the game's ordinary rules; the tool does not suppress them.
Omitting the flag uses Staryu/Starmie's Surf directly. The profile remains selected
and uses the same EV budget before and after evolution.

Low HP, status or insufficient training/helper PP sends the party along the recorded
healing trip. The controller uses the original nurse dialogue, verifies restored
HP/status/usable PP and waits for the script task to end before returning. It does
not write HP/PP or teleport. Stalled/divergent paths, timeouts, missing hooks and
unrecognized battle choices pause automation.

## Progress, stop and resume

Interrupt externally before each of these commands:

```text
teach staryu progress
teach staryu stop
```

`progress` has no arguments and copies the actual current selected Pokemon's
details plus stage, pending battle evidence, verified-KO count and controller
state. `stop` has no arguments; it removes the automation breakpoints and retains
pending evidence. It leaves LLDB paused. To play manually afterward, enter
`continue` in LLDB. Reclaim the prompt with the external `pkill -INT` command.

Move-learning/evolution prompts and unknown choices pause rather than selecting
an answer. Finish those prompts and the current battle normally. Return to a
recorded field tile, close menus, interrupt, then:

```text
teach staryu resume
```

`resume` accepts **no arguments**. It reuses the last stage, helper slot and KO
limit, starts a fresh per-invocation KO bound, reads current EVs and reconciles any
pending battle before moving. It refuses to start mid-battle. It never assumes
that a KO or award happened just because attack input was sent.

For each tracked single wild battle, the profile checks all six EV deltas after
returning to the field. A positive award must match the source-derived vector
exactly and have both active-participant evidence and a matching original
`BattleScript_CalcEffortValues` call. An observed win without the required award,
a loss/capture/unexpected result, an unintended EV change, or an unobserved award
halts with evidence retained. If interruption disabled the final outcome hook,
an already-observed KO/award plus its exact committed field delta can be reconciled;
zero change without an observed award is cancelled and is never counted as a KO.
Inconsistent evidence is not automatically cleared—inspect it before proceeding.

The controller rejects a Golduck at 250 Special Attack EVs with Macho Brace (+4)
but accepts Psyduck (+2). It never relies on the engine's 255-per-stat or 510-total
caps to trim a gain to the desired target. It stops HP training at exactly 4.

Tool metadata lives in `local-runtime/staryu-training-profile.json`; routes live in
`local-runtime/teach_staryu_STAGE_routes.json`. These are not cartridge saves.
Original production saves, cartridge assets and pinned upstream are untouched.

## Validation boundary

Offline tests cover source encounter/yield data, mixed gains, item/Pokerus effects,
all-six-stat verification, overshoot, evolution identity, inspection/inventory
getters, clipboard dispatch, switch slot/participation, Surf route actions,
interruption/resumption and refusal to train without valid routes.
The existing Giratina tests run alongside these regressions.

LLDB module import/help and the unique native award/result symbols are checked
without attaching or launching gameplay. Actual catching, inventory queries in
a live process, Surf UI replay, helper switching, nurse traversal, end-to-end
EV awards and real clipboard access still require player-run validation on a
**disposable save copy**, not an irreplaceable production save. No live success
is claimed by the offline tests. The profile does not start training on import.
