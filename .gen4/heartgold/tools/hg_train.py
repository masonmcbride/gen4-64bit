"""Native HeartGold Silicon LLDB automation."""
import lldb
import pathlib
import re
import subprocess
import traceback

ROOT = pathlib.Path.home() / 'w/cs/fun/heartgold-silicon'
ACTIVE = []
RUN = {}
NAMES = {214: 'Heracross', 21: 'Spearow', 190: 'Aipom'}


def report(s):
    print(s)
    try:
        subprocess.run(['pbcopy'], input=s.encode(), check=True)
    except Exception as e:
        print('Clipboard:', e)


def target(debugger):
    t = debugger.GetSelectedTarget()
    if not t.IsValid() or t.GetProcess().GetState() != lldb.eStateStopped:
        raise RuntimeError('Pause the running game in LLDB first.')
    return t


def address(t, name):
    contexts = t.FindFunctions(name)
    addresses = set()
    for i in range(contexts.GetSize()):
        c = contexts.GetContextAtIndex(i)
        f = c.GetFunction()
        a = f.GetStartAddress() if f.IsValid() else c.GetSymbol().GetStartAddress()
        x = a.GetLoadAddress(t)
        if x != lldb.LLDB_INVALID_ADDRESS:
            addresses.add(x)
    if len(addresses) != 1:
        raise RuntimeError(f'Expected exactly one executable symbol: {name}: {addresses}')
    return addresses.pop()


def frame(t):
    f = t.GetProcess().GetSelectedThread().GetSelectedFrame()
    if not f.IsValid():
        raise RuntimeError('No selected frame.')
    return f


def read(t, a, size):
    if not a:
        raise RuntimeError('Null address')
    e = lldb.SBError()
    v = t.GetProcess().ReadUnsignedFromMemory(a, size, e)
    if not e.Success():
        raise RuntimeError(str(e))
    return v


def call(t, name, ret, types='', args=''):
    a = address(t, name)
    opt = lldb.SBExpressionOptions()
    opt.SetIgnoreBreakpoints(True)
    opt.SetUnwindOnError(True)
    opt.SetTimeoutInMicroSeconds(2000000)
    v = frame(t).EvaluateExpression(
        f'(({ret} (*)({types or "void"})){a:#x})({args})', opt
    )
    if not v.GetError().Success():
        raise RuntimeError(f'{name}: {v.GetError()}')
    return v.GetValueAsUnsigned()


def fields():
    txt = (
        ROOT / 'upstream/pokeheartgold/include/constants/pokemon.h'
    ).read_text()
    return {
        k: int(v)
        for k, v in re.findall(
            r'^\s*#define\s+MON_DATA_(\w+)\s+(\d+)\b',
            txt, re.M
        )
    }


def mondata(t, mon, field, fs):
    if not mon:
        raise RuntimeError('Null Pokemon pointer')
    return call(
        t, 'GetMonData', 'unsigned int',
        'void *, int, void *',
        f'(void *){mon:#x}, {fs[field]}, (void *)0'
    )


def first_mon(t, party):
    if not party:
        raise RuntimeError('Null party pointer')
    count = call(
        t, 'Party_GetCount', 'int',
        'void *', f'(void *){party:#x}'
    )
    if not 1 <= count <= 6:
        raise RuntimeError(f'Unexpected party size: {count}')
    return call(
        t, 'Party_GetMonByIndex', 'void *',
        'void *, int', f'(void *){party:#x}, 0'
    )


def snapshot(t):
    f = frame(t)
    launch = f.GetPC() == address(t, 'Battle_LaunchApp')
    setup = f.FindRegister('x1').GetValueAsUnsigned() if launch else 0

    fs = fields()
    save = call(t, 'SaveData_Get', 'void *')

    if not save:
        raise RuntimeError('No save data')

    party = call(
        t, 'SaveArray_Party_Get', 'void *',
        'void *', f'(void *){save:#x}'
    )

    mon = first_mon(t, party)

    keys = (
        'SPECIES', 'LEVEL', 'HP', 'MAX_HP',
        'MOVE1', 'MOVE1_PP', 'STATUS',
        'HELD_ITEM', 'POKERUS',
        'HP_EV', 'ATK_EV', 'DEF_EV',
        'SPEED_EV', 'SPATK_EV', 'SPDEF_EV'
    )

    d = {k: mondata(t, mon, k, fs) for k in keys}
    d['pointer'] = mon
    d['enemy'] = None

    if launch:
        if not setup:
            raise RuntimeError('Null BattleSetup')

        d['battle_type'] = read(t, setup, 4)

        if d['battle_type'] == 0:
            player = first_mon(t, read(t, setup + 8, 8))
            enemy = first_mon(t, read(t, setup + 16, 8))

            d['battle_lead'] = mondata(t, player, 'SPECIES', fs)
            d['enemy'] = mondata(t, enemy, 'SPECIES', fs)
            d['enemy_level'] = mondata(t, enemy, 'LEVEL', fs)

    return d


def describe(d):
    lines = [
        f"Lead: {NAMES.get(d['SPECIES'], d['SPECIES'])} "
        f"Lv {d['LEVEL']} @ {d['pointer']:#x}",

        f"HP {d['HP']}/{d['MAX_HP']} | "
        f"move 1 ID {d['MOVE1']} | "
        f"PP {d['MOVE1_PP']} | status {d['STATUS']}",

        f"Held item ID {d['HELD_ITEM']} | "
        f"Pokerus byte {d['POKERUS']}",

        'EVs: ' + ', '.join(
            f'{k}={d[k]}' for k in (
                'HP_EV', 'ATK_EV', 'DEF_EV',
                'SPEED_EV', 'SPATK_EV', 'SPDEF_EV'
            )
        )
    ]

    if 'battle_type' in d:
        lines.append(f"Battle type: {d['battle_type']}")

    if d['enemy'] is not None:
        lines.append(
            f"Opponent: {NAMES.get(d['enemy'], d['enemy'])} "
            f"Lv {d['enemy_level']} (species {d['enemy']})"
        )

        lines.append(f"Battle lead species: {d['battle_lead']}")

        k = {
            214: 'ATK_EV',
            21: 'SPEED_EV',
            190: 'SPEED_EV'
        }.get(d['enemy'])

        lines.append(
            'Policy: ' +
            ('FIGHT candidate' if k and d[k] < 252
             else 'FLEE / manual control')
        )

    return '\n'.join(lines)


def clear(t, delete=False):
    for n in ACTIVE[:]:
        b = t.FindBreakpointByID(n)
        if b.IsValid():
            if delete:
                t.BreakpointDelete(n)
            else:
                b.SetEnabled(False)

    if delete:
        ACTIVE.clear()


def finish(f, msg):
    clear(f.GetThread().GetProcess().GetTarget())
    report(msg)
    return True


def pulse(f, bp_loc, internal_dict):
    try:
        t = f.GetThread().GetProcess().GetTarget()
        RUN['polls'] += 1

        if RUN['polls'] > RUN['limit']:
            return finish(
                f,
                f"AUTO: poll budget reached; "
                f"{RUN['presses']} A presses. "
                "Inspect game before continuing."
            )

        if (RUN['polls'] - 1) % 12 == 0:
            p = f.GetThread().GetProcess()

            a = (
                f.FindRegister('x9').GetValueAsUnsigned()
                + 0x88
            )

            if a != RUN['field']:
                raise RuntimeError(
                    f'Unexpected simulated input address: {a:#x}'
                )

            old = read(t, a, 4)
            e = lldb.SBError()

            size = p.WriteMemory(
                a, (old | RUN.get('button', 1)).to_bytes(4, 'little'), e
            )

            if not e.Success() or size != 4:
                raise RuntimeError(f'Input write: {e}')

            RUN['presses'] += 1

        return False

    except Exception:
        return finish(f, traceback.format_exc())


def boundary(f, bp_loc, internal_dict):
    return finish(
        f,
        f"AUTO: stopped at {RUN['boundary']}; "
        f"{RUN['presses']} A presses. "
        "Run hg-status or inspect screen."
    )


def arm(t, limit, stop_name):
    clear(t, True)

    if not 12 <= limit <= 1800:
        raise RuntimeError('Poll budget must be 12–1800.')

    a = address(t, 'ReadKeypadAndTouchpad') + 68

    # Verify the ARM64 instructions:
    # ldr w8, [x9, #0x88]
    # orr w8, w0, w8

    if (
        read(t, a, 4) != 0xb9408928
        or read(t, a + 4, 4) != 0x2a080008
    ):
        raise RuntimeError(
            'Input instruction fingerprint changed; '
            're-disassemble before using.'
        )

    main = t.GetModuleAtIndex(0)
    sym = main.FindSymbol('gSystem')

    if not sym.IsValid():
        raise RuntimeError('gSystem symbol missing')

    gs = sym.GetStartAddress().GetLoadAddress(t)

    if gs in (0, lldb.LLDB_INVALID_ADDRESS):
        raise RuntimeError('gSystem not loaded')

    RUN.update(
        polls=0,
        presses=0,
        limit=limit,
        field=gs + 0x88,
        boundary=stop_name
    )

    try:
        for addr, cb in (
            (a, pulse),
            (address(t, stop_name), boundary)
        ):
            b = t.BreakpointCreateByAddress(addr)
            ACTIVE.append(b.GetID())

            if b.GetNumLocations() != 1:
                raise RuntimeError(
                    'Breakpoint did not resolve uniquely'
                )

            b.SetScriptCallbackFunction(
                __name__ + '.' + cb.__name__
            )

    except Exception:
        clear(t, True)
        raise


def guard(d):
    if d['SPECIES'] != 214 or d['MOVE1'] != 30:
        raise RuntimeError(
            'Expected Heracross as lead with Horn Attack first.'
        )


    if (
        d['MAX_HP'] <= 0
        or d['HP'] * 4 < d['MAX_HP'] * 3
        or d['MOVE1_PP'] < 5
        or d['STATUS']
    ):
        raise RuntimeError(
            'Heal first: requires >=75% HP, '
            '>=5 PP, and no status.'
        )

    if d['ATK_EV'] >= 252 and d['SPEED_EV'] >= 252:
        raise RuntimeError('Attack and Speed training complete.')


def hg_status(debugger, command, result, internal_dict):
    try:
        report(describe(snapshot(target(debugger))))
    except Exception:
        report(traceback.format_exc())


def hg_seek(debugger, command, result, internal_dict):
    try:
        t = target(debugger)
        d = snapshot(t)

        if 'battle_type' in d:
            raise RuntimeError('Already at battle launch.')

        guard(d)

        arm(
            t,
            int(command.strip() or '600'),
            'Battle_LaunchApp'
        )

        report(
            describe(d) +
            '\nArmed encounter search. '
            'Type continue; watch the game.'
        )

    except Exception:
        report(traceback.format_exc())


def hg_fight(debugger, command, result, internal_dict):
    try:
        t = target(debugger)

        if command.strip() != 'confirm':
            raise RuntimeError(
                'Use hg-fight confirm only while supervising.'
            )

        d = snapshot(t)
        guard(d)

        k = {
            214: 'ATK_EV',
            21: 'SPEED_EV',
            190: 'SPEED_EV'
        }.get(d['enemy'])

        if (
            not k
            or d[k] >= 252
            or d.get('battle_lead') != 214
            or not 1 <= d.get('enemy_level', 0) <= 5
        ):
            raise RuntimeError(
                'Not an approved low-level EV encounter. '
                'Control manually.'
            )

        total = sum(
            d[x] for x in (
                'HP_EV', 'ATK_EV', 'DEF_EV',
                'SPEED_EV', 'SPATK_EV', 'SPDEF_EV'
            )
        )

        if (
            d[k] + (8 if k == 'ATK_EV' else 4) > 252
            or total > 502
        ):
            raise RuntimeError(
                'Near EV cap; finish manually '
                'to avoid overshooting.'
            )

        arm(t, 1200, 'Battle_Exit')

        report(
            describe(d) +
            '\nArmed one supervised battle. '
            'Type continue; watch menus. '
            'Stops at Battle_Exit or poll cap.'
        )

    except Exception:
        report(traceback.format_exc())


def hg_stop(debugger, command, result, internal_dict):
    try:
        clear(target(debugger), True)
        report('HeartGold automation breakpoints removed.')
    except Exception:
        report(traceback.format_exc())


def __lldb_init_module(debugger, internal_dict):
    for name in ('status', 'seek', 'fight', 'stop'):
        debugger.HandleCommand(
            f'command script add -f {__name__}.hg_{name} hg-{name}'
        )

    print(
        'HeartGold commands: '
        'hg-status, hg-seek, hg-fight confirm, hg-stop'
    )


def hg_train(debugger, command, result, internal_dict):
    log = []
    t = None
    old_async = debugger.GetAsync()

    def say(msg):
        log.append(msg)
        print(msg, flush=True)

    def advance(limit, boundary_name):
        arm(t, limit, boundary_name)
        error = t.GetProcess().Continue()

        if not error.Success():
            raise RuntimeError(str(error))

        if t.GetProcess().GetState() != lldb.eStateStopped:
            raise RuntimeError('Game no longer stopped.')

        if frame(t).GetPC() != address(t, boundary_name):
            raise RuntimeError(
                'Unexpected stop or input budget exhausted. '
                'Inspect the game.'
            )

    try:
        t = target(debugger)
        clear(t, True)
        debugger.SetAsync(False)

        limit = int(command.strip() or '3')

        if not 1 <= limit <= 200:
            raise RuntimeError('Expected 1–200 victories.')

        address(t, 'Battle_LaunchApp')
        address(t, 'WildEncounter_Delete')

        wins = 0

        while wins < limit:
            d = snapshot(t)

            say(
                f"[TRAIN] Lv {d['LEVEL']} | "
                f"ATK {d['ATK_EV']}/252 | "
                f"SPD {d['SPEED_EV']}/252 | "
                f"HP {d['HP']}/{d['MAX_HP']} | "
                f"PP {d['MOVE1_PP']}"
            )

            if d['ATK_EV'] >= 252 and d['SPEED_EV'] >= 252:
                say('[TRAIN] Attack and Speed complete.')
                break

            if 'battle_type' not in d:
                d = prepare_round(t, d, say)

            guard(d)

            if d['HELD_ITEM'] != 215 or d['POKERUS']:
                raise RuntimeError(
                    'Expected Macho Brace without Pokerus.'
                )

            if 'battle_type' not in d:
                say('[TRAIN] Headbutting...')
                advance(1800, 'Battle_LaunchApp')
                d = snapshot(t)

            guard(d)

            enemy = d.get('enemy')

            policy = {
                214: ('ATK_EV', 4),
                21: ('SPEED_EV', 2),
                190: ('SPEED_EV', 2)
            }

            if enemy not in policy:
                raise RuntimeError(
                    f'Unwanted opponent: {enemy}. '
                    'Flee manually.'
                )

            key, gain = policy[enemy]

            if (
                d.get('battle_lead') != 214
                or not 1 <= d.get('enemy_level', 0) <= 5
                or d[key] + gain > 252
            ):
                raise RuntimeError(
                    'Encounter outside safe training policy.'
                )

            say(
                f"[TRAIN] Fighting {NAMES[enemy]} "
                f"Lv {d['enemy_level']}..."
            )

            before = d[key]

            advance(1800, 'WildEncounter_Delete')

            after = snapshot(t)

            if after[key] != before + gain:
                raise RuntimeError(
                    f'Unexpected EV result: '
                    f'{before} -> {after[key]}'
                )

            wins += 1

            say(
                f"[TRAIN] Victory {wins}/{limit}. "
                f"{key}: {before} -> {after[key]}"
            )

        say(f'[TRAIN] Finished: {wins} verified victories.')

    except Exception:
        say(traceback.format_exc())

    finally:
        if t is not None:
            clear(t, True)

        debugger.SetAsync(old_async)
        report('\n'.join(log))


_old_init = __lldb_init_module


def __lldb_init_module(debugger, internal_dict):
    _old_init(debugger, internal_dict)

    debugger.HandleCommand(
        f'command script add -f {__name__}.hg_train hg-train'
    )

    print('Autonomous command: hg-train')


# ============================================================
# Native Pokemon Center navigation
# ============================================================

import json

ROUTE_FILE = ROOT / "tools/hg_heal_route.json"

ROUTE = {}

PAD_START = 0x008
PAD_ALLOWED = 0x0f3
MAX_ROUTE_POLLS = 12000


def position(t):
    main = t.GetModuleAtIndex(0)
    sym = main.FindSymbol('sFieldSysPtr')

    if not sym.IsValid():
        raise RuntimeError('sFieldSysPtr symbol missing.')

    a = sym.GetStartAddress().GetLoadAddress(t)
    fs = read(t, a, 8)

    if not fs:
        raise RuntimeError('Field system unavailable.')

    def get(name, ret, ptr):
        return call(
            t, name, ret,
            'void *', f'(void *){ptr:#x}'
        )

    if not get(
        'FieldSystem_IsPlayerMovementAllowed', 'int', fs
    ):
        raise RuntimeError('Overworld movement not available.')

    avatar = get(
        'FieldSystem_GetPlayerAvatar', 'void *', fs
    )

    save = call(t, 'SaveData_Get', 'void *')

    local = get(
        'Save_LocalFieldData_Get', 'void *', save
    )

    location = get(
        'LocalFieldData_GetCurrentPosition',
        'void *', local
    )

    if not avatar or not location:
        raise RuntimeError('Player position unavailable.')

    return [
        read(t, location, 4),
        get('PlayerAvatar_GetXCoord', 'unsigned int', avatar),
        get('PlayerAvatar_GetZCoord', 'unsigned int', avatar),
        get('PlayerAvatar_GetFacingDirection',
            'unsigned int', avatar),
        get('PlayerAvatar_GetState', 'int', avatar)
    ]


def route_poll(f, bp_loc, internal_dict):
    try:
        t = f.GetThread().GetProcess().GetTarget()
        p = t.GetProcess()

        reg = f.FindRegister('w0')
        raw = reg.GetValueAsUnsigned() & 0xfff

        a = (
            f.FindRegister('x9').GetValueAsUnsigned()
            + 0x88
        )

        if a != ROUTE['field']:
            raise RuntimeError('Input address changed.')

        if ROUTE['mode'] == 'record':

            # START marks a checkpoint. Do not pass
            # it through to the original game.
            if raw & PAD_START:
                if not reg.SetValueFromCString('0'):
                    raise RuntimeError('Cannot consume START.')

                if ROUTE['ready']:
                    ROUTE['done'] = True
                    return True

                return False

            ROUTE['ready'] = True

            if raw & ~PAD_ALLOWED:
                raise RuntimeError(
                    'Use only directions, A and B.'
                )

            ROUTE['frames'].append(raw)

            if len(ROUTE['frames']) >= MAX_ROUTE_POLLS:
                raise RuntimeError('Recording limit reached.')

            return False

        # Replay recorded native controller inputs.
        if raw:
            raise RuntimeError(
                'Manual input detected; replay stopped.'
            )

        i = ROUTE['index']

        if i >= len(ROUTE['frames']):
            ROUTE['done'] = True
            return True

        mask = ROUTE['frames'][i]

        if mask:
            old = read(t, a, 4)

            if old:
                raise RuntimeError(
                    'Unexpected existing simulated input.'
                )

            e = lldb.SBError()

            n = p.WriteMemory(
                a, mask.to_bytes(4, 'little'), e
            )

            if not e.Success() or n != 4:
                raise RuntimeError(str(e))

        ROUTE['index'] += 1

        return False

    except Exception:
        ROUTE['error'] = traceback.format_exc()
        return True


def route_encounter(f, bp_loc, internal_dict):
    ROUTE['error'] = 'Unexpected battle during healing trip.'
    return True


def route_io(t, mode, frames=None):
    clear(t, True)

    a = address(t, 'ReadKeypadAndTouchpad') + 68

    if (
        read(t, a, 4) != 0xb9408928
        or read(t, a + 4, 4) != 0x2a080008
    ):
        raise RuntimeError('Input fingerprint changed.')

    sym = t.GetModuleAtIndex(0).FindSymbol('gSystem')

    if not sym.IsValid():
        raise RuntimeError('gSystem unavailable.')

    gs = sym.GetStartAddress().GetLoadAddress(t)

    if gs in (0, lldb.LLDB_INVALID_ADDRESS):
        raise RuntimeError('Invalid gSystem address.')

    ROUTE.clear()

    ROUTE.update(
        mode=mode,
        frames=list(frames or []),
        index=0,
        ready=False,
        done=False,
        error=None,
        field=gs + 0x88
    )

    dbg = lldb.debugger
    old_async = dbg.GetAsync()

    try:
        dbg.SetAsync(False)

        for addr, callback in (
            (a, route_poll),
            (address(t, 'Battle_LaunchApp'), route_encounter)
        ):
            b = t.BreakpointCreateByAddress(addr)
            ACTIVE.append(b.GetID())

            if b.GetNumLocations() != 1:
                raise RuntimeError(
                    'Route breakpoint unresolved.'
                )

            b.SetScriptCallbackFunction(
                __name__ + '.' + callback.__name__
            )

        e = t.GetProcess().Continue()

        if not e.Success():
            raise RuntimeError(str(e))

        if ROUTE['error']:
            raise RuntimeError(ROUTE['error'])

        if (
            not ROUTE['done']
            or t.GetProcess().GetState() != lldb.eStateStopped
            or frame(t).GetPC() != a
        ):
            raise RuntimeError('Unexpected route interruption.')

        return list(ROUTE['frames'])

    finally:
        clear(t, True)
        dbg.SetAsync(old_async)


def fully_healed(d):
    return (
        d['SPECIES'] == 214
        and d['HP'] == d['MAX_HP']
        and d['MOVE1'] == 30
        and d['MOVE1_PP'] >= 25
        and d['STATUS'] == 0
    )


def ev_vector(d):
    return tuple(
        d[k] for k in (
            'HP_EV', 'ATK_EV', 'DEF_EV',
            'SPEED_EV', 'SPATK_EV', 'SPDEF_EV'
        )
    )


def hg_teach(debugger, command, result, internal_dict):
    try:
        t = target(debugger)

        route_io(t, 'replay', [0] * 60)

        tree = position(t)
        before = snapshot(t)

        if before['SPECIES'] != 214:
            raise RuntimeError('Heracross must be the lead.')

        print(f'[TEACH] Tree position: {tree}', flush=True)

        print(
            '[TEACH] Walk to the Pokemon Center, '
            'heal normally, finish all dialogue, '
            'then press DS START at the nurse.',
            flush=True
        )

        outbound = route_io(t, 'record')

        nurse = position(t)
        healed = snapshot(t)

        if nurse[0] == tree[0]:
            raise RuntimeError('Center map did not change.')

        if not fully_healed(healed):
            raise RuntimeError('Healing not verified.')

        if ev_vector(before) != ev_vector(healed):
            raise RuntimeError('EVs changed during recording.')

        print(
            '[TEACH] Release START. Walk back to the '
            'exact tree position, face the tree, '
            'stand still, then press DS START again.',
            flush=True
        )

        inbound = route_io(t, 'record')

        if position(t) != tree:
            raise RuntimeError(
                'Return position differs from starting position.'
            )

        if not fully_healed(snapshot(t)):
            raise RuntimeError('Unexpected damage on return.')

        data = {
            'tree': tree,
            'nurse': nurse,
            'outbound': outbound,
            'inbound': inbound
        }

        tmp = ROUTE_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(data))
        tmp.replace(ROUTE_FILE)

        report(
            '[TEACH] Healing route saved.\n'
            f'Outbound: {len(outbound)} input polls\n'
            f'Inbound: {len(inbound)} input polls\n'
            f'File: {ROUTE_FILE}\n'
            'Ready for hg-train.'
        )

    except Exception:
        report(traceback.format_exc())


def load_heal_route():
    if not ROUTE_FILE.exists():
        raise RuntimeError('Run hg-teach once first.')

    data = json.loads(ROUTE_FILE.read_text())

    for key in ('outbound', 'inbound'):
        seq = data[key]

        if not 1 <= len(seq) <= MAX_ROUTE_POLLS:
            raise RuntimeError('Invalid route length.')

        if any(
            type(x) is not int or x < 0 or x & ~PAD_ALLOWED
            for x in seq
        ):
            raise RuntimeError('Invalid route inputs.')

    return data


def prepare_round(t, d, say):
    if d['SPECIES'] != 214 or d['MOVE1'] != 30:
        raise RuntimeError('Unexpected lead or first move.')

    route = load_heal_route()

    # Allow battle teardown and field tasks to finish.
    try:
        route_io(t, 'replay', [0] * 60)
    except RuntimeError as e:
        if (
            str(e) == 'Unexpected battle during healing trip.'
            and t.GetProcess().GetState() == lldb.eStateStopped
            and frame(t).GetPC() == address(t, 'Battle_LaunchApp')
        ):
            say('[TRAIN] Pending encounter detected.')
            return snapshot(t)
        raise

    if position(t) != route['tree']:
        raise RuntimeError(
            'Not at the recorded tree position.'
        )

    d = snapshot(t)

    needs_heal = (
        d['HP'] * 4 <= d['MAX_HP'] * 3
        or d['MOVE1_PP'] <= 5
        or d['STATUS'] != 0
    )

    if not needs_heal:
        return d

    say(
        f"[HEAL] HP {d['HP']}/{d['MAX_HP']} | "
        f"PP {d['MOVE1_PP']} | "
        f"status {d['STATUS']}"
    )

    say('[HEAL] Walking to Pokemon Center...')

    route_io(t, 'replay', route['outbound'])

    if position(t) != route['nurse']:
        raise RuntimeError(
            'Failed to reach recorded nurse position.'
        )

    healed = snapshot(t)

    if not fully_healed(healed):
        raise RuntimeError('Healing failed verification.')

    if ev_vector(healed) != ev_vector(d):
        raise RuntimeError('Unexpected EV change during healing.')

    say(
        f"[HEAL] Verified HP {healed['HP']}/"
        f"{healed['MAX_HP']} | PP {healed['MOVE1_PP']}"
    )

    say('[HEAL] Returning to Headbutt tree...')

    route_io(t, 'replay', route['inbound'])

    if position(t) != route['tree']:
        raise RuntimeError('Failed to return to tree.')

    after = snapshot(t)

    if (
        not fully_healed(after)
        or ev_vector(after) != ev_vector(d)
    ):
        raise RuntimeError(
            'Unexpected Pokemon state after healing trip.'
        )

    say('[HEAL] Back at tree. Resuming training.')

    return after


def __lldb_init_module(debugger, internal_dict):
    for name in (
        'status', 'seek', 'fight', 'stop', 'train', 'teach'
    ):
        debugger.HandleCommand(
            f'command script add -f {__name__}.hg_{name} hg-{name}'
        )

    print('HeartGold automation loaded.')
    print('hg-teach  : record healing trip once')
    print('hg-train  : train and heal automatically')
    print('hg-status : inspect current stats')
    print('hg-stop   : remove automation hooks')


# AUTO_FLEE_V1

import struct

EV_KEYS = (
    'HP_EV', 'ATK_EV', 'DEF_EV',
    'SPEED_EV', 'SPATK_EV', 'SPDEF_EV'
)

TRAIN_POLICY = {
    214: ('ATK_EV', 4),
    21: ('SPEED_EV', 2),
    190: ('SPEED_EV', 2)
}

MAIN_MENUS = {1, 2, 3, 4, 7, 8}
CHOICE_MENUS = {12, 13, 14, 15, 16, 17}


def battle_menu_changed(f, bp_loc, internal_dict):
    try:
        RUN['menu'] = f.FindRegister(
            'w3'
        ).GetValueAsUnsigned()

        RUN['battle_input'] = f.FindRegister(
            'x2'
        ).GetValueAsUnsigned()

        if RUN['menu'] in CHOICE_MENUS:
            # Stop injecting buttons immediately.
            RUN['button'] = 0
        else:
            RUN['button'] = (
                2 if RUN['action'] == 'flee' else 1
            )

        return False

    except Exception:
        RUN['hook_error'] = traceback.format_exc()
        return True


def battle_menu_input(f, bp_loc, internal_dict):
    try:
        menu = RUN.get('menu')

        if menu in CHOICE_MENUS:
            if menu in (14, 15):
                RUN['pause'] = 'Move-learning prompt.'
            else:
                RUN['pause'] = 'Battle requires a manual decision.'

            return True

        ptr = f.FindRegister('x0').GetValueAsUnsigned()

        if ptr != RUN.get('battle_input'):
            raise RuntimeError('Unexpected BattleInput pointer.')

        if menu in MAIN_MENUS:
            if RUN['action'] == 'flee':
                x, y = 128, 176
            else:
                x, y = 128, 83

        elif menu == 11 and RUN['action'] == 'fight':
            # First move slot: Horn Attack.
            x, y = 64, 52

        elif menu == 11 and RUN['action'] == 'flee':
            raise RuntimeError(
                'Unexpected Fight menu during escape.'
            )

        else:
            return False

        poll = RUN['polls']

        if poll - RUN.get('last_touch', -100) < 12:
            return False

        p = f.GetThread().GetProcess()
        gs = RUN['field'] - 0x88

        # Native gSystem touchscreen input fields:
        # +0x8c: touchX
        # +0x8e: touchY
        # +0x90: touchNew
        data = struct.pack('<HHH', x, y, 1)

        e = lldb.SBError()
        n = p.WriteMemory(gs + 0x8c, data, e)

        if not e.Success() or n != len(data):
            raise RuntimeError(str(e))

        RUN['last_touch'] = poll

        return False

    except Exception:
        RUN['hook_error'] = traceback.format_exc()
        return True


def add_battle_hook(t, name, callback):
    ci = lldb.debugger.GetCommandInterpreter()
    r = lldb.SBCommandReturnObject()

    ci.HandleCommand(
        'breakpoint set '
        '--shlib libheartgold_image_12.dylib '
        f'--name {name} '
        '--skip-prologue false',
        r
    )

    if not r.Succeeded():
        raise RuntimeError(r.GetError())

    b = t.GetBreakpointAtIndex(
        t.GetNumBreakpoints() - 1
    )

    ACTIVE.append(b.GetID())

    if b.GetNumLocations() != 1:
        raise RuntimeError(
            f'Could not uniquely locate {name}.'
        )

    e = b.SetScriptCallbackFunction(
        __name__ + '.' + callback.__name__
    )

    if hasattr(e, 'Success') and not e.Success():
        raise RuntimeError(str(e))


def training_advance(t, boundary_name, action='seek'):
    RUN.clear()

    arm(t, 1800, boundary_name)

    RUN['action'] = action
    RUN['button'] = 2 if action == 'flee' else 1

    if action != 'seek':
        add_battle_hook(
            t,
            'BattleInput_ChangeMenu',
            battle_menu_changed
        )

        add_battle_hook(
            t,
            'BattleInput_CheckTouch',
            battle_menu_input
        )

    e = t.GetProcess().Continue()

    if not e.Success():
        raise RuntimeError(str(e))

    if RUN.get('hook_error'):
        raise RuntimeError(RUN['hook_error'])

    if RUN.get('pause'):
        return False

    if t.GetProcess().GetState() != lldb.eStateStopped:
        raise RuntimeError('Unexpected process state.')

    if frame(t).GetPC() != address(t, boundary_name):
        raise RuntimeError(
            'Unexpected stop or input budget exhausted.'
        )

    return True


def hg_train(debugger, command, result, internal_dict):
    t = None
    log = []
    old_async = debugger.GetAsync()

    def say(msg):
        log.append(msg)
        print(msg, flush=True)

    try:
        t = target(debugger)
        clear(t, True)
        debugger.SetAsync(False)

        limit = int(command.strip() or '200')

        if not 1 <= limit <= 200:
            raise RuntimeError('Expected 1–200 victories.')

        wins = 0
        escapes = 0
        encounters = 0

        while wins < limit:

            d = snapshot(t)

            say(
                f"[TRAIN] Lv {d['LEVEL']} | "
                f"ATK {d['ATK_EV']}/252 | "
                f"SPD {d['SPEED_EV']}/252 | "
                f"HP {d['HP']}/{d['MAX_HP']} | "
                f"PP {d['MOVE1_PP']}"
            )

            if d['ATK_EV'] >= 252 and d['SPEED_EV'] >= 252:
                say('[TRAIN] EV TARGETS COMPLETE.')
                break

            if encounters >= max(30, limit * 10):
                raise RuntimeError('Encounter safety limit reached.')

            if 'battle_type' not in d:
                d = prepare_round(t, d, say)

            guard(d)

            if d['HELD_ITEM'] != 215 or d['POKERUS']:
                raise RuntimeError(
                    'Expected Macho Brace without Pokerus.'
                )

            if 'battle_type' not in d:
                training_advance(t, 'Battle_LaunchApp')
                d = snapshot(t)

            if (
                d.get('battle_type') != 0
                or d.get('battle_lead') != 214
                or not d.get('enemy')
            ):
                raise RuntimeError('Unexpected battle configuration.')

            encounters += 1

            enemy = d['enemy']
            name = NAMES.get(enemy, str(enemy))
            policy = TRAIN_POLICY.get(enemy)

            fight = (
                policy is not None
                and d[policy[0]] + policy[1] <= 252
                and 1 <= d.get('enemy_level', 0) <= 5
                and sum(d[k] for k in EV_KEYS)
                    + policy[1] <= 510
            )

            expected = {k: d[k] for k in EV_KEYS}

            if fight:
                key, gain = policy
                expected[key] += gain

                say(
                    f'[FIGHT] {name} | '
                    f'{key}: {d[key]} -> {expected[key]}'
                )

                action = 'fight'

            else:
                say(f'[FLEE] {name}: unwanted EVs or unsafe encounter.')
                action = 'flee'

            completed = training_advance(
                t, 'WildEncounter_Delete', action
            )

            if not completed:
                reason = RUN.get('pause')
                clear(t, True)

                # Stop once more after the player manually
                # resolves the prompt and finishes the battle.
                b = t.BreakpointCreateByAddress(
                    address(t, 'WildEncounter_Delete')
                )
                b.SetOneShot(True)

                say(f'[PAUSED] {reason}')
                say('[PAUSED] Automation disabled.')
                say('[PAUSED] Type continue and resolve manually.')
                say('[PAUSED] Run hg-train again after battle.')

                return

            after = snapshot(t)

            actual = {k: after[k] for k in EV_KEYS}

            if actual != expected:
                raise RuntimeError(
                    f'Unexpected EV result:\n'
                    f'Expected: {expected}\n'
                    f'Actual:   {actual}'
                )

            if fight:
                wins += 1
                say(f'[TRAIN] Victory {wins}/{limit} verified.')

            else:
                escapes += 1
                say('[FLEE] Escaped. All EVs unchanged.')

        say(
            f'[TRAIN] Finished: {wins} victories, '
            f'{escapes} escapes.'
        )

    except Exception:
        say(traceback.format_exc())

    finally:
        if t is not None:
            clear(t, True)

        debugger.SetAsync(old_async)

        subprocess.run(
            ['pbcopy'],
            input='\n'.join(log).encode()
        )
