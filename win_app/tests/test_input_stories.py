import os
import queue
import random
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from links_rig import make_config

import sender
from core import protocol, receiver
from core.capture_types import LostKey
from core.return_edge import Rect
from core.tests import responder_harness as harness

NAMES = ("Ash", "Birch", "Cedar")
SEEDS = (10, 40, 70)
RING = {("Ash", "right"): "Birch", ("Birch", "right"): "Cedar", ("Cedar", "right"): "Ash",
        ("Ash", "left"): "Cedar", ("Birch", "left"): "Ash", ("Cedar", "left"): "Birch"}
SCREEN = Rect(0, 0, 1920, 1080)
WALL = {"left": ((0, 500), (-60, 0)), "right": ((1919, 500), (60, 0))}
CAPS = [*harness.CAPS, "motion_path", "ping_rtt", "input_blocked_v1"]
QUIET_SECONDS = 8.0
SENT_HOME_SECONDS = 0.02


class Injector(harness.FakeInjector):
    def __init__(self, desk):
        super().__init__()
        self.desk = desk
        self.down = set()

    def _add(self, *call):
        with self._lock:
            if call[0] in ("key", "button"):
                ident = call[:2]
                if call[2]:
                    self.down.add(ident)
                    self.desk.world.landed(call[1], self.desk)
                else:
                    self.down.discard(ident)
            elif call[0] == "text":
                self.desk.world.landed(call[1], self.desk)
            elif call[0] == "release_all":
                self.down.clear()


class Desk:
    def __init__(self, world, name, seed):
        self.world, self.name, self.own = world, name, harness.ident(seed)
        self.id = protocol.id_text(self.own)
        self.blocked = False
        self.deaf = False
        self.refuses_hold = False
        self.held, self.local_down, self.lost, self.used = {}, set(), [], []
        self.jobs = queue.Queue()
        self.screen = harness.FakeDesktop([SCREEN])
        self.screen.button_down = lambda button: ("button", button) in self.held
        self.sender = None
        self.machine = harness.Machine([], [], caps=CAPS, own=self.own, name=name, desktop=self.screen,
                                       away=lambda: self.sender.owner if self.sender is not None else None)
        self.machine.injector = self.machine.responder._injector = Injector(self)
        self.machine.responder._input_blocked = lambda: self.blocked
        self.machine.responder._owner_callback = lambda peer: self.jobs.put(bool(peer))
        self.responder = self.machine.responder
        self.gui = threading.Thread(target=self.run_gui, name=f"{name}-gui", daemon=True)

    def run_gui(self):
        while True:
            peer = self.jobs.get()
            try:
                if peer is None:
                    return
                self.sender.set_receiving(peer)
            finally:
                self.jobs.task_done()

    def link(self, others, platforms):
        peers = [harness.entry(other.own, other.name, token=self.world.token(self, other), host="127.0.0.1",
                               port=other.machine.port, platform=platforms[other.name])
                 for other in others]
        zones = [{"peer": self.world.desks[to].id, "kind": "edge", "side": side}
                 for (name, side), to in RING.items() if name == self.name]
        for peer in peers:
            peer["side"] = next(side for (name, side), to in RING.items()
                                if name == self.name and self.world.desks[to].id == peer["id"])
        self.machine.settings.data.update(peers=peers, zones=zones)
        self.responder.peers_changed()
        self.sender = sender.LinkSender(
            self.machine.book,
            lambda: {"id": self.own, "name": self.name, "platform": platforms[self.name], "app": self.world.app,
                     "caps": list(CAPS), "port": self.machine.port},
            zones=lambda: self.machine.settings.data["zones"], desktop=self.screen,
            clipboard=self.machine.clipboard, is_local=lambda _host: False)
        self.sender.on_alert = lambda _title, message: self.world.alerts.append((self.name, message))
        self.sender.driven = lambda: self.responder.driven
        self.sender.exclusive_driven = lambda: self.responder.exclusive_driven
        self.sender.send_peer_home = self.responder.send_home
        self.sender.hold_input = lambda _keyboard, _pointer: not self.refuses_hold
        self.gui.start()

    def config(self, mode="both"):
        return make_config(machine_id=self.id, crossing_resistance_px=40, input_mode=mode)

    def start(self):
        self.sender.start(self.config())

    def stop(self):
        self.sender.stop()
        self.jobs.put(None)
        self.gui.join(5)
        self.machine.stop()

    def code(self, name):
        return 1000 + ord(name)

    def press(self, kind, name):
        ident = (kind, name)
        if ident in self.held:
            return
        self.held[ident] = self.code(name) if kind == "key" else None
        if self.deaf:
            return
        self.used.append(ident)
        if kind == "key":
            self.world.pressed(name, self)
            swallowed = self.sender.on_key(name, True, self.held[ident], None)
        else:
            swallowed = self.sender.on_button(name, True)
        if not swallowed:
            self.local_down.add(ident)
            self.world.landed(name, self)

    def release(self, ident):
        code = self.held.pop(ident, None)
        if self.deaf:
            self.lost.append((ident, code))
            self.local_down.discard(ident)
            return
        kind, name = ident
        swallowed = (self.sender.on_key(name, False, code, None) if kind == "key"
                     else self.sender.on_button(name, False))
        if not swallowed:
            self.local_down.discard(ident)

    def compose(self, name):
        if self.deaf:
            return
        self.world.pressed(name, self)
        if not self.sender.on_text(name):
            self.world.landed(name, self)

    def lock(self, brings_home):
        self.deaf = True
        if brings_home:
            self.sender.set_redirecting(False)

    def unlock(self):
        self.deaf = False
        lost, self.lost = self.lost, []
        for (kind, name), code in lost:
            if kind == "key":
                self.sender.on_key(LostKey(name), False, code, None)
            else:
                self.sender.on_button(name, False)

    def push(self, side):
        on = self.sender.owner
        here = self if on is None else self.world.by_id[on]
        point, move = WALL[side]
        here.screen.cursor = point
        self.sender.on_motion(*move)

    def held_back(self, other):
        with self.sender._lock:
            return self.sender._owner.held_back(other.own)

    def ready(self, other):
        return any(peer == other.own and model.armed for peer, model in self.sender._models)

    def move_in(self, side):
        self.screen.cursor = (960, 540)
        self.sender.on_motion(-WALL[side][1][0] // 6, 0)

    def crossed(self, other):
        return self.sender.owner == other.own and other.responder.owner == self.own

    def unblock(self):
        self.blocked = False
        for peer in self.responder.input_unblocked():
            self.responder.send(peer, {"type": "input_blocked", "data": {"kind": "clear"}})

    def links(self):
        return list(self.sender.links._links.values())

    def quiet(self):
        owner = self.sender._owner
        return (all(link.live() and not link.pending() for link in self.links())
                and self.sender._outbound.unfinished_tasks == 0 and not self.sender._clip_wait
                and not self.sender._clip_busy and owner._wait is None and owner._crossing_wait is None
                and owner.resuming is None and self.jobs.unfinished_tasks == 0
                and self.responder._claiming is None and self.responder._forced is None)


class World:
    app = "1.6.5"

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.lock = threading.Lock()
        self.letters = {}
        self.trail, self.alerts = [], []
        self.desks = {name: Desk(self, name, number) for name, number in zip(NAMES, SEEDS)}
        self.by_id = {desk.own: desk for desk in self.desks.values()}
        platforms = {name: self.random.choice(("windows", "macos", "linux")) for name in NAMES}
        platforms["Ash"] = "windows"
        for desk in self.desks.values():
            desk.machine.start()
        for desk in self.desks.values():
            desk.link([other for other in self.desks.values() if other is not desk], platforms)
        for desk in self.desks.values():
            desk.start()

    def token(self, one, other):
        low, high = sorted((one.own, other.own))
        return harness.token(low[0] * 3 + high[0])

    def letter(self):
        with self.lock:
            name = chr(0x4E00 + len(self.letters) % 20000)
            self.letters[name] = {"places": [], "from": None}
            return name

    def pressed(self, name, desk):
        with self.lock:
            self.letters[name]["from"] = desk.name

    def landed(self, name, desk):
        with self.lock:
            if name in self.letters:
                self.letters[name]["places"].append(desk.name)

    def say(self, desk, *what):
        with self.lock:
            self.trail.append((round(time.monotonic() % 1000, 3), desk.name, *what))

    def act(self, desk, dice):
        roll = dice.random()
        others = [other for other in self.desks.values() if other is not desk]
        if roll < 0.30:
            name = self.letter()
            self.say(desk, "press", name)
            desk.press("key", name)
        elif roll < 0.42 and desk.held:
            ident = dice.choice(list(desk.held))
            self.say(desk, "release", ident)
            desk.release(ident)
        elif roll < 0.55:
            side = dice.choice(("left", "right"))
            self.say(desk, "push", side)
            desk.push(side)
        elif roll < 0.67:
            other = dice.choice(others)
            self.say(desk, "go", other.name)
            desk.sender.go(other.own)
        elif roll < 0.73:
            self.say(desk, "home")
            desk.sender.set_redirecting(False)
        elif roll < 0.78:
            self.say(desk, "press left")
            desk.press("button", "left")
        elif roll < 0.82:
            self.say(desk, "send driver home")
            desk.responder.send_home()
        elif roll < 0.86:
            if desk.deaf:
                self.say(desk, "unlock")
                desk.unlock()
            else:
                self.say(desk, "lock")
                desk.lock(dice.random() < 0.5)
        elif roll < 0.90:
            if desk.blocked:
                self.say(desk, "unblock")
                desk.unblock()
            else:
                self.say(desk, "block")
                desk.blocked = True
                desk.responder.send_home_blocked()
        elif roll < 0.93:
            link = dice.choice(desk.links())
            self.say(desk, "drop", link.peer_name)
            link.drop("dropped by the story")
        elif roll < 0.95:
            self.say(desk, "pause")
            desk.sender.toggle_pause()
        elif roll < 0.965:
            mode = dice.choice(("both", "keyboard", "mouse"))
            self.say(desk, "mode", mode)
            desk.sender.update_config(desk.config(mode))
        elif roll < 0.98:
            desk.refuses_hold = not desk.refuses_hold
            self.say(desk, "desktop keeps the keyboard" if desk.refuses_hold else "desktop lets go")
        elif roll < 0.99:
            name = self.letter()
            self.say(desk, "compose", name)
            desk.compose(name)
        else:
            time.sleep(dice.random() * 0.01)

    def settle(self):
        for desk in self.desks.values():
            desk.refuses_hold = False
            if desk.deaf:
                desk.unlock()
            if desk.blocked:
                desk.unblock()
            for ident in list(desk.held):
                desk.release(ident)
            if desk.sender._owner.crossing_hold_requested:
                desk.sender.toggle_pause()
        end = time.monotonic() + QUIET_SECONDS
        calm = 0
        while time.monotonic() < end:
            for desk in self.desks.values():
                for link in desk.links():
                    if not link.live():
                        link.refresh()
            moving = any(thread.name == "Beamer-links-home" for thread in threading.enumerate())
            calm = calm + 1 if not moving and all(desk.quiet() for desk in self.desks.values()) else 0
            if calm >= 3:
                return True
            time.sleep(0.002)
        return False

    def problems(self):
        found = []
        for desk in self.desks.values():
            on, owner = desk.sender.owner, desk.responder.owner
            if on is not None and owner is not None:
                found.append(f"{desk.name} drives {self.by_id[on].name} while {self.by_id[owner].name} drives it")
            if on is not None and self.by_id[on].responder.owner != desk.own:
                found.append(f"{desk.name}'s input is on {self.by_id[on].name}, which does not take it")
            if owner is not None and self.by_id[owner].sender.owner != desk.own:
                found.append(f"{desk.name} is still held by {self.by_id[owner].name}")
            if desk.machine.injector.down:
                found.append(f"{desk.name} has {desk.machine.injector.down} down from another computer")
            if desk.local_down:
                found.append(f"{desk.name} has {desk.local_down} down from its own keyboard")
            if on is None:
                found += [f"{desk.name}'s edge to {self.by_id[peer].name} is dead"
                          for peer, model in desk.sender._models if not model.armed]
        for name, letter in self.letters.items():
            if len(letter["places"]) > 1:
                found.append(f"{name} from {letter['from']} went to {letter['places']}")
        return found

    def probe(self):
        found = []
        for desk in self.desks.values():
            for ident in [("key", self.letter()), *desk.used[-4:], ("button", "left")]:
                kind, name = ident
                away = desk.sender.keyboard_redirecting if kind == "key" else desk.sender.pointer_redirecting
                shown = self.by_id[desk.sender.owner] if away else desk
                places = []
                with self.lock:
                    self.letters[name] = {"places": places, "from": desk.name}
                desk.press(*ident)
                desk.release(ident)
                harness.wait_for(lambda: places, 2)
                if places != [shown.name]:
                    found.append(f"{desk.name} shows {shown.name}, but {name} went to {places}")
        return found

    def story(self, seed, edges=True):
        self.trail, self.letters, self.alerts = [], {}, []
        for desk in self.desks.values():
            desk.used = []
        hands = [threading.Thread(target=self.hand, args=(desk, random.Random(f"{seed}-{desk.name}")), daemon=True)
                 for desk in self.desks.values()]
        for hand in hands:
            hand.start()
        for hand in hands:
            hand.join(20)
        found = [f"{hand.name} did not finish" for hand in hands if hand.is_alive()]
        if not self.settle():
            found.append("did not settle: " + "; ".join(self.state(desk) for desk in self.desks.values()))
        found += self.problems()
        if not found:
            found += self.probe()
        for desk in self.desks.values():
            desk.sender.set_redirecting(False)
            if desk.sender.input_mode != "both":
                desk.sender.update_config(desk.config())
        if not found and not self.settle():
            found.append("did not come home")
        return found or (self.edges() if edges else [])

    def edges(self):
        found = []
        for (name, side), to in RING.items():
            desk, other = self.desks[name], self.desks[to]
            time.sleep(SENT_HOME_SECONDS + 0.01)
            if desk.held_back(other):
                continue
            ready = harness.wait_for(lambda: desk.ready(other), 0.2)
            desk.move_in(side)
            for _ in range(3):
                desk.push(side)
            if not ready or not harness.wait_for(lambda: desk.crossed(other), 2):
                found.append(f"{name}'s {side} edge does not reach {to}: {self.state(desk)} {self.alerts[-3:]}")
            desk.sender.set_redirecting(False)
            harness.wait_for(lambda: desk.quiet() and other.responder.owner is None, 2)
        return found

    def hand(self, desk, dice):
        for _ in range(dice.randint(3, 10)):
            self.act(desk, dice)
            if dice.random() < 0.3:
                time.sleep(dice.random() * 0.004)

    def state(self, desk):
        owner = desk.sender._owner
        return (f"{desk.name}: links {[(link.peer_name, link.live(), link.pending(), link.kind) for link in desk.links()]} "
                f"queue {desk.sender._outbound.unfinished_tasks} clip {len(desk.sender._clip_wait)}/{desk.sender._clip_busy} "
                f"wait {owner._wait} hold {owner._crossing_wait} resuming {owner.resuming} jobs {desk.jobs.unfinished_tasks} "
                f"claiming {desk.responder._claiming} forced {desk.responder._forced}")

    def stop(self):
        for desk in self.desks.values():
            desk.stop()


class InputStories(unittest.TestCase):
    STORIES = 400
    SECONDS = 25

    def test_one_computer_has_the_input_and_nothing_stays_down(self):
        for target, name, value in ((receiver, "IDLE_TAKEOVER_SECONDS", 0.02), (receiver, "SENT_HOME_SECONDS", SENT_HOME_SECONDS)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        seed = int(os.environ.get("BEAMER_STORY_SEED", "1"))
        world = World(seed)
        self.addCleanup(world.stop)
        self.assertTrue(world.settle(), "the computers did not link")
        end = time.monotonic() + float(os.environ.get("BEAMER_STORY_SECONDS", self.SECONDS))
        told = 0
        for number in range(int(os.environ.get("BEAMER_STORIES", self.STORIES))):
            found = world.story(f"{seed}-{number}", edges=number % 8 == 0)
            self.assertFalse(found, f"story {seed}-{number}: {found}\n" + "\n".join(map(str, world.trail)))
            told += 1
            if time.monotonic() > end:
                break
        print(f"{told} stories", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
