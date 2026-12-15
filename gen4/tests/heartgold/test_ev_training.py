"""Exercise both the source-built world and the same controller used by the game."""
import argparse
from pathlib import Path
from random import Random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "training"))
import heartgold as hg
from routine import Routine, Stop, World, approved, remaining
from train import KEYS, spread

TARGET = spread("spatk=252,speed=252,spdef=4")


class Training(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = hg.compile_world()
        cls.world = World(cls.data)

    def setUp(self):
        self.bot = Routine(self.world, hg, 243, TARGET, log=lambda line: None)
        self.frame = dict(stage="field", pos=[77, 279, 255], facing=0, period=1, species=243,
                          identity=42, level=30, item=0, pokerus=0, hp=102, max_hp=102, status=0,
                          ev=[0] * 6, moves=[192, 396, 245, 311], pp=[5, 20, 5, 10])

    def test_budget(self):
        self.assertEqual(TARGET, (None, None, None, 252, 252, 4))
        with self.assertRaises(argparse.ArgumentTypeError):
            spread("spatk=252,speed=252,spdef=7")
        with self.assertRaises(Stop):
            remaining(TARGET, [3, 0, 0, 0, 0, 0])
        with self.assertRaises(Stop):
            remaining(TARGET, [0, 0, 0, 253, 0, 0])
        speed = (0, 0, 0, 1, 0, 0)
        self.assertEqual(hg.gain(speed, 291, 0x10), (0, 0, 0, 2, 8, 0))
        self.assertEqual(hg.gain(speed, 215, 1), (0, 0, 0, 4, 0, 0))
        self.assertEqual(hg.gain(speed, 293, 0), (0, 0, 0, 5, 0, 0))
        allowed = approved(self.data, speed, hg.gain, 0, 0)
        self.assertIn(19, allowed)       # Rattata
        self.assertNotIn(20, allowed)    # Raticate would give two
        self.assertNotIn(19, approved(self.data, speed, hg.gain, 0, 1))

    def test_map_data(self):
        self.assertEqual(len(self.world.nurses), 24)
        self.assertTrue(all(self.world.tiles[n][1:] == (8, 13) for n in self.world.nurses))
        self.assertEqual(self.data["species"][243], "RAIKOU")
        for table in self.data["encounters"].values():
            for slots in table:
                self.assertEqual(sum(s[2] for s in slots), 100)
                self.assertTrue(all(isinstance(s[1], int) for s in slots))
        with self.assertRaises(Stop):
            self.world.locate((999, 0, 0))

    def test_each_stat_from_different_spawns(self):
        for origin, stat, time in [((64, 6, 6), "speed", 0), ((185, 8, 13), "spdef", 1),
                                   ((77, 279, 255), "spatk", 2)]:
            start = self.world.locate(origin)
            allowed = approved(self.data, remaining(spread(stat+"=4"), [0]*6), hg.gain, 0, 0)
            p = self.world.plan(start, time, allowed, 25)
            self.assertTrue(p.opponents and p.opponents <= allowed.keys())
            self.assertEqual(p.approach[0], start)
            self.assertEqual(p.approach[-1], p.patrol[0])
            self.assertIn(p.heal[-1], self.world.nurses)
            self.assertEqual(p.back[0], p.heal[-1])
            self.assertEqual(p.back[-1], p.heal[0])
            for route in (p.approach, p.heal, p.back, [*p.patrol, p.patrol[0]]):
                for src, dst in zip(route, route[1:]):
                    self.assertIn(dst, self.world.edges[src])

    def follow(self, route, **changes):
        for src, dst in zip(route, route[1:]):
            frame = dict(self.frame, pos=self.world.tiles[src], **changes)
            action = self.bot.step(frame)
            self.assertEqual(action, ("up", "down", "left", "right")[self.world.edges[src][dst]])
            a, b = self.world.tiles[src], self.world.tiles[dst]
            if a[0] == 77 and b[0] == 43:
                self.assertEqual(self.bot.step(dict(frame, pos=(77, *b[1:]))), "wait")

    def test_route_battle_heal_return_stop(self):
        self.bot.step(self.frame)
        plan = self.bot.plan
        battle = dict(self.frame, stage="battle", foe=19, level=16, menu="command", cursor=[1, 1, 0])
        self.assertEqual(self.bot.fight(battle), "down")  # Run while walking
        self.follow(plan.approach)
        farm = dict(self.frame, pos=self.world.tiles[plan.patrol[0]])
        self.bot.step(farm)
        self.assertEqual(self.bot.fight(battle), "a")
        self.assertEqual(self.bot.fight(dict(battle, foe=16, level=60)), "down")
        self.assertEqual(self.bot.fight(dict(battle, foe=74)), "down")  # Geodude
        self.assertEqual(self.bot.fight(dict(battle, menu="moves", cursor=[1, 0, 0])), "right")
        self.assertEqual(self.bot.fight(dict(battle, menu="moves", cursor=[1, 1, 0])), "a")
        self.follow(plan.heal, hp=55)
        nurse = dict(self.frame, pos=self.world.tiles[plan.heal[-1]], hp=55)
        self.bot.step(nurse)
        self.assertEqual(self.bot.phase, "nurse")
        self.assertIn("a", [self.bot.step(nurse) for _ in range(12)])
        for _ in range(130):
            self.bot.step({"stage": "busy"})
        self.assertEqual(self.bot.phase, "nurse")
        self.follow(plan.back)
        self.bot.step(farm)
        self.assertEqual(self.bot.phase, "patrol")
        with self.assertRaisesRegex(Stop, "complete"):
            self.bot.step(dict(farm, ev=[0, 0, 0, 252, 252, 4]))

    def test_identity_and_pp(self):
        self.bot.step(dict(self.frame, pp=[0, 0, 0, 2]))
        self.assertEqual(self.bot.phase, "heal")
        with self.assertRaisesRegex(Stop, "changed"):
            self.bot.step(dict(self.frame, identity=99))

    def test_heal_before_departing(self):
        nurse = dict(self.frame, pos=(226, 8, 13))
        low = dict(nurse, hp=60)
        self.assertEqual(self.bot.step(low), "wait")
        self.assertEqual(self.bot.phase, "nurse")
        self.assertIn("a", [self.bot.step(low) for _ in range(12)])
        self.bot.step(dict(stage="busy"))
        self.assertEqual(self.bot.step(nurse), "down")
        self.assertEqual(self.bot.phase, "approach")

    def test_run_cursor_and_keypad_sampling(self):
        self.bot.step(self.frame)
        battle = dict(self.frame, stage="battle", menu="command", foe=241, level=13, cursor=[1, 0, 0])
        keys = [self.bot.step(battle) for _ in range(28)]
        for parity in (0, 1):
            self.assertIn("down", keys[parity::2])
        self.assertEqual(self.bot.fight(dict(battle, cursor=[1, 0, 1])), "right")
        self.assertEqual(self.bot.fight(dict(battle, cursor=[1, 1, 1])), "a")

    def test_blocked_route(self):
        self.bot.world = World(self.data)
        self.bot.step(self.frame)
        edge = self.bot.expected
        for _ in range(101):
            self.bot.step(self.frame)
        self.assertNotEqual(self.bot.expected, edge)
        self.assertNotIn(edge, self.bot.world.edges[self.bot.pos])

    def test_flight_and_trainer_avoidance(self):
        world = World(self.data)
        world.avoid_trainers()
        start = world.locate(self.frame["pos"])
        left = remaining(TARGET, self.frame["ev"])
        rewards = approved(self.data, left, hg.gain, hg.MACHO_BRACE, 0)
        self.assertEqual(rewards[180][4], 4)  # Flaaffy
        self.assertEqual(rewards[203][4], 4)  # Girafarig
        self.assertEqual(rewards[17][3], 4)   # Pidgeotto
        self.assertEqual(rewards[96][5], 2)   # Drowzee
        towns = sum(1 << i for i in range(1, 9))
        plan = world.plan(start, 1, rewards, 25, left, towns)
        self.assertEqual(plan.fly, 8)
        self.assertEqual(world.tiles[plan.approach[0]], (78, 397, 184))
        self.assertEqual(world.tiles[plan.patrol[0]][0], 45)  # Route 43
        self.assertEqual(plan.chance, 100)
        self.assertFalse(plan.heal_fly)
        self.assertNotIn(world.locate((44, 495, 175)), plan.approach)  # Shane
        self.assertNotIn(world.locate((45, 524, 149)), plan.back)  # Spencer
        unlocked = world.plan(start, 1, rewards, 25, left, towns | (1 << 9))
        self.assertEqual((unlocked.fly, unlocked.heal_fly), (9, 9))
        self.assertEqual(world.tiles[unlocked.heal[0]], (87, 534, 184))
        self.assertEqual(len(unlocked.heal) - 1, 7)
        self.assertFalse(world.flights(unlocked.heal[-1], towns))
        self.assertFalse(world.plan(start, 1, rewards, 25, left).fly)

    def test_macho_brace_and_fly_guards(self):
        self.bot.fly = self.bot.brace = True
        with self.assertRaisesRegex(Stop, "Macho Brace"):
            self.bot.step(self.frame)
        frame = dict(self.frame, item=hg.MACHO_BRACE, fly=1 << 6, badges=6, ev=[0, 0, 0, 252, 252, 0])
        for _ in range(23):
            self.assertEqual(self.bot.step(frame), "wait")
        self.assertEqual(KEYS[self.bot.step(frame)], 134)
        self.assertEqual(self.bot.step({"stage": "busy"}), "wait")
        with self.assertRaisesRegex(Stop, "landing"):
            self.bot.step(frame)

    def test_indoor_start_and_night_yields(self):
        self.world = self.bot.world = World(self.data)
        self.world.avoid_trainers()
        self.bot.fly = True
        indoor = dict(self.frame, pos=(236, 8, 13), item=hg.MACHO_BRACE, fly=0, period=2)
        self.assertEqual(self.bot.step(indoor), "down")
        self.assertEqual(self.bot.phase, "exit")
        path = self.world.exit_path(self.bot.pos)
        self.follow(path, item=hg.MACHO_BRACE, fly=0, period=2)
        outside = dict(indoor, pos=self.world.tiles[path[-1]], fly=510)
        self.assertEqual(self.bot.step(outside), "wait")
        self.assertEqual(self.bot.plan.fly, 8)
        self.assertIn(48, self.bot.plan.opponents)      # Venonat
        self.assertNotIn(164, self.bot.plan.opponents)  # Noctowl
        self.assertNotIn(17, self.bot.plan.opponents)   # Pidgeotto
        self.assertEqual(self.bot.plan.chance, 80)

    def test_simulated_brace_run(self):
        for period in (1, 2):
            with self.subTest(period=period):
                self.simulate(period)

    def simulate(self, period):
        # Replay a deterministic mix of encounters, charging one PP per KO.
        # The native game separately handles animations and battle outcomes.
        world = World(self.data)
        bot = Routine(world, hg, 243, TARGET, move=1, log=lambda line: None, fly=True, brace=True)
        frame = dict(self.frame, item=hg.MACHO_BRACE, defeated="0", fly=510, badges=6, period=period)
        rng = Random(43)
        flights, areas, heals = set(), set(), 0
        with self.assertRaisesRegex(Stop, "Training complete"):
            for _ in range(6000):
                key = bot.step(dict(frame))
                if key.startswith("fly:"):
                    dest = KEYS[key] - 128
                    self.assertTrue(frame["fly"] & (1 << dest))
                    flights.add(dest)
                    bot.step(dict(stage="busy"))
                    frame["pos"] = world.tiles[world.landings[dest]]
                elif key == "a" and bot.phase == "nurse":
                    bot.step(dict(stage="busy"))
                    frame["pp"] = self.frame["pp"]
                    heals += 1
                elif key != "wait":
                    frame["pos"] = world.tiles[bot.expected]
                    if bot.phase == "patrol":
                        area = frame["pos"][0]
                        areas.add(area)
                        table = self.data["encounters"][str(area)][frame["period"]]
                        foe, level, _ = rng.choices(table, [row[2] for row in table])[0]
                        battle = dict(frame, stage="battle", menu="command", foe=foe, level=level, cursor=[1, 1, 0])
                        if bot.fight(battle) == "a":
                            gain = hg.gain(self.data["yields"][foe], frame["item"], 0)
                            frame["ev"] = [a+b for a, b in zip(frame["ev"], gain)]
                            frame["pp"] = [5, frame["pp"][1]-1, 5, 10]
                if frame["pos"][0] == 87:
                    frame["fly"] |= 1 << 9
        self.assertEqual(frame["ev"], [0, 0, 0, 252, 252, 4])
        self.assertTrue({8, 9} <= flights)
        self.assertIn(45, areas)
        if period == 1:
            self.assertIn(6, flights)  # Goldenrod for Drowzee
            self.assertIn(38, areas)
        else:
            self.assertNotIn(6, flights)  # Venonat already supplied Special Defense
        self.assertTrue({42, 43} & areas)
        self.assertGreater(heals, 0)


if __name__ == "__main__":
    unittest.main()
