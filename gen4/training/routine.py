"""Route search and closed-loop EV training over an indexed world."""
from collections import deque
from dataclasses import dataclass

DIRECTIONS = ("up", "down", "left", "right")
# Approximate costs in walking steps (16 frames each at normal speed).
# The native Fly cut-in and landing take about 524 frames.
FLY_COST, KO_COST, RUN_COST, NURSE_COST = 34, 115, 60, 60


class Stop(Exception):
    """Return control to the player without issuing another input."""


class NoLoop(Stop):
    """No farm and return path from this location with the available travel options."""


@dataclass
class Plan:
    approach: list
    patrol: tuple
    heal: list
    back: list
    chance: int
    opponents: set
    fly: int | None = None
    heal_fly: int | None = None


class World:
    def __init__(self, data):
        self.data = data
        self.tiles = [tuple(row[:3]) for row in data["rows"]]
        self.index = {tile: i for i, tile in enumerate(self.tiles)}
        self.edges = [dict(zip(row[5::2], row[4::2])) for row in data["rows"]]
        self.grass = {i for i, row in enumerate(data["rows"]) if row[3]}
        self.nurses = data["nurses"]
        self.landings = {int(key): self.index[tuple(pos)] for key, pos in data.get("landings", {}).items()
                         if tuple(pos) in self.index}
        self.fly_from = set(data.get("fly_from", []))
        self.to_nurse = None

    def locate(self, pos):
        if tuple(pos) not in self.index:
            raise Stop(f"No indexed walking path to a nurse from {pos}")
        return self.index[tuple(pos)]

    def describe(self, node):
        area, x, z = self.tiles[node]
        return f"{self.data['maps'][str(area)]} ({area}, {x}, {z})"

    def block(self, node, dest):
        self.edges[node].pop(dest, None)
        self.to_nurse = None

    def avoid_trainers(self, defeated=0):
        blocked = {self.index[tuple(pos)] for trainer, tiles in self.data.get("trainers", {}).items()
                   if not defeated & (1 << int(trainer)) for pos in tiles if tuple(pos) in self.index}
        for edges in self.edges:
            for dest in blocked.intersection(edges):
                del edges[dest]
        self.to_nurse = None

    @staticmethod
    def search(edges, starts, goal=None):
        queue = list(starts)
        tree = {n: (None, 0) for n in starts}
        for node in queue:
            if node == goal:
                break
            for dest in edges[node]:
                if dest not in tree:
                    tree[dest] = (node, tree[node][1] + 1)
                    queue.append(dest)
        return tree

    @staticmethod
    def trace(tree, node):
        path = []
        while node is not None:
            path.append(node)
            node = tree[node][0]
        return path

    def path(self, start, goal):
        tree = self.search(self.edges, [start], goal)
        return self.trace(tree, goal)[::-1] if goal in tree else []

    def exit_path(self, start):
        tree = self.search(self.edges, [start])
        for node in tree:
            if self.tiles[node][0] in self.fly_from:
                return self.trace(tree, node)[::-1]
        return []

    def healing_paths(self):
        if self.to_nurse is None:
            reverse = [[] for _ in self.edges]
            for src, edges in enumerate(self.edges):
                for dst in edges:
                    reverse[dst].append(src)
            self.to_nurse = self.search(reverse, self.nurses)
        return self.to_nurse

    def flights(self, node, mask):
        if self.tiles[node][0] not in self.fly_from:
            return {}
        return {n: i for i, n in self.landings.items() if mask & (1 << i)}

    def nurse_shortcuts(self, mask):
        healing = self.healing_paths()
        shortcuts = {}
        for i, node in self.landings.items():
            if mask & (1 << i) and node in healing:
                path = self.trace(healing, node)
                nurse = path[-1]
                if nurse not in shortcuts or len(path) < len(shortcuts[nurse][1]):
                    shortcuts[nurse] = i, path
        return shortcuts

    def nurse_trip(self, node, mask, nurse=None):
        tree = self.healing_paths()
        path = self.trace(tree, node) if node in tree else []
        if nurse is not None and (not path or path[-1] != nurse):
            path = self.path(node, nurse)
        flight = None
        cost = len(path) if path else float("inf")
        if self.flights(node, mask):
            for dest, (i, trip) in self.nurse_shortcuts(mask).items():
                if (nurse is None or nurse == dest) and FLY_COST + len(trip) < cost:
                    flight, path, cost = i, trip, FLY_COST + len(trip)
        if not path:
            raise Stop("Cannot reach the nurse")
        return path, flight

    def encounter_tables(self, period, left):
        for area, table in self.data["encounters"].items():
            yield area, table[period]

    def plan(self, start, period, eligible, limit, left=None, fly=0, pp=18):
        """Compare time per useful EV over the next batch of encounters.

        Cap the estimated gains for each stat by the outstanding budget.
        A common encounter worth only the final two EVs shouldn't dominate
        the choice for the entire batch.
        """
        batch = min(pp, 18)
        if left:
            batch = min(batch, max(1, sum(left) / 4))
        scores = {}
        for area, slots in self.encounter_tables(period, left):
            matches = [(species, weight) for species, level, weight in slots
                       if species in eligible and level <= limit]
            if matches:
                chance = sum(w for _, w in matches)
                weighted = [sum(w * eligible[s][i] for s, w in matches)
                            for i in range(len(self.data["yields"][0]))]
                points = sum(min(count * batch / chance, left[i] if left else float("inf"))
                             for i, count in enumerate(weighted))
                # Land encounters roll twice. Reversing after each step
                # raises the first roll towards 80% while walking.
                rate = self.data["rates"][area]
                steps = 2 + 125 / rate
                per_ko = KO_COST + (100 * steps + (100 - chance) * RUN_COST) / chance
                scores[int(area)] = chance, {s for s, _ in matches}, points, per_ko
        if not scores:
            raise Stop("No suitable land encounters. Check remaining EVs, item, time, moves and level limit")
        flights = self.flights(start, fly)
        reached = self.search(self.edges, [start])
        flown = self.search(self.edges, flights) if flights else {}
        healing = self.healing_paths()
        shortcuts = self.nurse_shortcuts(fly)
        choices = []
        for node in self.grass.intersection(healing):
            area = self.tiles[node][0]
            if area not in scores or (node not in reached and node not in flown):
                continue
            for other in self.edges[node]:
                if other in self.grass and self.tiles[other][0] == area and node in self.edges[other]:
                    _, _, points, per_ko = scores[area]
                    walk = reached[node][1] if node in reached else float("inf")
                    air = FLY_COST + flown[node][1] if node in flown else float("inf")
                    back = out = healing[node][1]
                    if shortcuts and area in self.fly_from:
                        shortcut = shortcuts.get(self.trace(healing, node)[-1])
                        if shortcut:
                            out = min(out, FLY_COST + len(shortcut[1]) - 1)
                    cost = min(walk, air) + batch * (per_ko + (out + back + NURSE_COST) / pp)
                    choices.append((cost / points, node, other, air < walk))
                    break
        returns = {}
        for _, node, other, use_fly in sorted(choices):
            heal = self.trace(healing, node)
            nurse = heal[-1]
            if nurse not in returns:
                returns[nurse] = self.search(self.edges, [nurse])
            if node in returns[nurse]:
                approach = self.trace(flown if use_fly else reached, node)[::-1]
                heal, heal_fly = self.nurse_trip(node, fly, nurse)
                return Plan(approach, (node, other), heal, self.trace(returns[nurse], node)[::-1],
                            *scores[self.tiles[node][0]][:2], flights[approach[0]] if use_fly else None, heal_fly)
        raise NoLoop("No reachable farming loop with a nurse and return path for the remaining EVs")

    def summary(self, plan):
        names = ", ".join(self.data["species"][s] for s in sorted(plan.opponents))
        def flight(i):
            return f"Fly to {self.describe(self.landings[i])}. " if i else ""
        return (f"{flight(plan.fly)}Walk {len(plan.approach)-1} steps to {self.describe(plan.patrol[0])}. "
                f"Patrol for {names} ({plan.chance}% of base slots). "
                f"{flight(plan.heal_fly)}Heal at {self.describe(plan.heal[-1])}, "
                f"{len(plan.heal)-1} steps out and {len(plan.back)-1} back.")


def remaining(targets, current):
    # Unspecified stats keep their initial value. No accidental off-stat KOs.
    goal = tuple(value if value is not None else have for value, have in zip(targets, current))
    if sum(goal) > 510:
        raise Stop(f"Targets plus existing EVs exceed 510 ({sum(goal)})")
    left = tuple(want - have for want, have in zip(goal, current))
    if any(n < 0 for n in left):
        raise Stop(f"Existing EVs exceed a target. Current EVs {current}")
    if not any(left):
        raise Stop(f"Training complete. Final EVs {current}")
    return left


def approved(data, left, gain, item, pokerus):
    allowed = {}
    for species, base in enumerate(data["yields"]):
        reward = gain(base, item, pokerus)
        if species and any(reward) and all(n <= budget for n, budget in zip(reward, left)):
            allowed[species] = reward
    return allowed


class Routine:
    """One observation in, one action out. Only the adapter encodes buttons."""
    def __init__(self, world, rules, species, targets, move=None, max_level=None, log=print,
                 *, fly=False, brace=False, keep_moves=False, flee_roamers=False, pineco=False):
        self.world, self.rules, self.log = world, rules, log
        self.species, self.targets, self.move, self.max_level = species, targets, move, max_level
        self.identity = self.last = self.plan = self.signature = self.health = None
        self.pos = self.expected = None
        self.path = deque()
        self.phase = "approach"
        self.ticks = self.stall = self.blocks = self.busy = self.battle = self.idle = 0
        self.nurse_started = False
        self.fly, self.brace = fly, brace
        self.keep_moves = keep_moves
        self.flee_roamers = flee_roamers
        self.flight = self.landing = None
        self.fly_mask = 0
        self.pineco = pineco
        self.recipient = None

    def check_lead(self, frame):
        if frame["species"] != self.species:
            raise Stop(f"Put {self.world.data['species'][self.species]} first in the party")
        if self.identity is not None and self.identity != frame["identity"]:
            raise Stop("Party lead changed")
        if frame["hp"] <= 0:
            raise Stop("Party lead fainted")

    def update(self, frame):
        self.check_lead(frame)
        self.identity = frame["identity"]
        trainee = frame["share"] if self.pineco else frame
        if trainee["level"] >= 100:
            raise Stop("Level 100 cannot earn battle EVs in this game")
        if self.brace and frame["item"] != self.rules.MACHO_BRACE:
            raise Stop("Equip the Macho Brace on the lead before continuing")
        if self.last is None:
            # Freeze all six targets, including stats the user didn't name.
            self.targets = tuple(n if n is not None else v for n, v in zip(self.targets, trainee["ev"]))
            if "defeated" in frame:
                self.world.avoid_trainers(int(frame["defeated"], 16))
            if self.brace:
                self.log(f"Macho Brace equipped. EV multiplier {4 if frame['pokerus'] else 2}x.")
        left = remaining(self.targets, trainee["ev"])
        previous = self.last["share"] if self.last and self.pineco else self.last
        if previous is None or previous["ev"] != trainee["ev"]:
            self.log(f"EVs {trainee['ev']} / {list(self.targets)}")
            self.idle = 0
            self.blocks = 0
        self.last = frame
        self.limit = self.max_level or max(1, frame["level"] - 5)
        allowed = approved(self.world.data, left, self.rules.gain, trainee["item"], trainee["pokerus"])
        self.left = left
        self.allowed = {s: reward for s, reward in allowed.items()
                        if self.rules.attack(self.world.data, frame, s, self.move, ignore_pp=True) is not None}
        if not self.allowed:
            raise Stop("No safe KO with this move and EV bonus. Check held item, Pokérus and remaining EVs")
        # Reconsider the route as the expected useful gains begin to fall.
        signature = self.allowed, frame["period"], self.limit, tuple(min(4, (n + 15) // 16) for n in left)
        if self.signature != signature:
            self.plan = None
            self.signature = signature
        usable = [pp for i, pp in enumerate(frame["pp"]) if (self.move is None or self.move == i)
                  and self.rules.attack(self.world.data, frame, None, i) is not None]
        self.health = (frame["hp"] * 4 < frame["max_hp"] * 3 or frame["status"] or max(usable, default=0) < 3)
        self.pp_budget = max(1, sum(usable) - 2)

    def walk(self, phase, path, flight=None):
        self.phase = phase
        self.path = deque(path[1:])
        self.stall = 0
        self.expected = None
        self.flight = flight

    def field(self, frame):
        if self.pineco:
            self.check_lead(frame)
            trainee = frame.get("share")
            if not trainee or not trainee["hp"] or trainee["level"] >= 100:
                raise Stop("Need a healthy Impish Pineco below level 100")
            if self.recipient is None:
                remaining(self.targets, trainee["ev"])
                self.recipient = trainee["identity"]
                if not trainee["item"]:
                    self.log("Giving the Exp. Share to Impish Pineco.")
                    return "give_share"
            if trainee["identity"] != self.recipient or trainee["item"] != self.rules.EXP_SHARE:
                raise Stop("Exp. Share missing or recipient changed. No held item replaced")
        if self.landing is not None:
            if tuple(frame["pos"]) != self.world.tiles[self.landing]:
                raise Stop(f"Unexpected Fly landing at {frame['pos']}")
            self.pos, self.landing = self.landing, None
            self.stall = 0
        # The avatar can occupy the old map's edge or warp tile briefly
        # before the destination map is active. Don't walk through the fade.
        if self.expected is not None:
            src = self.world.tiles[self.pos]
            dst = self.world.tiles[self.expected]
            dx, dz = self.rules.DELTAS[self.world.edges[self.pos][self.expected]]
            intermediate = (src[0], src[1] + dx, src[2] + dz)
            if intermediate != dst and tuple(frame["pos"]) == intermediate:
                self.stall += 1
                if self.stall > 120:
                    raise Stop("Map transition did not finish")
                return "wait"
        node = self.world.locate(frame["pos"])
        if node != self.pos:
            if node == self.expected:
                self.path.popleft()
            elif self.pos is not None:
                # Some transitions take an extra step after the camera fades.
                if self.world.tiles[node][0] == self.world.tiles[self.pos][0]:
                    raise Stop(f"Unexpected movement to {frame['pos']}")
                self.plan = None
            self.pos = node
            self.stall = 0
            self.expected = None
        mask = frame.get("fly", 0) if self.fly else 0
        if self.last is None and self.fly:
            names = [self.world.data["maps"][str(self.world.tiles[n][0])]
                     for n in self.world.flights(node, mask)]
            self.log(f"{frame.get('badges', '?')} badges. Fly available to {', '.join(names) or 'no destinations here'}.")
        if mask & ~self.fly_mask and self.phase == "approach":
            self.plan = None
        self.fly_mask = mask
        if self.last is None or self.last.get("share") != frame.get("share") or any(self.last[k] != frame[k] for k in
                                    ("species", "identity", "level", "item", "pokerus", "ev",
                                     "period", "moves", "pp", "hp", "max_hp", "status")):
            self.update(frame)
        if self.phase == "nurse":
            if self.nurse_started and self.busy:
                if self.health or frame["hp"] != frame["max_hp"]:
                    raise Stop("Nurse dialogue ended without restoring HP, status and PP")
                self.nurse_started = False
                if self.plan is not None:
                    self.walk("return", self.plan.back)
                self.log("Healed. Returning to the patrol.")
            else:
                if self.stall > 180:
                    raise Stop("Nurse did not respond")
                self.stall += 1
                if frame["facing"] != 0:
                    return "up"
                if self.ticks % 11 == 0:
                    self.nurse_started = True
                    return "a"
                return "wait"
        if self.plan is None and self.health:
            # A low-health spawn may be much closer to a different nurse
            # than the one serving the eventual farm.
            if self.phase != "heal" or not self.path:
                self.walk("heal", *self.world.nurse_trip(node, mask))
        elif self.plan is None and (self.phase != "exit" or not self.path):
            try:
                self.plan = self.world.plan(node, frame["period"], self.allowed, self.limit,
                                            self.left, mask, self.pp_budget)
            except NoLoop:
                # E.g. no walking route to grass from Cianwood's Center.
                # Fly permission is only observable once we're outside.
                path = self.world.exit_path(node) if self.fly else []
                if len(path) < 2:
                    raise
                self.log("Walking outside to check Fly destinations.")
                self.walk("exit", path)
            else:
                self.log(self.world.summary(self.plan))
                self.walk("approach", self.plan.approach, self.plan.fly)
        if self.health and self.phase != "heal":
            self.log("Heading to the nurse.")
            self.walk("heal", *self.world.nurse_trip(node, mask, self.plan.heal[-1]))
        if self.flight is not None:
            if not mask & (1 << self.flight):
                raise Stop("Fly is no longer available here")
            # Release the D-pad and let the avatar finish the last step.
            self.stall += 1
            if self.stall < 24:
                return "wait"
            flight = self.flight
            self.landing = self.world.landings[flight]
            self.flight = None
            self.log(f"Flying to {self.world.describe(self.landing)}")
            return f"fly:{flight}"
        if not self.path:
            if self.phase == "heal":
                self.phase = "nurse"
                self.stall = 0
                return "wait"
            a, b = self.plan.patrol
            self.walk("patrol", [node, b if node == a else a])
        self.expected = self.path[0]
        self.stall += 1
        self.idle += 1
        if self.idle > 72000:
            raise Stop("No EV progress after 72000 field frames")
        if self.stall > 100:
            self.blocks += 1
            if self.blocks > 12:
                raise Stop("Too many blocked steps. Check the route in game")
            self.log(f"Blocked at {frame['pos']}. Replanning.")
            self.world.block(node, self.expected)
            self.plan = None
            self.expected = None
            self.path.clear()
            return "wait"
        return DIRECTIONS[self.world.edges[node][self.expected]]

    def fight(self, frame):
        if self.last is None:
            raise Stop("No field observation before battle")
        if frame.get("roamer") and not self.flee_roamers:
            raise Stop("Roaming encounter. Take over the battle")
        if frame["menu"] == "text":
            return "b"
        self.check_lead(frame)
        if frame["moves"] != self.last["moves"]:
            raise Stop("Moves changed during battle")
        if frame["menu"] in ("keep", "confirmkeep"):
            if not self.keep_moves:
                raise Stop("Choose whether to learn the new move")
            return self.rules.battle_button(frame, None)
        foe = frame["foe"]
        attack = None
        if (not frame.get("roamer") and foe in self.allowed and frame["level"] <= self.limit and
                self.phase == "patrol" and not self.health and frame["hp"] * 2 >= self.last["max_hp"]):
            attack = self.rules.attack(self.world.data, frame, foe, self.move)
        return self.rules.battle_button(frame, attack)

    def step(self, frame):
        self.ticks += 1
        stage = frame["stage"]
        if stage == "field":
            key = self.field(frame)
            self.busy = self.battle = 0
            return key
        if stage == "busy":
            self.busy += 1
            if self.busy > 1800:
                raise Stop("Field script did not finish")
            if self.phase == "nurse" and self.nurse_started and self.ticks % 11 == 0:
                return "a"
            return "wait"
        if stage in ("battle", "transition"):
            self.battle += 1
            if self.battle > 10800:
                raise Stop("Battle timed out")
            # One input read can span two video frames. Odd spacing keeps
            # button taps from always falling between keypad samples.
            if stage == "battle" and self.ticks % 7 == 0:
                return self.fight(frame)
            return "wait"
        raise Stop(f"Unknown game state {stage}")
