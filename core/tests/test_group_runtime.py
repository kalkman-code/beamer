import copy
import ast
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import group_crypto, group_runtime, protocol, receiver
from core.group_runtime import GroupRuntime, payload_allowed
from core.group_store import GroupStore
from core.tests import made_up_time


ROOT = Path(__file__).resolve().parents[2]
OWN = protocol.id_text(b"a" * 16)
OTHER = protocol.id_text(b"b" * 16)


class Service:
    def __init__(self, descriptor, seed, load, save, peers, install, forget, send):
        self.peers = peers
        self.install = install
        self.forget = forget
        self.ready = set()
        self.withdrawn = set()
        self.linked = []

    def allowed(self, peer):
        return peer in self.ready

    def pending(self):
        return []

    def status(self):
        return []

    def on_link(self, peer):
        self.linked.append(peer)
        self.ready.discard(peer)

    def on_unlink(self, peer):
        self.ready.discard(peer)

    def handle(self, peer, message):
        self.ready.add(peer)
        return True

    def forget_pair(self, peer):
        self.forgotten = peer
        self.withdrawn.add(peer)
        self.ready.discard(peer)

    def locally_forgotten(self, entry):
        return entry["id"] in self.withdrawn


@made_up_time.each_test
class GroupRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT / "docs", prefix="group-runtime-test-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "group-state.json"
        self.settings = {"schema": 6, "machine_id": OWN, "peers": [], "zones": []}
        self.book = receiver.PeerBook(lambda: self.settings, self.save, threading.RLock())
        self.changed = []

    def save(self, value):
        self.settings = copy.deepcopy(value)

    def runtime(self, seed_provider=lambda *_: b"s" * 32):
        return GroupRuntime({"id": OWN, "name": "Synthetic desktop", "platform": "macos", "port": 24820},
            self.path, self.book, lambda *_: True, lambda: self.changed.append(True),
            seed_provider=seed_provider, service_factory=Service)

    def entry(self):
        return {"id": OTHER, "name": "Synthetic member", "platform": "windows", "port": 24820,
            "host": "192.0.2.3", "token": protocol.id_text(b"t" * 32), "send": True, "allow_drive": True,
            "group_id": "synthetic-group", "group_key": "public", "group_generation": "one", "group_sponsor": OWN}

    def test_non_answering_secret_service_does_not_block_group_runtime_construction(self):
        started, release, finished, constructed = threading.Event(), threading.Event(), threading.Event(), threading.Event()

        def no_reply():
            started.set()
            release.wait(2)
            finished.set()
            raise TimeoutError("synthetic Secret Service activation timeout")

        service = SimpleNamespace(dbus_init=no_reply)
        result = []

        def construct():
            result.append(GroupRuntime(
                {"id": OWN, "name": "Synthetic desktop", "platform": "linux", "port": 24820},
                self.path, self.book, lambda *_: True, lambda: None, service_factory=Service))
            constructed.set()

        with patch("sys.platform", "linux"), patch.dict("sys.modules", {"secretstorage": service}):
            caller = threading.Thread(target=construct, daemon=True)
            caller.start()
            try:
                self.assertTrue(started.wait(1), "Secret Service stand-in was not called")
                self.assertTrue(constructed.wait(0.25), "Secret Service wait blocked runtime construction")
                self.assertTrue(result[0].capability_available)
            finally:
                release.set()
            self.assertTrue(finished.wait(1), "Secret Service stand-in did not finish cleanup")
            self.assertTrue(constructed.wait(1))
            deadline = time.monotonic() + 1
            while result[0].capability_available and time.monotonic() < deadline:
                time.sleep(0.005)
        self.assertFalse(result[0].enabled)
        self.assertFalse(result[0].capability_available)

    def test_groups_enable_after_the_linux_seed_arrives(self):
        started, release, finished, changed = threading.Event(), threading.Event(), threading.Event(), threading.Event()
        services = []

        def delayed_seed(*_):
            started.set()
            release.wait(1)
            finished.set()
            return b"s" * 32

        def make_service(*args, **kwargs):
            service = Service(*args, **kwargs)
            services.append(service)
            return service

        with patch("sys.platform", "linux"), patch("core.group_runtime.protected_seed", delayed_seed):
            runtime = GroupRuntime(
                {"id": OWN, "name": "Synthetic desktop", "platform": "linux", "port": 24820},
                self.path, self.book, lambda *_: True, changed.set, service_factory=make_service)
            self.assertTrue(started.wait(1))
            self.assertFalse(runtime.enabled)
            runtime.connection(OTHER, True, [group_runtime.CAPABILITY])
            release.set()
            self.assertTrue(finished.wait(1))
            self.assertTrue(changed.wait(1))
        self.assertTrue(runtime.enabled)
        self.assertEqual([OTHER], services[0].linked)
        self.assertIn(group_runtime.CAPABILITY, runtime._caps[OTHER])

    def test_groups_enable_when_the_linux_seed_is_available_immediately(self):
        changed = threading.Event()
        with patch("sys.platform", "linux"), patch("core.group_runtime.protected_seed", return_value=b"s" * 32):
            runtime = GroupRuntime(
                {"id": OWN, "name": "Synthetic desktop", "platform": "linux", "port": 24820},
                self.path, self.book, lambda *_: True, changed.set, service_factory=Service)
            self.assertTrue(changed.wait(1))
        self.assertTrue(runtime.enabled)

    def test_private_atomic_journal_and_corruption_fail_closed(self):
        journal = GroupStore(self.path)
        journal.save({"revocations": {"one": {"key": "public"}}})
        self.assertEqual("public", journal.load()["revocations"]["one"]["key"])
        if os.name != "nt":
            self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        self.path.write_text("[]")
        with self.assertRaises(ValueError):
            journal.load()

    def test_only_last_compatible_route_disconnect_withdraws_the_identity(self):
        runtime = self.runtime()
        runtime._install(self.entry())
        for route in ('inbound', 'outbound'):
            runtime.connection(OTHER, True, [group_runtime.CAPABILITY], route=route)
        runtime.handle(OTHER, {'type': 'group_ready'})
        self.assertTrue(runtime.allowed(OTHER))
        runtime.connection(OTHER, False, route='outbound')
        self.assertTrue(runtime.allowed(OTHER))
        self.assertIn(OTHER, runtime.service.ready)
        runtime.connection(OTHER, False, route='inbound')
        self.assertFalse(runtime.allowed(OTHER))
        self.assertNotIn(OTHER, runtime.service.ready)

    def test_recovery_permission_archive_contains_no_pair_secret_and_reductions_precede_settings(self):
        runtime = self.runtime()
        settings = {"peers": [self.entry()]}
        group_runtime.remember_settings(self.path, settings, committed=True)
        saved = runtime.permissions.load()[OTHER]
        self.assertEqual({"group", "key", "send", "allow_drive"}, set(saved))
        self.assertTrue(saved["send"])
        settings["peers"][0]["send"] = False
        group_runtime.remember_settings(self.path, settings)
        self.assertFalse(runtime.permissions.load()[OTHER]["send"])
        settings["peers"][0]["send"] = True
        group_runtime.remember_settings(self.path, settings)
        self.assertFalse(runtime.permissions.load()[OTHER]["send"])
        group_runtime.remember_settings(self.path, settings, committed=True)
        self.assertTrue(runtime.permissions.load()[OTHER]["send"])

    def test_changed_settings_id_uses_the_retained_protected_identity_reference(self):
        seed = b"s" * 32
        GroupStore(self.path).save({"identity": {"id": OTHER, "key": group_crypto.public_key(seed)}})
        requested = []
        runtime = self.runtime(lambda ident, _: requested.append(ident) or seed)
        self.assertTrue(runtime.enabled)
        self.assertEqual([OTHER], requested)
        self.assertEqual(OTHER, GroupStore(self.path).load()["protected_id"])

    def test_legacy_journal_uses_only_a_unique_unpinned_self_identity_and_proves_its_key(self):
        seed = b"s" * 32
        own = {"id": OTHER, "key": group_crypto.public_key(seed)}
        GroupStore(self.path).save({"pins": {OWN: {"id": OWN, "key": "other"}},
            "groups": {"group": {"members": {OTHER: own, OWN: {"id": OWN, "key": "other"}}}}})
        requested = []
        runtime = self.runtime(lambda ident, _: requested.append(ident) or seed)
        self.assertTrue(runtime.enabled)
        self.assertEqual([OTHER], requested)
        wrong = self.runtime(lambda *_: b"z" * 32)
        self.assertFalse(wrong.enabled)

    def test_fresh_ordinary_pairs_wait_for_negotiation_and_known_recovery_candidates_stay_quarantined(self):
        self.settings['peers'] = [self.entry()]
        for key in ('group_id', 'group_key', 'group_generation', 'group_sponsor'):
            self.settings['peers'][0].pop(key)
        runtime = GroupRuntime({'id': OWN, 'name': 'Synthetic owner', 'platform': 'linux', 'port': 24820},
            self.path, self.book, lambda *_: True, lambda: None, seed_provider=lambda *_: b's' * 32)
        gid = runtime.call('create_group', 'Synthetic group')
        self.assertFalse(self.book.group_input_allowed(OTHER))
        self.assertFalse(self.book.group_payload_allowed(OTHER, {'type': protocol.MSG_FOCUS}))
        runtime.connection(OTHER, True, [])
        self.assertTrue(self.book.group_input_allowed(OTHER))
        descriptor = {'id': OTHER, 'name': 'Synthetic retained member', 'platform': 'windows', 'port': 24820,
                      'key': group_crypto.public_key(b'b' * 32)}
        runtime.service._commit(lambda s: s['groups'][gid]['members'].__setitem__(OTHER, descriptor))
        self.assertFalse(self.book.group_input_allowed(OTHER))

    def test_unavailable_protected_seed_keeps_existing_pairing_but_denies_group(self):
        self.settings["peers"] = [self.entry()]
        def unavailable(*_):
            raise OSError("Synthetic unavailable key store")
        runtime = self.runtime(unavailable)
        self.assertFalse(runtime.enabled)
        self.assertFalse(self.book.group_input_allowed(OTHER))
        self.settings["peers"][0].pop("group_id")
        self.assertTrue(self.book.group_input_allowed(OTHER))

    def test_no_machine_id_writes_no_identity_or_journal(self):
        # An unreadable settings.json leaves the window with no machine id; groups wait for one
        # rather than minting an identity beside a file the user may be restoring.
        seeds = []
        runtime = GroupRuntime({"id": "", "name": "Synthetic desktop", "platform": "windows", "port": 24820},
            self.path, self.book, lambda *_: True, lambda: None,
            seed_provider=lambda *args: seeds.append(args) or b"s" * 32, service_factory=Service)
        self.assertFalse(runtime.enabled)
        self.assertEqual([], seeds)
        self.assertEqual([], list(Path(self.directory.name).iterdir()))

    def test_mac_unreadable_settings_do_not_promote_fallback_identity_to_groups(self):
        tree = ast.parse((ROOT / "mac_app/kvm_bridge_app.py").read_text(encoding="utf-8"))
        tray = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TrayApp")
        init = next(node for node in tray.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
        end = next(index for index, node in enumerate(init.body) if isinstance(node, ast.Assign)
                   and any(ast.unparse(target) == "self.groups" for target in node.targets))
        start = max(index for index, node in enumerate(init.body[:end]) if isinstance(node, ast.Assign)
                    and any(ast.unparse(target) == "identity" for target in node.targets))
        target = SimpleNamespace(_send_group=lambda *_: True)

        def unreadable():
            raise ValueError("Synthetic unreadable settings")

        controller = SimpleNamespace(book=self.book, identity=lambda: {
            "id": b"a" * 16, "name": "Synthetic fallback", "platform": "macos", "port": 24820})
        namespace = dict(self=target, controller=controller, group_runtime=group_runtime,
                         protocol=protocol, SettingsError=ValueError,
                         settings_store=SimpleNamespace(path=self.path.with_name("synthetic.json"), current=unreadable))
        with patch.object(group_runtime, "protected_seed", return_value=b"s" * 32) as seed:
            exec(compile(ast.Module(body=init.body[start:end + 1], type_ignores=[]),
                         "<Mac group startup>", "exec"), namespace)
        seed.assert_not_called()
        self.assertFalse(target.groups.enabled)
        self.assertEqual([], list(Path(self.directory.name).iterdir()))

    def test_forget_records_consent_withdrawal_before_caller_deletes_pair(self):
        self.settings["peers"] = [self.entry()]
        runtime = self.runtime()
        runtime.forget_pair(self.entry()["token"])
        self.assertEqual(OTHER, runtime.service.forgotten)
        self.assertEqual(1, len(self.settings["peers"]))
        self.assertFalse(self.book.group_input_allowed(OTHER))
        self.assertFalse(self.book.group_payload_allowed(OTHER, {"type": "clipboard"}))
        self.settings["peers"][0].pop("group_id")
        self.assertFalse(self.book.group_input_allowed(OTHER))
        self.assertFalse(self.book.group_payload_allowed(OTHER, {"type": "settings"}))
        self.assertTrue(self.book.group_payload_allowed(OTHER, {"type": "group_ready"}))

    def test_unavailable_journal_blocks_group_forget_but_keeps_ordinary_forget_usable(self):
        self.settings["peers"] = [self.entry()]
        self.path.write_text("synthetic invalid journal")
        runtime = self.runtime()
        with self.assertRaises(ValueError):
            runtime.forget_pair(self.entry()["token"])
        self.settings["peers"][0].pop("group_id")
        runtime.forget_pair(self.entry()["token"])

    def test_install_preserves_provenance_and_never_enables_crossings(self):
        runtime = self.runtime()
        runtime._install(self.entry())
        stored = self.settings["peers"][0]
        self.assertEqual("synthetic-group", stored["group_id"])
        self.assertEqual(OWN, stored["group_sponsor"])
        self.assertEqual("", stored["side"])
        self.assertFalse(stored["ways"]["edge"])
        self.assertEqual([], self.settings["zones"])
        self.assertFalse(stored["clipboard_send"])
        self.assertFalse(stored["clipboard_receive"])
        self.assertFalse(self.book.group_input_allowed(OTHER))
        runtime.on_link(OTHER)
        self.assertTrue(runtime.handle(OTHER, {"type": "group_ready", "data": {}}))
        self.assertTrue(self.book.group_input_allowed(OTHER))
        runtime.on_link(OTHER)
        self.assertFalse(self.book.group_input_allowed(OTHER))

    def test_unsupported_reconnection_cannot_reuse_ready_cache(self):
        runtime = self.runtime()
        runtime._install(self.entry())
        runtime.connection(OTHER, True, ["group_intro_v1"])
        runtime.handle(OTHER, {"type": "group_ready", "data": {}})
        self.assertTrue(runtime.allowed(OTHER))
        runtime.connection(OTHER, False)
        self.assertFalse(runtime.allowed(OTHER))
        runtime.connection(OTHER, True, ["settings"])
        self.assertFalse(runtime.allowed(OTHER))
        self.assertFalse(runtime.view()["peers"][0]["available"])

    def test_surviving_negotiated_route_keeps_reconciled_permission(self):
        runtime = self.runtime()
        runtime._install(self.entry())
        runtime.connection(OTHER, True, ["group_intro_v1"], route="outbound")
        runtime.connection(OTHER, True, ["group_intro_v1"], route="inbound")
        runtime.handle(OTHER, {"type": "group_ready", "data": {}})
        self.assertTrue(runtime.allowed(OTHER))
        runtime.connection(OTHER, False, route="inbound")
        self.assertTrue(runtime.allowed(OTHER))
        runtime.connection(OTHER, False, route="outbound")
        self.assertFalse(runtime.allowed(OTHER))

    def test_introduced_links_block_every_auxiliary_namespace(self):
        entry = self.entry()
        for kind in ("clipboard", "clipboard_v2", "clipboard_bundle", "file", "file_drag", "settings",
                     "desktop_context", "desktop_action", "beam_menu", "audio_offer", "phone_layout"):
            with self.subTest(kind=kind):
                self.assertFalse(payload_allowed(entry, {"type": kind}, outgoing=True))
                self.assertFalse(payload_allowed(entry, {"type": kind}))
        for kind in ("group_remove", "group_ready", protocol.MSG_FOCUS, protocol.MSG_KEYDOWN):
            self.assertTrue(payload_allowed(entry, {"type": kind}))
        self.assertFalse(payload_allowed(None, {"type": "settings"}))

    def test_introduced_links_allow_crossing_hold_only_after_group_reconciliation(self):
        from core.owner import Owner, Send

        runtime = self.runtime()
        runtime._install(self.entry())
        source = Owner(OWN, lambda: 10.0)
        source.link_up(OTHER, True)
        source.go(OTHER)
        source.accept(OTHER, {"route": source.route})
        request = next(action.message for action in source.toggle_crossing_hold(True)
                       if isinstance(action, Send))
        response = protocol.crossing_hold_msg(**request["data"], accepted=True, local_held=False)
        for message in (request, response):
            for outgoing in (False, True):
                self.assertFalse(self.book.group_payload_allowed(OTHER, message, outgoing=outgoing))

        runtime.connection(OTHER, True, [group_runtime.CAPABILITY])
        runtime.handle(OTHER, {"type": "group_ready"})
        for message in (request, response):
            for outgoing in (False, True):
                with self.subTest(kind=message["type"], outgoing=outgoing):
                    self.assertTrue(self.book.group_payload_allowed(OTHER, message, outgoing=outgoing))
        source.crossing_hold_result(OTHER, response["data"])
        self.assertTrue(source.crossing_paused)
        self.assertEqual(source.on, OTHER)

        runtime.forget_pair(self.entry()["token"])
        for message in (request, response):
            for outgoing in (False, True):
                self.assertFalse(self.book.group_payload_allowed(OTHER, message, outgoing=outgoing))

    def test_duplicate_install_and_forget_do_not_resurrect_credentials(self):
        runtime = self.runtime()
        runtime._install(self.entry())
        runtime._install(self.entry())
        self.assertEqual(1, len(self.settings["peers"]))
        changed = dict(self.entry(), token=protocol.id_text(b"u" * 32))
        with self.assertRaises(ValueError):
            runtime._install(changed)
        runtime._forget(OTHER)
        self.assertEqual([], self.settings["peers"])
        self.assertFalse(self.book.group_input_allowed(OTHER))

    def test_enrolling_existing_pair_preserves_local_consent_but_requires_reconciliation(self):
        existing = self.entry()
        for key in ("group_id", "group_key", "group_generation", "group_sponsor"):
            existing.pop(key)
        existing.update(side="left", clipboard_send=True, clipboard_receive=True,
                        ways={"edge": True, "thirds": ["middle"]})
        self.settings["peers"] = [copy.deepcopy(existing)]
        runtime = self.runtime()
        enrolled = dict(self.entry(), group_existing=True, send=False, allow_drive=False)
        runtime._install(enrolled)
        actual = self.settings["peers"][0]
        for key in existing:
            self.assertEqual(existing[key], actual[key])
        self.assertTrue(actual["group_existing"])
        self.assertFalse(self.book.group_input_allowed(OTHER))
        self.assertTrue(payload_allowed(actual, {"type": "clipboard"}))
        self.assertTrue(payload_allowed(actual, {"type": "file"}, outgoing=True))
        self.assertFalse(self.book.group_payload_allowed(OTHER, {"type": "clipboard"}))
        self.assertTrue(self.book.group_payload_allowed(OTHER, {"type": "group_ready"}))
        runtime.service.ready.add(OTHER)
        runtime._caps[OTHER] = {"group_intro_v1"}
        runtime._refresh()
        self.assertTrue(self.book.group_payload_allowed(OTHER, {"type": "clipboard"}))
        self.assertTrue(self.book.group_payload_allowed(OTHER, {"type": "file"}, outgoing=True))


if __name__ == "__main__":
    unittest.main()
