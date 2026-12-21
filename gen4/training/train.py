"""Start an EV routine in the native game, or inspect an offline route."""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile

import heartgold as hg
from routine import DIRECTIONS, NoLoop, Routine, Stop, World, approved, remaining


class SproutWorld(World):
    """Train a low-level Water type without fighting Route 38's Raticate."""

    def encounter_tables(self, period, left):
        # Keep all exits and healing paths available. Only restrict the patrol.
        night = hg.PERIODS[period] == "nite"
        if left is None or left[hg.STATS.index("speed")] or (night and left[hg.STATS.index("spatk")]):
            zone = "SPROUT_TOWER_2F"
        elif not night:
            zone = "ROUTE_32"  # Mareep and Hoppip near Violet
        else:
            zone = "ROUTE_34"  # Drowzee near Goldenrod
        for area, slots in super().encounter_tables(period, left):
            if self.data["maps"][area] == zone:
                yield area, slots


def spread(text):
    values = [None] * len(hg.STATS)
    for pair in text.split(","):
        stat, _, amount = pair.lower().partition("=")
        if stat not in hg.STATS or not amount.isdecimal() or int(amount) > 255:
            raise argparse.ArgumentTypeError(f"Use stat=0..255 for {', '.join(hg.STATS)}")
        index = hg.STATS.index(stat)
        if values[index] is not None:
            raise argparse.ArgumentTypeError(f"Duplicate stat {stat}")
        values[index] = int(amount)
    if sum(n or 0 for n in values) > 510:
        raise argparse.ArgumentTypeError("Total EVs cannot exceed 510")
    return tuple(values)


def preview(world, args):
    world.avoid_trainers()
    current = [n or 0 for n in args.current]
    left = remaining(args.target, current)
    allowed = approved(world.data, left, hg.gain, hg.MACHO_BRACE if args.macho_brace else args.item, args.pokerus)
    start = world.locate(args.start)
    fly = 0
    towns = {world.data["maps"][str(world.tiles[node][0])]: i for i, node in world.landings.items()}
    for town in args.visited or []:
        if town not in towns:
            raise Stop(f"Unknown Fly destination {town}. Choose from {', '.join(towns)}")
        fly |= 1 << towns[town]
    route = hg.PERIODS.index(args.time), allowed, args.max_level or 25, left, fly
    approach = [start]
    try:
        plan = world.plan(start, *route)
    except NoLoop:
        # Match live navigation when an indoor start needs an outdoor Fly tile.
        approach = world.exit_path(start) if fly else []
        if len(approach) < 2:
            raise
        plan = world.plan(approach[-1], *route)
    print(f"From {world.describe(start)}")
    if len(approach) > 1:
        print(f"Walk {len(approach)-1} steps outside to {world.describe(approach[-1])}.")
    print(world.summary(plan))
    if args.script:
        def walk(path, flight=None, origin=None):
            actions = []
            if flight:
                actions.append(dict(pos=world.tiles[origin], action=f"fly:{flight}", landing=world.tiles[path[0]]))
            return actions + [{"pos": world.tiles[n], "action": DIRECTIONS[world.edges[n][d]]}
                              for n, d in zip(path, path[1:])]
        script = dict(approach=walk(approach) + walk(plan.approach, plan.fly, approach[-1]),
                      patrol=walk([*plan.patrol, plan.patrol[0]]),
                      heal=walk(plan.heal, plan.heal_fly, plan.patrol[0]) + [dict(pos=world.tiles[plan.heal[-1]], action="heal")],
                      back=walk(plan.back), opponents=sorted(world.data["species"][s] for s in plan.opponents))
        with open(args.script, "x") as stream:
            json.dump(script, stream, indent=2)
            stream.write("\n")


KEYS = {"wait": 0, "a": 1, "b": 2, "give_share": 3, "right": 16, "left": 32, "up": 64, "down": 128}
KEYS.update({f"fly:{i}": 128 + i for i in range(1, 25)})


def serve(connection, routine):
    with connection.makefile("rb") as stream:
        for line in stream:
            try:
                action = routine.step(json.loads(line))
            except Stop as reason:
                print(reason, flush=True)
                return
            connection.sendall(bytes([KEYS[action]]))
    print("Game disconnected. Automation stopped.", flush=True)


def play(routine):
    if sys.platform != "darwin":
        raise Stop("Live control requires the macOS HeartGold build")
    # The shell launcher may close inherited descriptors. Use a private,
    # short-lived socket in a mode-0700 directory, with no network listener.
    scratch = hg.ROOT / "build/tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as directory, socket.socket(socket.AF_UNIX) as server:
        path = directory + "/input"
        server.bind(path)
        server.listen(1)
        server.settimeout(0.5)
        lead = routine.world.data["species"][routine.species]
        env = dict(os.environ, HEARTGOLD_EV_SOCKET=path, HEARTGOLD_EV_LEAD=str(routine.species))
        if routine.pineco:
            env.update(HEARTGOLD_EV_PINECO="1", HEARTGOLD_EV_FAST="1")
        if routine.fly:
            env["HEARTGOLD_EV_FLY"] = "1"
        if routine.brace:
            env["HEARTGOLD_EV_BRACE"] = "1"
            print(f"Give {lead} the Macho Brace. The routine waits until it is equipped.", flush=True)
        print(f"Continue your save, put {lead} in slot 1 and release the controls on foot. "
              "Press a button or touch to stop.", flush=True)
        game = subprocess.Popen([hg.ROOT / "run_cmd", "heartgold"], cwd=hg.ROOT, env=env)
        while game.poll() is None:
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            with connection:
                serve(connection, routine)
            break
        return game.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--species", type=str.upper,
                        help="required party lead (default Raikou, Staryu with --sprout or --pineco)")
    presets = parser.add_mutually_exclusive_group()
    presets.add_argument("--pineco", action="store_true",
                         help="give Impish Pineco the Exp. Share and use Staryu to train HP, Defense and Sp. Def")
    presets.add_argument("--sprout", action="store_true",
                        help="train Staryu from Sprout Tower with Macho Brace, slot 1 and Fly. "
                             "Declines new moves and flees roamers")
    parser.add_argument("--target", type=spread,
                        help="final EVs, e.g. speed=252,spatk=252,spdef=4. Unlisted stats stay fixed")
    parser.add_argument("--max-level", type=int, help="maximum opponent level (default lead level minus 5)")
    parser.add_argument("--move", type=int, choices=range(1, 5), help="use only this move slot")
    parser.add_argument("--macho-brace", action="store_true", help="require the lead to hold a Macho Brace")
    parser.add_argument("--fly", action="store_true", help="use the party's Fly move when it saves time")
    parser.add_argument("--index", action="store_true", help="rebuild the coordinate index and exit")
    group = parser.add_argument_group("offline route preview")
    group.add_argument("--start", nargs=3, metavar=("MAP", "X", "Z"), type=int, help="preview without launching")
    group.add_argument("--current", type=spread, default=(0,) * 6)
    group.add_argument("--time", choices=hg.PERIODS, default="day")
    group.add_argument("--item", type=int, default=0, help="held item ID")
    group.add_argument("--visited", nargs="+", type=str.upper, help="available Fly towns for preview, e.g. OLIVINE GOLDENROD")
    group.add_argument("--pokerus", action="store_true")
    group.add_argument("--script", help="write preview actions to a new JSON file")
    args = parser.parse_args()
    if args.pineco:
        if args.species not in (None, "STARYU") or args.macho_brace or args.item:
            parser.error("--pineco uses a Staryu lead and an Exp. Share on Pineco")
        args.species = "STARYU"
        args.fly = args.fly or not args.start
        args.max_level = 12 if args.max_level is None else args.max_level
        args.target = args.target or spread("hp=252,def=252,spdef=4")
    else:
        args.target = args.target or spread("spatk=252,speed=252,spdef=4")
    if args.sprout:
        args.species = args.species or "STARYU"
        if not args.start:
            args.move = args.move or 1
            args.fly = True
        args.max_level = 12 if args.max_level is None else args.max_level
        args.macho_brace = True
        if any(n and stat not in ("speed", "spatk", "spdef") for stat, n in zip(hg.STATS, args.target)):
            parser.error("--sprout supports only speed, spatk and spdef")
    else:
        args.species = args.species or "RAIKOU"
    if args.max_level is not None and not 1 <= args.max_level <= 100:
        parser.error("--max-level must be between 1 and 100")
    if args.item and args.macho_brace:
        parser.error("choose --item or --macho-brace")
    if args.start and args.fly and not args.visited:
        parser.error("preview Fly with --visited followed by unlocked towns")
    if not args.start and (args.script or args.item or args.visited or args.pokerus or any(args.current) or args.time != "day"):
        parser.error("preview settings require --start MAP X Z")
    if args.start and args.move:
        parser.error("--move requires the live party")
    data = hg.load_world(args.index)
    if args.index:
        print(f"{len(data['rows'])} tiles with a route to one of {len(data['nurses'])} nurses in {hg.CACHE}")
        return 0
    if args.species not in data["species"][1:]:
        parser.error(f"Unknown species {args.species}")
    world = SproutWorld(data) if args.sprout else World(data)
    if args.start:
        preview(world, args)
        return 0
    if args.sprout:
        print(f"Sprout Tower will use slot {args.move}, decline new moves and flee roamers. Save manually when done.")
    if args.pineco:
        print("Training Impish Pineco via Exp. Share. Staryu also earns EVs until its cap. "
              "Fast-forwarding battles and travel. Existing moves stay. Save manually when done.", flush=True)
    routine = Routine(world, hg, data["species"].index(args.species), args.target,
                      args.move - 1 if args.move else None, args.max_level,
                      log=lambda line: print(line, flush=True), fly=args.fly, brace=args.macho_brace,
                      keep_moves=args.sprout or args.pineco, flee_roamers=args.sprout or args.pineco,
                      pineco=args.pineco)
    return play(routine)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Stop, OSError) as error:
        sys.exit(str(error))
