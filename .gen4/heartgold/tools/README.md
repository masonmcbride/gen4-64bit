# HeartGold Silicon — offline EV trainer (prototype)

For the current Staryu/Starmie LLDB profile, exact EV accounting, read-only
inspection/inventory commands and recorded healing routes, see
[STARYU_TRAINING.md](STARYU_TRAINING.md). That profile reuses `hg_teach.py`;
the older OCR prototype described below is a separate workflow.

Standalone Python controller for Apple Silicon macOS. No game rebuild, save edits, network services, model inference, or upstream modifications. Uses macOS Vision locally to recognize English game text, Quartz to send keyboard/mouse input, and two recorded routes to heal. First `uv run` installs dependencies; subsequent runs can work offline with cached dependencies.

## Before starting

* Save in-game, close the game, and make a backup of your save before experimenting; reopen the game normally. Do not use an irreplaceable save for initial testing. LLDB can remain attached and running, but no active breakpoint should interrupt gameplay.
* Keep Heracross first in your party, Horn Attack in slot 1, disable Exp. Share on other party members if relevant, and use a healthy Heracross. Disable Pokérus for these counts (or don't use this version on an infected Pokémon). Set game text speed to fast if desired, but don't change it after recording. Use the English UI. Check actual EVs with the existing LLDB getter diagnostic. Other starting EVs must be zero (HP may already be 0–4); ensure the overall EV budget permits the requested targets.
* Game window must stay visible and frontmost, at its original size. Grant Accessibility, Screen Recording and, if key polling doesn't work, Input Monitoring to the terminal in macOS System Settings > Privacy & Security. Restart Terminal after granting permissions. Do not leave the machine unattended until the small trial succeeds. F9 (Fn+F9 on some keyboards) or switching focus stops input. The script won't resume automatically after a failure.
* `z` and `x` are assumed A and B. Supply `--a`/`--b` with the actual keyboard bindings if different. Arrow keys and common letter keys are recorded. Battle selections use clicks on recognized button/move text (the game must support touchscreen clicks). A advances recognized dialogue.

## Setup

From the directory containing `hg_train.py`:

```sh
uv run hg_train.py selftest
uv run hg_train.py teach
```

If A is the keyboard letter A and B is the letter S, use `uv run hg_train.py teach --a a --b s` instead. If multiple game windows are present or the game isn't detected, `uv run hg_train.py --pid 5054 teach` is an example using a PID; use your actual current PID.

Teaching: switch to the game within five seconds, standing at the Headbutt tree facing it, no open menu. Once recording starts, walk to the Pokémon Center and face the nurse without speaking. Press F8. Release it. Wait four seconds; then heal normally, finish dialogue and walk back to the exact tree tile and orientation. Press F8 again. Use keyboard only in the teaching route, not clicks. The terminal prints instructions; you can see them if the windows are side by side, but keep HeartGold focused. The recording includes idle time, so wait for the game to settle between actions and leave generous waits for animations/transitions/healing. The bot verifies tree and nurse screenshots before and after replaying the recorded route. If teaching fails, repeat; don't lower matching threshold just to force a bad match. The two route files and reference screenshots are stored in `~/.local/share/heartgold-trainer/`.

## First trial

With actual Attack EVs 52 and Speed EVs 50, Macho Brace held:

```sh
uv run hg_train.py run --attack 52 --speed 50 --brace --limit 3 --heal-every 1
```

Without Macho Brace omit `--brace`. Update both starting values to a freshly verified LLDB read. The script stops at three confirmed wins by default. `--heal-every 1` forces a healing trip after each win, except when the session finishes. Verify exact EVs with LLDB afterward and check the game state. Save manually only if all is correct. For a longer session after validating the initial trial:

```sh
uv run --offline hg_train.py run --attack CURRENT_ATTACK --speed CURRENT_SPEED --brace --limit 200 --minutes 180
```

Replace CURRENT_ATTACK and CURRENT_SPEED with the current numeric EVs. `--offline` uses only local cached dependencies, `--attack` and `--speed` are initial EVs, `--brace` doubles the estimated EV yield, `--limit` is confirmed victory count, `--minutes` bounds the session, `--heal-every` sets victories between precautionary healing trips, and `--hp` sets the fraction of maximum HP at/below which the bot tries to flee and heal (default 0.65). `--pid` selects the specific running process and goes before the subcommand; `--a`/`--b` select the DS confirm/cancel keyboard bindings during teaching. `--threshold` sets the screenshot similarity requirement; default 0.96.

## Behavior and limitations

The trainer uses wild encounter text to distinguish Heracross (+2 Attack EVs), Spearow/Aipom (+1 Speed EV each), and other species (flee). It tries to flee when player HP is low, checks Horn Attack PP before using it, and heals periodically as a fallback. A failed flee can still let an opponent attack. Counts are incremented only on recognized wild-faint text, then checked against targets. Level-up move-learning prompts, unrecognized states, stalled screens, failed route verification, loss of focus and time limits stop the trainer. It does not intentionally learn moves, change party, alter saves, save in-game, or finish the final 4 HP EVs. There is no guaranteed automatic recovery from a crash or unexpected screen.

The bot **does not read native memory**, and its EV totals are estimates, not authoritative. Screen matching, OCR, keyboard timing and move hitboxes depend on your actual build. Screenshot checkpoints verify visually similar locations, not engine coordinates. The recorded heal/return route is timing-dependent; reaching the tree does not independently prove healing succeeded. If the bot stops, inspect the game and use LLDB to refresh actual EVs before any restart. Don't reuse stale starting values. `last_progress.json` is only a log, not a saved game. If needed, capture the problematic screen with `uv run hg_train.py inspect` (switch to the game within five seconds); it saves `last_screen.png` and copies OCR output to the clipboard. The script may require small OCR adjustments for your specific window and fonts.

## Validation

The LLDB coordinate trainer in `hg_teach.py` also provides `teach hp tree` for
Giratina at an Ecruteak Headbutt tree. This mode uses the native desktop input
controller for A pulses and route replay; no per-frame LLDB input breakpoint is
installed. LLDB still checks battle encounters, menu decisions and EV changes.
It fights Hoothoot with DragonBreath, flees other species and stops at 252 HP EVs.
The running executable must have been rebuilt with native trainer input support.

To teach healing, pause at a tree, import `hg_teach.py`, and run
`teach hp tree record heal`. Walk to Nurse Joy, heal once, return to the exact
starting tile and face the tree, then pause and run `teach hp save`. Run
`teach hp tree` to start. The saved trip lives in
`local-runtime/teach_ecruteak_tree_hp_routes.json`, separate from grass and Defense
routes. Native replay waits for the healing task to finish and checks restored
HP, status and DragonBreath PP before returning. Physical game input stops native
replay; `teach hp stop` clears the remaining LLDB hooks. This does not edit saves
or Pokemon data. Full end-to-end gameplay replay remains to be verified.

Ten pure-Python parser/policy assertions passed, as did Python compilation. The macOS input, Vision OCR, screenshot and route replay paths have not been executed in the development environment. This is a first-run prototype, not a validated unattended trainer. A native read-only state bridge would be more robust than OCR once the actual input and field/battle state owners in your current checkout can be inspected.
