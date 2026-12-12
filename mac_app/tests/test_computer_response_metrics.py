"""Computer rows keep independent live response and round-trip variation readouts."""

from types import SimpleNamespace
from core import protocol
from core.response_time import ResponseTime
from mac_app.tests.design_offscreen import AppKit, settle
from mac_app.tests.test_machines_panel import Base, FIRST, SECOND, SECOND_TOKEN, THIRD_TOKEN
from fake_link import FakeLink


class SampleLink(FakeLink):
    def __init__(self, clock, token, peer, book):
        super().__init__(token, book, None)
        self.samples = ResponseTime(clock=clock)
        self.peer_samples = ResponseTime(clock=clock)
        self.connected = True
        self._live = True
        self.peer_id = peer
        self.kind, self.status = "connected", "Connected"

    def live(self):
        return self.connected

    def stop(self, wait=True):
        self.connected = False
        super().stop(wait=wait)

    @property
    def response_time_ms(self):
        return self.samples.response_time_ms

    @property
    def response_jitter_ms(self):
        return self.samples.jitter_ms

    @property
    def peer_response_time_ms(self):
        return self.peer_samples.response_time_ms


class ComputerResponseMetricsTests(Base):
    def assert_metrics(self, label, token, expected):
        text = str(label.view.stringValue())
        self.assertEqual(text, ' · '.join(part for part in (label.facts_prefix, expected) if part))
        # Disk usage reads on its own note under the facts line, for the same computer.
        self.assertEqual(str(self.panel._disk_notes[token].view.stringValue()), self.panel._disk_text(token))

    def setUp(self):
        super().setUp()
        self.now = 10.0
        self.pair(FIRST, SECOND_TOKEN, "First workstation")
        self.pair(SECOND, THIRD_TOKEN, "Second workstation")
        self.first = SampleLink(lambda: self.now, SECOND_TOKEN, FIRST, self.controller.book)
        self.second = SampleLink(lambda: self.now, THIRD_TOKEN, SECOND, self.controller.book)
        self.controller.links[SECOND_TOKEN] = self.first
        peer = protocol.read_id(SECOND)
        self.window.windows_input = SimpleNamespace(server=SimpleNamespace(
            links=lambda: {peer} if self.second.connected else set(),
            disk_usage_of=lambda ident: None,
            response_time_ms=lambda ident: self.second.response_time_ms if ident == peer else None,
            response_jitter_ms=lambda ident: self.second.response_jitter_ms if ident == peer else None,
            peer_response_time_ms=lambda ident: self.second.peer_response_time_ms if ident == peer else None))

    def echo(self, link, milliseconds):
        identifier = link.samples.new_probe()
        link.samples.sent(identifier)
        self.now += milliseconds / 1000
        self.assertTrue(link.samples.echoed(identifier))

    def test_two_computers_refresh_independently_without_rebuilding_rows(self):
        self.echo(self.first, 12)
        self.echo(self.first, 20)
        self.echo(self.second, 31)
        self.echo(self.second, 31)
        self.first.peer_samples.report(42)
        self.second.peer_samples.report(37)
        self.panel.refresh()
        first = self.panel._response_labels[SECOND_TOKEN]
        second = self.panel._response_labels[THIRD_TOKEN]
        self.assert_metrics(first, SECOND_TOKEN, "Here:\u00a020 ms · Other computer:\u00a042 ms · Variation:\u00a08 ms")
        self.assert_metrics(second, THIRD_TOKEN, "Here:\u00a031 ms · Other computer:\u00a037 ms · Variation:\u00a00 ms")
        original = tuple(self.panel.list.arrangedSubviews())
        self.echo(self.first, 15)
        self.panel.refresh()
        self.assertEqual(tuple(self.panel.list.arrangedSubviews()), original)
        self.assertIs(self.panel._response_labels[SECOND_TOKEN], first)
        self.assert_metrics(first, SECOND_TOKEN, "Here:\u00a015 ms · Other computer:\u00a042 ms · Variation:\u00a05 ms")
        self.assert_metrics(second, THIRD_TOKEN, "Here:\u00a031 ms · Other computer:\u00a037 ms · Variation:\u00a00 ms")
        self.assertIn("round trip", first.view.toolTip())
        self.assertIn("round trip", first.view.accessibilityHelp())

    def test_expiry_disconnection_and_first_sample_never_reuse_another_computer(self):
        self.echo(self.first, 0)
        self.panel.refresh()
        self.assert_metrics(self.panel._response_labels[SECOND_TOKEN], SECOND_TOKEN,
                         "Here:\u00a00 ms")
        self.assert_metrics(self.panel._response_labels[THIRD_TOKEN], THIRD_TOKEN, "")
        self.now += 3.001
        self.panel.refresh()
        self.assert_metrics(self.panel._response_labels[SECOND_TOKEN], SECOND_TOKEN,
                         "")
        self.echo(self.first, 10)
        self.first.connected = False
        self.panel.refresh()
        self.assert_metrics(self.panel._response_labels[SECOND_TOKEN], SECOND_TOKEN,
                         "")


class ComputerResponseGeometryTests(Base):
    def test_one_and_five_computers_keep_the_readout_inside_the_narrow_row(self):
        from core import pairing

        for count in (1, 5):
            if count == 5:
                self.pair(FIRST, SECOND_TOKEN, "First workstation")
                self.pair(SECOND, THIRD_TOKEN, "Second workstation")
                for value in (41, 42):
                    self.pair(protocol.id_text(bytes([value]) * 16),
                              pairing._b64(bytes([value]) * 32),
                              "A synthetic computer with an exceptionally long name")
            for appearance in ("dark", "light"):
                self.window._apply_appearance(appearance)
                for width in (640, 900):
                    with self.subTest(computers=count, appearance=appearance, width=width):
                        self.window.window.setFrame_display_(((100000, 100000), (width, 700)), False)
                        self.panel.refresh()
                        settle(self.window.window)
                        self.assertEqual(len(self.panel._response_labels), count)
                        for readout in self.panel._response_labels.values():
                            view = readout.view
                            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                            rect = view.convertRect_toView_(view.bounds(), self.panel.list)
                            self.assertGreaterEqual(rect.origin.x, -1)
                            self.assertLessEqual(rect.origin.x + rect.size.width,
                                                 self.panel.list.bounds().size.width + 1)
                            needed = view.cell().cellSizeForBounds_(
                                AppKit.NSMakeRect(0, 0, view.bounds().size.width, 1000)).height
                            self.assertGreaterEqual(view.bounds().size.height + 1, needed)
