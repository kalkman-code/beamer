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
        self.assertEqual(str(self.panel._facts_labels[token].view.stringValue()), label.facts_prefix)
        self.assertEqual(str(label.view.stringValue()), expected)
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
                        for more in self.panel.computer_more.values():
                            more.set_open(True)
                        settle(self.window.window)
                        self.assertEqual(len(self.panel._response_labels), count)
                        self.assertEqual(len(self.panel._facts_labels), count)
                        for readout in (*self.panel._facts_labels.values(), *self.panel._response_labels.values()):
                            view = readout.view
                            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                            rect = view.convertRect_toView_(view.bounds(), self.panel.list)
                            self.assertGreaterEqual(rect.origin.x, -1)
                            self.assertLessEqual(rect.origin.x + rect.size.width,
                                                 self.panel.list.bounds().size.width + 1)
                            needed = view.cell().cellSizeForBounds_(
                                AppKit.NSMakeRect(0, 0, view.bounds().size.width, 1000)).height
                            self.assertGreaterEqual(view.bounds().size.height + 1, needed)

    def test_more_readout_height_stays_constant_across_values_and_languages(self):
        from unittest import mock
        from core import disk_usage, i18n, pairing
        import theme

        self.addCleanup(i18n.install, "en")
        self.pair(FIRST, SECOND_TOKEN, "First workstation", hw="00:00:5E:00:53:01")
        self.pair(SECOND, THIRD_TOKEN, "Second workstation", hw="00:00:5E:00:53:02")
        for value in (41, 42):
            tok = pairing._b64(bytes([value]) * 32)
            self.pair(protocol.id_text(bytes([value]) * 16), tok,
                      "A synthetic computer with an exceptionally long name",
                      hw=f"00:00:5E:00:53:{value:02X}")
        now = 10.0
        links = {}
        for peer in self.controller.book.peers():
            link = SampleLink(lambda: now, peer["token"], peer["id"], self.controller.book)
            self.controller.links[peer["token"]] = link
            links[peer["token"]] = link

        samples = (
            (None, None, None, ""),
            (0, None, None, None),
            (4, 5, 1, {"total": 100_000_000_000, "used": 12_000_000_000, "free": 88_000_000_000}),
            (12, 42, 8, {"total": 2_000_000_000_000, "used": 1_234_500_000_000, "free": 765_500_000_000}),
            (9999, 12345, 999, {"total": 99_000_000_000_000, "used": 88_888_800_000_000, "free": 10_111_200_000_000}),
            (None, 42, None, None),
            (15, None, 3, ""),
            (None, None, None, ""),
        )
        for width in (640, 900):
            self.window.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            self.panel.refresh(force_rows=True)
            for more in self.panel.computer_more.values():
                more.set_open(True)
            settle(self.window.window)
            self.assertEqual(len(self.panel._response_labels), 5)
            tokens_list = list(self.panel._response_labels)
            expected_facts_height = round(self.panel._facts_stacks[tokens_list[0]].bounds().size.height, 2)
            for tok in tokens_list:
                self.assertEqual(round(self.panel._facts_stacks[tok].bounds().size.height, 2), expected_facts_height)
                for readout in (self.panel._facts_labels[tok], self.panel._response_labels[tok], self.panel._disk_notes[tok]):
                    view = readout.view
                    self.assertFalse(view.cell().wraps())
                    self.assertEqual(view.cell().lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
                    self.assertEqual(view.maximumNumberOfLines(), 1)
                font = theme.font(theme.TYPE["small"], tabular=True)
                self.assertTrue(theme._is_tabular_nsfont(font))
                narrow_digits = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                    "1111 ms", {AppKit.NSFontAttributeName: font}).size().width
                wide_digits = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                    "8888 ms", {AppKit.NSFontAttributeName: font}).size().width
                self.assertAlmostEqual(narrow_digits, wide_digits, delta=0.05)

            for lang in (*i18n.LANGUAGES, "qps"):
                i18n.install(lang)
                self.panel.refresh(force_rows=True)
                for more in self.panel.computer_more.values():
                    more.set_open(True)
                settle(self.window.window)
                row_views = tuple(self.panel.list.arrangedSubviews())
                lang_baseline = [
                    (expected_facts_height,
                     round(self.panel.computer_more[tok].view.bounds().size.height, 2),
                     round(row_view.bounds().size.height, 2))
                    for tok, row_view in zip(tokens_list, row_views)
                ]
                for response, peer_response, jitter, usage in samples:
                    disk_text = usage if isinstance(usage, str) else disk_usage.describe(usage)
                    with self.subTest(width=width, lang=lang, response=response,
                                      peer_response=peer_response, jitter=jitter), \
                            mock.patch.object(self.panel, "_disk_text", return_value=disk_text):
                        for link in links.values():
                            link.samples = ResponseTime(clock=lambda: now)
                            link.peer_samples = ResponseTime(clock=lambda: now)
                            if response is not None:
                                if jitter is not None:
                                    link.samples.report(max(0, response - jitter))
                                link.samples.report(response)
                            if peer_response is not None:
                                link.peer_samples.report(peer_response)
                        self.panel.refresh()
                        settle(self.window.window)
                        self.assertEqual(tuple(self.panel.list.arrangedSubviews()), row_views)
                        for tok, row_view, expected in zip(tokens_list, row_views, lang_baseline):
                            actual = (
                                round(self.panel._facts_stacks[tok].bounds().size.height, 2),
                                round(self.panel.computer_more[tok].view.bounds().size.height, 2),
                                round(row_view.bounds().size.height, 2),
                            )
                            self.assertEqual(actual, expected)
                            for readout in (self.panel._facts_labels[tok],
                                            self.panel._response_labels[tok],
                                            self.panel._disk_notes[tok]):
                                view = readout.view
                                if view.isHiddenOrHasHiddenAncestor():
                                    continue
                                rect = view.convertRect_toView_(view.bounds(), self.panel.list)
                                self.assertGreaterEqual(rect.origin.x, -1)
                                self.assertLessEqual(rect.origin.x + rect.size.width,
                                                     self.panel.list.bounds().size.width + 1)
                                needed = view.cell().cellSizeForBounds_(
                                    AppKit.NSMakeRect(0, 0, view.bounds().size.width, 1000)).height
                                self.assertGreaterEqual(view.bounds().size.height + 1, needed)
