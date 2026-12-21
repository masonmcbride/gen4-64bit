"""Compile the local HeartGold checkout into a directed walking graph."""
import gzip
import json
import re
import struct
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "upstream/pokeheartgold"
FIELD = SOURCE / "files/fielddata"
MATRICES = FIELD / "mapmatrix/map_matrix"
EVENTS = FIELD / "eventdata/zone_event"
ENCOUNTERS = FIELD / "encountdata/gs_enc_data.json"
LAND = SOURCE / "files/a/0/6/5"
PERSONAL = SOURCE / "files/poketool/personal/personal.json"
MOVES = SOURCE / "files/poketool/waza/waza_tbl.narc"
HEADERS = SOURCE / "src/data/map_headers.h"
SPAWNS = SOURCE / "src/spawn_warp.c"
CONSTANTS = SOURCE / "include/constants"
CACHE = ROOT / "build/training/heartgold.json.gz"

STATS = ("hp", "atk", "def", "speed", "spatk", "spdef")
MACHO_BRACE = 215
EXP_SHARE = 216
PERIODS = ("morn", "day", "nite")
WEIGHTS = (20, 20, 10, 10, 10, 10, 5, 5, 4, 4, 1, 1)
# Order matches the field engine's facing directions.
DELTAS = ((0, -1), (0, 1), (-1, 0), (1, 0))
GRASS = {2, 3, 5, 8, 11, 37, 114, 119, 123, 166, 167}
# Exclude water, ice, ledges, forced movement and special transitions.
EXCLUDE = {*range(16, 22), 25, 32, 42, *range(56, 60), *range(64, 78), 103, 106, 107}


def members(path):
    data = path.read_bytes()
    if data[:4] != b"NARC" or data[16:20] != b"BTAF":
        raise ValueError(f"Unexpected archive format in {path}")
    names = 16 + struct.unpack_from("<I", data, 20)[0]
    image = names + struct.unpack_from("<I", data, names + 4)[0]
    if data[image:image + 4] != b"GMIF":
        raise ValueError(f"Missing archive image in {path}")
    for i in range(struct.unpack_from("<H", data, 24)[0]):
        start, end = struct.unpack_from("<II", data, 28 + 8 * i)
        yield memoryview(data)[image + 8 + start:image + 8 + end]


def permissions(member):
    # MapLoadManager_ReadSoundplates consumes a variable-length prefix.
    if struct.unpack_from("<I", member)[0] != 2048:
        raise ValueError("Unsupported land permission block")
    size = struct.unpack_from("<H", member, 18)[0]
    return struct.unpack_from("<1024H", member, 20 + size)


def constants(file, prefix):
    return {name: int(number) for name, number in re.findall(
        rf"^#define {prefix}(\w+)\s+(\d+)\b", (CONSTANTS / file).read_text(), re.M)}


def maps():
    ids = constants("maps.h", "MAP_")
    for name, body in re.findall(r"\[MAP_(\w+)\] = \{([^}]+)", HEADERS.read_text()):
        matrix = int(re.search(r"\.matrixId = NARC_map_matrix_map_matrix_(\d+)", body)[1])
        event = re.search(r"\.eventsBank = NARC_zone_event_(\w+)_bin", body)[1]
        bank = re.search(r"\.wildEncounterBank = ENCDATA_(\w+)", body)[1]
        yield ids[name], (name, matrix, json.loads((EVENTS / (event + ".json")).read_text()), bank)


def blocks(data, default):
    width, height, headers, altitudes, name_size = data[:5]
    count = width * height
    offset = 5 + name_size
    owners = struct.unpack_from(f"<{count}H", data, offset) if headers else [default] * count
    offset += count * (2 * headers + altitudes)
    for i, model in enumerate(struct.unpack_from(f"<{count}H", data, offset)):
        if model != 65535 and owners[i] > 1:
            yield i % width, i // width, owners[i], model


def terrain(areas):
    land = list(map(permissions, members(LAND)))
    matrices = {int(p.name[11:15]): p.read_bytes() for p in MATRICES.glob("*.bin")}
    tiles, owners = {}, {}
    for area, (_, matrix, _, _) in areas.items():
        # Matrix zero is shared across both regions. Interior layouts are
        # frequently reused, but each instance has distinct event destinations.
        if not matrix and area:
            continue
        for bx, bz, owner, model in blocks(matrices[matrix], area):
            owners[matrix, bx, bz] = owner
            for i, attr in enumerate(land[model]):
                if not attr & 0x8000 and attr & 255 not in EXCLUDE:
                    tiles[owner, bx * 32 + i % 32, bz * 32 + i // 32] = attr & 255
    return tiles, owners


def with_healing(rows, nurses):
    # Remove disconnected scenery and rooms that have no walking route to
    # any nurse. Keep directed edges so the planner must prove the return.
    incoming = defaultdict(list)
    for i, row in enumerate(rows):
        for dest in row[5::2]:
            incoming[dest].append(i)
    queue = list(nurses)
    indices = dict.fromkeys(queue)
    for node in queue:
        for prev in incoming.get(node, ()):
            if prev not in indices:
                indices[prev] = None
                queue.append(prev)
    indices = {node: i for i, node in enumerate(queue)}
    result = []
    for node in queue:
        row = rows[node]
        edges = [v for d, dst in zip(row[4::2], row[5::2]) if dst in indices for v in (d, indices[dst])]
        result.append(row[:4] + edges)
    return result, [indices[n] for n in nurses]


def walking_graph(areas):
    tiles, owners = terrain(areas)
    ids = {"MAP_" + v[0]: k for k, v in areas.items()}
    nurses, warps, signs, wanderers = [], {}, set(), []
    for area, (name, _, events, _) in areas.items():
        # Facing north at the end of a step auto-reads the sign above.
        signs.update((area, bg["x"], bg["z"] + 1) for bg in events.get("bgs", []) if bg["type"] == 1)
        for obj in events.get("objects", []):
            x, z = obj["x"], obj["z"]
            if ("POKECENTER" in name and obj["spriteId"] == "SPRITE_PCWOMAN1"
                    and obj["eventFlag"] == "FLAG_NOTHING"):
                nurses.append((area, x, z + 2))
            if obj["eventFlag"] == "FLAG_NOTHING" and not obj["xRange"] and not obj["yRange"]:
                tiles.pop((area, x, z), None)
            elif obj["eventFlag"] == "FLAG_NOTHING" and obj["movement"] in (4, 5):
                wanderers.append((area, x, z, obj["xRange"], obj["yRange"]))
        for warp in events.get("warps", []):
            target = ids.get(warp["header"])
            anchors = areas[target][2].get("warps", []) if target is not None else []
            index = warp["anchor"]
            if isinstance(index, int) and 0 <= index < len(anchors):
                other = anchors[index]
                warps[area, warp["x"], warp["z"]] = (target, other["x"], other["z"])

    # A short roaming NPC can block several successive steps. Go around
    # the full range when there is open ground on every side.
    detours = set()
    for area, x, z, rx, rz in wanderers:
        if rx + rz == 1 and all(tiles.get((area, xx, zz)) == 0 and (area, xx, zz) not in warps
                               for xx in range(x-rx-1, x+rx+2) for zz in range(z-rz-1, z+rz+2)):
            for i in (-1, 0, 1):
                detours.add((area, x + rx*i, z + rz*i))

    def landing(dest):
        area, x, z = dest
        # Outside doors and north-facing cave entrances put the player
        # one tile south of the warp after the exit animation.
        return (area, x, z + 1) if dest not in tiles or tiles[dest] == 110 else dest

    numbers = {tile: i for i, tile in enumerate(tiles)}
    rows = []
    # Standing on an exit and stepping *onto* a north warp are different actions.
    exits = {98: 3, 99: 2, 101: 1, 108: 3, 109: 2, 111: 1,
             94: 3, 95: 2, 60: 0, 61: 1}
    for tile, behavior in tiles.items():
        area, x, z = tile
        matrix = areas[area][1]
        edges = []
        for direction, (dx, dz) in enumerate(DELTAS):
            xx, zz = x + dx, z + dz
            owner = owners.get((matrix, xx // 32, zz // 32), area) if not matrix else area
            nxt = (owner, xx, zz)
            if direction == 0 and nxt in signs:
                continue
            if tile in warps and exits.get(behavior) == direction:
                nxt = landing(warps[tile])
            elif nxt in warps and (tiles.get(nxt) in (100, 110, 62) or
                                   (direction == 0 and nxt not in tiles)):
                nxt = landing(warps[nxt])
            if nxt in numbers and nxt not in detours:
                edges.extend((direction, numbers[nxt]))
        rows.append([*tile, int(behavior in GRASS), *edges])
    return with_healing(rows, [numbers[t] for t in nurses if t in numbers])


def fly_points():
    # The map and position come from GetFlyWarpData's table, not the
    # names of the flags (several Johto flags have misleading names).
    ids = constants("maps.h", "MAP_")
    rows = re.findall(r"\{\s*FLYPOINT_([^}]+)\}", SPAWNS.read_text())
    for spawn, row in enumerate(rows, 1):
        fields = [s.strip() for s in row.split(",")]
        if fields[2] == "TRUE" and spawn <= 24:
            yield str(spawn), [ids[fields[7][4:]], int(fields[8]), int(fields[9])]


def trainer_sight(areas):
    # Movement IDs follow gMapObjectMovementCallbacks. For a turning
    # trainer, avoid every direction they can face during a step.
    facings = {2: (0, 1, 2, 3), 6: (0, 2), 7: (0, 3), 8: (1, 2), 9: (1, 3),
               10: (0, 1, 2), 11: (0, 1, 3), 12: (0, 2, 3), 13: (1, 2, 3),
               18: (0, 1, 2, 3), 19: (0, 1, 2, 3), 45: (0, 1), 46: (2, 3)}
    ids = constants("trainers.h", "TRAINER_")
    sight = defaultdict(list)
    for area, (_, _, events, _) in areas.items():
        for obj in events.get("objects", []):
            match = re.fullmatch(r"std_trainer\(TRAINER_(\w+)\)", str(obj["scriptId"]))
            if not match or match[1] not in ids or not 1 <= obj["type"] <= 8:
                continue
            directions = facings.get(obj["movement"], (obj["facingDirection"],))
            for direction in range(4) if obj["type"] == 2 else directions:
                dx, dz = DELTAS[direction]
                for step in range(1, obj["param0"] + 1):
                    sight[str(ids[match[1]])].append([area, obj["x"] + dx * step, obj["z"] + dz * step])
    return dict(sight)


def compile_world():
    areas = dict(maps())
    rows, nurses = walking_graph(areas)
    species = json.loads(PERSONAL.read_text())["baseStats"][:494]
    ids = {"SPECIES_" + mon["species"]: i for i, mon in enumerate(species)}
    banks, rates = {}, {}
    for entry in json.loads(ENCOUNTERS.read_text())["encounters"]:
        land = entry["land"]
        if not land["rate"]:
            continue
        periods = []
        for period in PERIODS:
            slots = []
            for weight, mon in zip(WEIGHTS, land["mons"]):
                name = mon["species"][period]
                if isinstance(name, dict):
                    name = name["HEARTGOLD"]
                level = mon["level"]
                slots.append((ids[name], level["HEARTGOLD"] if isinstance(level, dict) else level, weight))
            periods.append(slots)
        banks[entry["map"]] = periods
        rates[entry["map"]] = land["rate"]
    types = {i: name for name, i in constants("pokemon.h", "TYPE_").items()
             if not name.startswith("MUL_")}
    names = {i: name for name, i in constants("moves.h", "MOVE_").items()}
    moves = [(names[i], row[3], types[row[4]], row[5]) for i, row in enumerate(members(MOVES)) if i in names]
    outdoor = {name for name, body in re.findall(r"\[MAP_(\w+)\] = \{([^}]+)", HEADERS.read_text())
               if ".flyAllowed = TRUE" in body}
    return dict(rows=rows, nurses=nurses, maps={str(k): v[0] for k, v in areas.items()},
                landings=dict(fly_points()), fly_from=[k for k, v in areas.items() if v[0] in outdoor],
                trainers=trainer_sight(areas),
                rates={str(k): rates[v[3]] for k, v in areas.items() if v[3] in rates},
                encounters={str(k): banks[v[3]] for k, v in areas.items() if v[3] in banks},
                species=[m["species"] for m in species],
                yields=[[m[s + "_yield"] for s in STATS] for m in species],
                types=[[t[5:] for t in m["types"]] for m in species], moves=moves)


def gain(base, item, pokerus):
    # Stat order in BattleScript_CalcEffortValues differs from item order.
    power_stat = {289: 1, 290: 2, 291: 4, 292: 5, 293: 3, 294: 0}.get(item)
    multiplier = (2 if pokerus else 1) * (2 if item == MACHO_BRACE else 1)
    return tuple((n + (4 if i == power_stat else 0)) * multiplier for i, n in enumerate(base))


IMMUNE = {"NORMAL": "GHOST", "FIGHTING": "GHOST", "ELECTRIC": "GROUND", "GROUND": "FLYING",
          "PSYCHIC": "DARK", "GHOST": "NORMAL", "POISON": "STEEL"}


def attack(data, frame, foe, slot, ignore_pp=False):
    """Prefer accurate damaging moves, or restrict the choice to one slot."""
    choices = []
    for i, move in enumerate(frame["moves"]):
        if (slot is not None and slot != i) or (not ignore_pp and not frame["pp"][i]):
            continue
        if not 0 < move < len(data["moves"]):
            continue
        name, power, element, accuracy = data["moves"][move]
        if power <= 1 or name in ("SELFDESTRUCT", "EXPLOSION", "FALSE_SWIPE", "U_TURN", "FLING"):
            continue
        if foe and IMMUNE.get(element) in data["types"][foe]:
            continue
        choices.append(((accuracy or 100, power, -i), i))
    return max(choices)[1] if choices else None


def battle_button(frame, slot):
    enabled, x, y = frame["cursor"]
    if frame["menu"] == "keep":
        return "b"
    if frame["menu"] == "confirmkeep":
        return "up" if not enabled or y else "a"
    if frame["menu"] == "command":
        if slot is None:
            if not enabled or y == 0:
                return "down"
            return "right" if x < 1 else "left" if x > 1 else "a"
        if not enabled or y:
            return "left" if enabled and x == 1 else "up"
        return "a"
    if frame["menu"] != "moves" or slot is None:
        return "b"
    if not enabled:
        return "up"
    if y != slot // 2:
        return "down" if y < slot // 2 else "up"
    if x != slot % 2:
        return "right" if x == 0 else "left"
    return "a"


def load_world(refresh=False):
    inputs = [Path(__file__), LAND, PERSONAL, HEADERS, SPAWNS, ENCOUNTERS, MOVES,
              CONSTANTS / "maps.h", CONSTANTS / "pokemon.h", CONSTANTS / "moves.h", CONSTANTS / "trainers.h",
              *MATRICES.glob("*.bin"), *EVENTS.glob("*.json")]
    if not refresh and CACHE.exists() and CACHE.stat().st_mtime_ns > max(p.stat().st_mtime_ns for p in inputs):
        with gzip.open(CACHE, "rt") as stream:
            return json.load(stream)
    data = compile_world()
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(CACHE, "wt", compresslevel=2) as stream:
        json.dump(data, stream, separators=(",", ":"))
    return data
