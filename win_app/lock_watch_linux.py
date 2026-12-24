
import collections
import logging
import os
import socket
import subprocess
import threading
import time

import linux_desktop
import portal

LOGGER = logging.getLogger("Beamer")
CALL_SECONDS = 2.0
LOGIND = "org.freedesktop.login1"
LOGIND_MANAGER = LOGIND + ".Manager"
LOGIND_SESSION = LOGIND + ".Session"
PRESENCE = "org.gnome.SessionManager.Presence"
PRESENCE_IDLE = 3
PRESENCE_PATH = "/org/gnome/SessionManager/Presence"
SHIELD, SHIELD_PATH, SHIELD_INTERFACE = "org.gnome.Shell.ScreenShield", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver"
LOCK_SETTINGS = "org.gnome.desktop.screensaver"
GET_PROPERTY, GET_ACTIVE, LOCK = "Get", "GetActive", "Lock"
LOCK_GRACE_SECONDS = 0.5
IDLE_FADE_SECONDS = 20.0
SCREEN_SAVERS = ("org.freedesktop.ScreenSaver", "org.gnome.ScreenSaver", "org.cinnamon.ScreenSaver",
                 "org.mate.ScreenSaver", "org.xfce.ScreenSaver")
SIGNALS = {
    "SYSTEM": ((LOGIND_MANAGER, "PrepareForSleep"), (LOGIND_SESSION, "Lock")),
    "SESSION": tuple((name, "ActiveChanged") for name in SCREEN_SAVERS) + ((PRESENCE, "StatusChanged"),),
}

PROPERTIES = "org.freedesktop.DBus.Properties"
KDE_SAVER = "org.kde.screensaver"
SAVERS = {
    "org.gnome.ScreenSaver": ("/org/gnome/ScreenSaver", (SHIELD, "org.gnome.ScreenSaver")),
    "org.freedesktop.ScreenSaver": ("/org/freedesktop/ScreenSaver", ("org.freedesktop.ScreenSaver",)),
    "org.cinnamon.ScreenSaver": ("/org/cinnamon/ScreenSaver", ("org.cinnamon.ScreenSaver",)),
}
INHIBIT = "org.freedesktop.portal.Inhibit"
MONITORED_DESKTOPS = ("gnome", "kde")
QUERY_END = 2
LOCKING_SECONDS = 5.0
RETRY_SECONDS = 2.0
LISTEN_SECONDS = 60.0


def is_locking(path, interface, member, body, own_session=None) -> bool:
    if (interface, member) == (LOGIND_SESSION, "Lock"):
        return own_session is None or path == own_session
    value = body[0] if body else None
    if (interface, member) == (LOGIND_MANAGER, "PrepareForSleep") or (interface in SCREEN_SAVERS and member == "ActiveChanged"):
        return value is True
    return (interface, member) == (PRESENCE, "StatusChanged") and value == PRESENCE_IDLE


class Shield:
    def __init__(self) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self._conn = open_dbus_connection(bus="SESSION")

    def _message(self, name, path, interface, method, signature=None, body=()):
        from jeepney import DBusAddress, new_method_call
        from jeepney.low_level import MessageFlag

        message = new_method_call(DBusAddress(path, name, interface), method, signature, body)
        message.header.flags |= MessageFlag.no_auto_start
        return message

    def _ask(self, *call):
        from jeepney import MessageType

        reply = self._conn.send_and_get_reply(self._message(*call), timeout=CALL_SECONDS)
        return reply.body[0] if reply.header.message_type == MessageType.method_return and reply.body else None

    def active(self):
        return self._ask(SHIELD, SHIELD_PATH, SHIELD_INTERFACE, GET_ACTIVE)

    def idle(self) -> bool:
        status = self._ask("org.gnome.SessionManager", PRESENCE_PATH, "org.freedesktop.DBus.Properties", GET_PROPERTY,
                           "ss", (PRESENCE, "status"))
        return status is not None and status[1] == PRESENCE_IDLE

    def lock(self) -> None:
        self._conn.send(self._message(SHIELD, SHIELD_PATH, SHIELD_INTERFACE, LOCK))

    @staticmethod
    def _setting(key: str) -> str:
        environment = dict(os.environ, LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH_ORIG", ""))
        return subprocess.run(["gsettings", "get", LOCK_SETTINGS, key], capture_output=True, text=True,
                              timeout=CALL_SECONDS, check=True, env=environment).stdout.strip()

    def lock_enabled(self) -> bool:
        return self._setting("lock-enabled") == "true"

    def lock_delay(self) -> float:
        return float(self._setting("lock-delay").split()[-1])

    def close(self) -> None:
        self._conn.close()


class Bus:
    def __init__(self, name: str) -> None:
        from jeepney.bus_messages import MatchRule, message_bus
        from jeepney.io.blocking import open_dbus_connection

        self._conn = open_dbus_connection(bus=name)
        try:
            self._signals = collections.deque()
            self._filter = self._conn.filter(MatchRule(type="signal"), queue=self._signals)
            for interface, member in SIGNALS[name]:
                self._conn.send_and_get_reply(message_bus.AddMatch(
                    MatchRule(type="signal", interface=interface, member=member)), timeout=CALL_SECONDS)
            self.own_session = self._own_session() if name == "SYSTEM" else None
        except Exception:
            self._conn.close()
            raise

    def _own_session(self):
        from jeepney import DBusAddress, MessageType, new_method_call

        manager = DBusAddress("/org/freedesktop/login1", LOGIND, LOGIND_MANAGER)
        ident = os.environ.get("XDG_SESSION_ID")
        for method, signature, value in ((("GetSession", "s", ident),) if ident else ()) + (("GetSessionByPID", "u", os.getpid()),):
            reply = self._conn.send_and_get_reply(new_method_call(manager, method, signature, (value,)), timeout=CALL_SECONDS)
            if reply.header.message_type == MessageType.method_return and reply.body:
                return reply.body[0]
        return None

    def receive(self) -> list:
        if not self._signals:
            self._conn.recv_messages()
        found = []
        while self._signals:
            message = self._signals.popleft()
            fields = message.header.fields
            found.append((fields.get(1), fields.get(2), fields.get(3), message.body))
        return found

    def abort(self) -> None:
        try:
            self._conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        self._conn.close()


class LockWatch:
    def __init__(self, on_lock, connect=Bus, shield=Shield) -> None:
        self._on_lock, self._connect, self._shield = on_lock, connect, shield
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._buses = []

    def start(self) -> None:
        for name in SIGNALS:
            threading.Thread(target=self._run, args=(name,), name="Beamer-lock-watch", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._stopping.set()
            for bus in self._buses:
                bus.abort()

    def _run(self, name: str) -> None:
        try:
            bus = self._connect(name)
        except Exception as exc:
            LOGGER.info("The %s bus cannot say when this desktop locks: %s", name.lower(), exc)
            return
        try:
            with self._lock:
                if self._stopping.is_set():
                    return
                self._buses.append(bus)
            while not self._stopping.is_set():
                heard = [signal for signal in bus.receive() if is_locking(*signal, own_session=bus.own_session)]
                if heard and not self._stopping.is_set():
                    self._on_lock()
                    self._finish(heard)
        except Exception as exc:
            if not self._stopping.is_set():
                LOGGER.warning("Stopped hearing when this desktop locks: %s", exc)
        finally:
            with self._lock:
                if bus in self._buses:
                    self._buses.remove(bus)
                bus.close()

    def _finish(self, heard) -> None:
        members = {member for _path, _interface, member, _body in heard}
        member = next((name for name in ("Lock", "PrepareForSleep", "StatusChanged") if name in members), None)
        if member is not None:
            threading.Thread(target=self._lock_if_missed, args=(member,), name="Beamer-lock-finish", daemon=True).start()

    def _lock_if_missed(self, member: str) -> None:
        shield = None
        try:
            shield = self._shield()
            if shield.active() is not False or member != "Lock" and not shield.lock_enabled():
                return
            idle = member == "StatusChanged"
            if self._stopping.wait(LOCK_GRACE_SECONDS + (IDLE_FADE_SECONDS + shield.lock_delay() if idle else 0)):
                return
            if shield.active() is False and (not idle or shield.idle()):
                LOGGER.info("The desktop did not lock; asking it again")
                shield.lock()
        except Exception as exc:
            LOGGER.info("Could not tell whether the desktop locked: %s", exc)
        finally:
            if shield is not None:
                shield.close()


class StateBus:
    def __init__(self, name: str) -> None:
        from jeepney.bus_messages import MatchRule, message_bus
        from jeepney.io.blocking import open_dbus_connection

        self.slow = False
        self._conn = open_dbus_connection(bus=name)
        try:
            self._signals = collections.deque()
            self._filter = self._conn.filter(MatchRule(type="signal"), queue=self._signals)
            self.own_session = self._own_session() if name == "SYSTEM" else None
            for rule in self._system_rules(MatchRule) if name == "SYSTEM" else self._session_rules(MatchRule):
                self._conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=CALL_SECONDS)
        except Exception:
            self._conn.close()
            raise

    def _system_rules(self, rule):
        yield rule(type="signal", sender=LOGIND, interface=LOGIND_MANAGER, member="PrepareForSleep")
        if self.own_session is not None:
            yield rule(type="signal", sender=LOGIND, path=self.own_session)

    def _session_rules(self, rule):
        for interface, (_path, names) in SAVERS.items():
            yield rule(type="signal", interface=interface, member="ActiveChanged")
            for name in names:
                changed = rule(type="signal", sender="org.freedesktop.DBus", interface="org.freedesktop.DBus",
                               member="NameOwnerChanged")
                changed.add_arg_condition(0, name)
                yield changed
        yield rule(type="signal", interface=KDE_SAVER, member="AboutToLock")

    def _own_session(self):
        manager = (LOGIND, "/org/freedesktop/login1", LOGIND_MANAGER)
        ident = os.environ.get("XDG_SESSION_ID")
        found = ident and self.ask(*manager, "GetSession", "s", (ident,))
        if not found and not portal.sandboxed():
            found = self.ask(*manager, "GetSessionByPID", "u", (os.getpid(),))
        if found:
            return found
        user = self.ask(*manager, "GetUser", "u", (os.getuid(),))
        display = self.read(LOGIND, user, LOGIND + ".User", "Display") if user else None
        return display[1] if display and display[0] else None

    def ask(self, name, path, interface, method, signature=None, body=()):
        from jeepney import DBusAddress, MessageType, new_method_call
        from jeepney.low_level import MessageFlag

        message = new_method_call(DBusAddress(path, name, interface), method, signature, body)
        message.header.flags |= MessageFlag.no_auto_start
        try:
            reply = self._conn.send_and_get_reply(message, timeout=CALL_SECONDS)
        except TimeoutError:
            self.slow = True
            return None
        return reply.body[0] if reply.header.message_type == MessageType.method_return and reply.body else None

    def read(self, name, path, interface, key):
        return portal.unvariant(self.ask(name, path, PROPERTIES, "Get", "ss", (interface, key)))

    def receive(self) -> list:
        if not self._signals:
            self._conn.recv_messages()
        found = []
        while self._signals:
            message = self._signals.popleft()
            fields = message.header.fields
            found.append((fields.get(1), fields.get(2), fields.get(3), portal.plain(message.body)))
        return found

    def abort(self) -> None:
        try:
            self._conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        self._conn.close()


class SessionWatch:
    def __init__(self, on_leave, connect=StateBus, portal_bus=portal.JeepneyBus, sandboxed=portal.sandboxed,
                 desktop=linux_desktop.desktop, clock=time.monotonic) -> None:
        self._on_leave, self._connect, self._portal_bus = on_leave, connect, portal_bus
        self._sandboxed, self._desktop, self._clock = sandboxed, desktop, clock
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._told = threading.Event()
        self._buses = []
        self._facts = {}
        self._savers = set()
        self._answered = False
        self._locking_until = None

    def start(self) -> None:
        second = ("portal", self._follow_portal) if self._sandboxed() else ("SESSION", self._follow_session)
        for name, follow in (("SYSTEM", self._follow_system), second):
            threading.Thread(target=self._run, args=(name, follow), name=f"Beamer-session-{name.lower()}",
                             daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._stopping.set()
            self._told.set()
            for bus in self._buses:
                bus.abort()

    def wait(self, seconds: float) -> bool:
        self._told.wait(seconds)
        return self.known

    @property
    def known(self) -> bool:
        with self._lock:
            return bool(self._savers)

    def away(self) -> bool:
        with self._lock:
            return self._away()

    def _away(self) -> bool:
        return (self._answered and not self._savers or any(self._facts.values())
                or self._locking_until is not None and self._clock() < self._locking_until)

    def _leave(self, reason: str) -> None:
        if not self._stopping.is_set():
            LOGGER.info("This session is no longer in use here (%s); input stays on this computer", reason)
            self._on_leave()

    def _note(self, key: str, value: bool, saver: bool = False) -> None:
        with self._lock:
            before = self._facts.get(key, False)
            self._facts[key] = value
            if saver:
                self._savers.add(key)
                self._answered = True
            if before and not value:
                self._locking_until = None
        if saver:
            self._told.set()
        if value and not before:
            self._leave(key)

    def _forget(self, *keys) -> None:
        with self._lock:
            knew = bool(self._savers)
            for key in keys:
                self._facts.pop(key, None)
                self._savers.discard(key)
            lost = knew and not self._savers
        if lost:
            self._leave("the desktop stopped saying whether it is locked")

    def _locking(self) -> None:
        with self._lock:
            self._locking_until = self._clock() + LOCKING_SECONDS
        self._leave("locking")

    def _run(self, name: str, follow) -> None:
        said = False
        while not self._stopping.is_set():
            bus = None
            try:
                bus = self._portal_bus() if name == "portal" else self._connect(name)
                with self._lock:
                    if self._stopping.is_set():
                        return
                    self._buses.append(bus)
                follow(bus)
            except Exception as exc:
                if not said and not self._stopping.is_set():
                    said = True
                    LOGGER.info("Could not hear the %s lock signals: %s", name.lower(), exc)
            finally:
                if bus is not None:
                    with self._lock:
                        if bus in self._buses:
                            self._buses.remove(bus)
                        bus.close()
                self._forget(*{"SYSTEM": ("LockedHint", "inactive", "asleep"), "SESSION": SAVERS,
                               "portal": ("portal",)}[name])
            self._stopping.wait(RETRY_SECONDS)

    def _follow_system(self, bus) -> None:
        if bus.own_session is not None:
            self._session_properties({key: bus.read(LOGIND, bus.own_session, LOGIND_SESSION, key)
                                      for key in ("LockedHint", "Active")})
        while not self._stopping.is_set():
            for path, interface, member, body in bus.receive():
                if (interface, member) == (LOGIND_MANAGER, "PrepareForSleep") and body:
                    self._note("asleep", body[0] is True)
                elif path != bus.own_session:
                    continue
                elif (interface, member) == (LOGIND_SESSION, "Lock"):
                    self._locking()
                elif (interface, member) == (PROPERTIES, "PropertiesChanged") and body[0] == LOGIND_SESSION:
                    self._session_properties(body[1])

    def _session_properties(self, values) -> None:
        if isinstance(values.get("LockedHint"), bool):
            self._note("LockedHint", values["LockedHint"])
        if isinstance(values.get("Active"), bool):
            self._note("inactive", not values["Active"])

    def _follow_session(self, bus) -> None:
        for interface in SAVERS:
            self._ask_saver(bus, interface)
        if not self.known and (bus.slow or self._answered or self._desktop() in MONITORED_DESKTOPS):
            return
        self._told.set()
        while not self._stopping.is_set():
            for _path, interface, member, body in bus.receive():
                if member == "ActiveChanged" and interface in SAVERS and body:
                    self._note(interface, body[0] is True, saver=True)
                elif (interface, member) == (KDE_SAVER, "AboutToLock"):
                    self._locking()
                elif member == "NameOwnerChanged" and body:
                    for saver, (_saver_path, names) in SAVERS.items():
                        if body[0] in names:
                            self._ask_saver(bus, saver)
                            if body[2] and not self.known:
                                return

    def _ask_saver(self, bus, interface: str) -> None:
        path, names = SAVERS[interface]
        for name in names:
            active = bus.ask(name, path, interface, GET_ACTIVE)
            if isinstance(active, bool):
                self._note(interface, active, saver=True)
                return
        self._forget(interface)

    def _follow_portal(self, bus) -> None:
        desk = portal.Portal(bus, self._stopping.is_set)
        if self._desktop() not in MONITORED_DESKTOPS:
            self._told.set()
            self._stopping.wait()
        if self._stopping.is_set() or not desk.version(INHIBIT):
            return
        session_token = desk.token()
        handle = desk.request(INHIBIT, "CreateMonitor", "sa{sv}", lambda token: ("", {
            "handle_token": ("s", token), "session_handle_token": ("s", session_token)}),
            timeout=portal.CALL_SECONDS, session=desk.session_path(session_token))["session_handle"]
        while not self._stopping.is_set():
            for path, interface, member, body in desk.signals(LISTEN_SECONDS):
                if (interface, member) == (portal.SESSION, "Closed") and path == handle:
                    return
                if (interface, member) != (INHIBIT, "StateChanged") or body[0] != handle:
                    continue
                self._note("portal", body[1].get("screensaver-active") is True, saver=True)
                if body[1].get("session-state") == QUERY_END:
                    desk.call(INHIBIT, "QueryEndResponse", "o", (handle,))
