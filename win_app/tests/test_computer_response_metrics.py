"""Real Qt computer rows display each link's own fresh response and jitter."""

from types import SimpleNamespace
import unittest

from PySide6.QtTest import QTest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout
import kvm_bridge_win as kvm
import theme
from core import protocol
from core.response_time import ResponseTime
from core.tests.responder_harness import entry, B, C, token
from machines_win import MachinesModule
import peers_view


class SampleLink:
    def __init__(self, clock):
        self.samples = ResponseTime(clock=clock)
        self.peer_samples = ResponseTime(clock=clock)
        self.connected = True

    def live(self):
        return self.connected

    @property
    def response_time_ms(self):
        return self.samples.response_time_ms

    @property
    def response_jitter_ms(self):
        return self.samples.jitter_ms

    @property
    def peer_response_time_ms(self):
        return self.peer_samples.response_time_ms


class ComputerResponseBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.assertTrue(self.app.font().family().lower().startswith("hanken"),
                        "geometry requires the bundled Hanken Grotesk font")
        self.entries = [entry(B, "Synthetic workstation with a long machine name"),
                        entry(C, "Synthetic laptop")]
        self.window = QWidget()
        layout = QVBoxLayout(self.window)
        noop = lambda *_: None
        self.machines = MachinesModule(noop, noop, noop, noop, noop, noop, peer_kind="computer")
        layout.addWidget(self.machines)
        self.outgoing, self.incoming = {}, {}
        self.host = SimpleNamespace(
            _config=None, machines=self.machines,
            sender=SimpleNamespace(links=SimpleNamespace(_link=lambda peer: self.outgoing.get(peer))),
            server=SimpleNamespace(
                response_time_ms=lambda peer: self.incoming[peer].response_time_ms if peer in self.incoming else None,
                response_jitter_ms=lambda peer: self.incoming[peer].response_jitter_ms if peer in self.incoming else None,
                peer_response_time_ms=lambda peer: self.incoming[peer].peer_response_time_ms if peer in self.incoming else None),
            _peer_items=lambda peers: [(item, item["name"],
                peers_view.describe(item, item["name"], up=False, driving=False, input_there=False,
                                    kind="", status="", waking=False), "Synthetic computer") for item in peers])
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.show()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def refresh(self):
        kvm.WindowsApplication._set_machine_peers(self.host, self.entries)
        for row in self.machines.rows.values():
            row.more.set_open(True)
        self.app.processEvents()
        return [self.machines.rows[item["token"]] for item in self.entries if item.get("port") != 0]


class ComputerResponseMetricsTests(ComputerResponseBase):
    def setUp(self):
        super().setUp()
        self.now = 10.0
        self.first, self.second = SampleLink(lambda: self.now), SampleLink(lambda: self.now)
        self.first_id, self.second_id = [protocol.read_id(entry["id"]) for entry in self.entries]
        self.outgoing[self.first_id] = self.first
        self.incoming[self.second_id] = self.second

    def echo(self, link, milliseconds):
        identifier = link.samples.new_probe()
        link.samples.sent(identifier)
        self.now += milliseconds / 1000
        self.assertTrue(link.samples.echoed(identifier))

    def test_two_computers_refresh_independently_without_replacing_rows(self):
        self.echo(self.first, 12)
        self.echo(self.first, 20)
        self.echo(self.second, 31)
        self.echo(self.second, 31)
        self.first.peer_samples.report(42)
        self.second.peer_samples.report(37)
        first, second = self.refresh()
        self.assertEqual(first.response_metrics.text(), "Here:\u00a020 ms\u00a0·\u00a0Other computer:\u00a042 ms\u00a0·\u00a0Variation:\u00a08 ms")
        self.assertEqual(second.response_metrics.text(), "Here:\u00a031 ms\u00a0·\u00a0Other computer:\u00a037 ms\u00a0·\u00a0Variation:\u00a00 ms")
        self.assertTrue(first.response_metrics.isVisibleTo(first))
        self.assertTrue(second.response_metrics.isVisibleTo(second))
        self.echo(self.first, 15)
        updated = self.refresh()
        self.assertIs(updated[0], first)
        self.assertIs(updated[1], second)
        self.assertEqual(first.response_metrics.text(), "Here:\u00a015 ms\u00a0·\u00a0Other computer:\u00a042 ms\u00a0·\u00a0Variation:\u00a05 ms")
        self.assertEqual(second.response_metrics.text(), "Here:\u00a031 ms\u00a0·\u00a0Other computer:\u00a037 ms\u00a0·\u00a0Variation:\u00a00 ms")
        self.assertTrue(first.response_metrics.isVisibleTo(first))
        self.assertTrue(second.response_metrics.isVisibleTo(second))
        self.assertIn("round trip", first.response_metrics.toolTip())
        self.assertIn("round trip", first.response_metrics.accessibleDescription())
        phone = entry(bytes([44]) * 16, "Synthetic phone", token=token(44), port=0, platform="ios")
        self.entries.append(phone)
        self.refresh()
        self.assertNotIn(phone["token"], self.machines.rows)

    def test_pending_expired_and_disconnected_links_have_no_stale_measurement(self):
        self.echo(self.first, 0)
        first, second = self.refresh()
        # Since 0d3be1fdf, unavailable values are omitted and an empty readout is hidden.
        self.assertEqual(first.response_metrics.text(), "Here:\u00a00 ms")
        self.assertEqual(second.response_metrics.text(), "")
        self.assertTrue(first.response_metrics.isVisibleTo(first))
        self.assertFalse(second.response_metrics.isVisibleTo(second))
        self.now += 3.001
        self.refresh()
        self.assertEqual(first.response_metrics.text(), "")
        self.assertFalse(first.response_metrics.isVisibleTo(first))
        self.echo(self.first, 10)
        self.first.connected = False
        self.refresh()
        self.assertEqual(first.response_metrics.text(), "")
        self.assertFalse(first.response_metrics.isVisibleTo(first))


class ComputerResponseGeometryTests(ComputerResponseBase):
    def test_one_and_five_computers_keep_the_readout_inside_the_narrow_row(self):
        original = self.entries + [entry(bytes([value]) * 16,
            "A synthetic computer with an exceptionally long name", token=token(value))
            for value in (41, 42, 43)]
        for computer in original:
            self.outgoing[protocol.read_id(computer["id"])] = SimpleNamespace(
                live=lambda: True, response_time_ms=20, peer_response_time_ms=42, response_jitter_ms=8,
            )
        for count in (1, 5):
            self.entries = original[:count]
            for appearance in ("dark", "light"):
                theme.set_dark(appearance == "dark")
                self.window.setStyleSheet(theme.stylesheet())
                for width in (640, 900):
                    with self.subTest(computers=count, appearance=appearance, width=width):
                        self.window.resize(width, 700)
                        rows = self.refresh()
                        QTest.qWait(250)
                        for _ in range(8):
                            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                            self.app.processEvents()
                        self.assertEqual(len(rows), count)
                        for row in rows:
                            # Grouped cards show the readout on its own line under the facts (c12a99f6a).
                            for label in (row.facts, row.response_metrics):
                                self.assertTrue(label.isVisibleTo(row))
                                rect = label.rect()
                                rect.moveTopLeft(label.mapTo(row, QPoint()))
                                self.assertGreaterEqual(rect.left(), 0)
                                self.assertLessEqual(rect.right(), row.width())
                                self.assertGreaterEqual(rect.top(), 0)
                                self.assertLessEqual(rect.bottom(), row.height())
                                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
