"""The Mac window in translated and pseudo-localised forms, built offscreen.

In the pseudo-language every string that went through core.i18n is bracketed, so text that is not
bracketed skipped tr(). German and Russian exercise the longest layouts, and Simplified Chinese is
measured at the narrowest window width.
"""

import gc
import itertools
import os
import re
import resource
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

from core.i18n import install, tr
sys.path.insert(0, str(Path(__file__).resolve().parent))
from window_teardown import release_window  # before the app: its queued calls go through the guard

# macOS reports ru_maxrss in bytes. Leave room for large Retina document bitmaps
# while stopping a regression before it can put the host under memory pressure.
MAX_RENDER_RSS = 4 * 1024**3


def walk(AppKit, view):
    yield view
    if isinstance(view, (AppKit.NSTextField, AppKit.NSButton)):
        return
    for child in view.subviews():
        if not child.isHidden():
            yield from walk(AppKit, child)


class _Localised(unittest.TestCase):
    LANGUAGE = ""

    @classmethod
    def setUpClass(cls):
        import objc

        cls.enterClassContext(objc.autorelease_pool())
        cls.addClassCleanup(gc.collect)
        # Cleanups run in reverse order: restore the environment before reinstalling English.
        cls.addClassCleanup(install, "en")
        cls.enterClassContext(mock.patch.dict(os.environ, {"BEAMER_LANGUAGE": cls.LANGUAGE}))
        install("auto")
        from mac_app.tests.design_offscreen import AppKit, offscreen_control_window
        import shell_windows_mac

        shells = mock.patch.object(shell_windows_mac, 'windows', return_value=[])
        shells.start()
        cls.addClassCleanup(shells.stop)
        cls.AppKit = AppKit
        cls.control = None
        cls.addClassCleanup(cls._release_control)
        # The fixture closes the window, stops clocks and releases its preview surfaces
        # before _release_control removes observers and drops the class reference.
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)

    def setUp(self):
        import objc
        self.enterContext(objc.autorelease_pool())

    @classmethod
    def _release_control(cls):
        control = cls.control
        del cls.control
        if control is None or not getattr(control, "__dict__", None):
            return
        centre = cls.AppKit.NSNotificationCenter.defaultCenter()
        observer = getattr(control, "scroller_style_observer", None)
        if observer is not None:
            centre.removeObserver_(observer)
            control.scroller_style_observer = None
        watch = getattr(control, "appearance_watch", None)
        if watch is not None:
            watch.callback = None
        # Detaching the content view can trigger layout on a closed window.
        # Match the app's close path and leave the view attached.
        window = getattr(control, "window", None)
        if window is not None:
            window.setDelegate_(None)
        release_window(control)


class PseudoLanguageTests(_Localised):
    LANGUAGE = "qps"

    def test_supplied_name_is_preserved_before_the_translated_unavailable_suffix(self):
        from core.i18n import tr

        name = "Synthetic computer 1"
        self._assert_translated(name + tr(" · unavailable"), {name})
        for invalid in (name + " · unavailable", tr(name) + tr(" · unavailable")):
            with self.subTest(text=invalid), self.assertRaises(AssertionError):
                self._assert_translated(invalid, {name})

    def test_settings_pages_and_pairing_window_translate_visible_text(self):
        from core import clipboard, mobile_access, pairing, shortcut_customiser
        import mobile_page
        from mac_app.tests.design_offscreen import settle
        from key_codes import KEY_SYMBOLS, KEY_TITLES

        control = self.control
        # The synthetic config supplies the peer, its address and port; the machine running the test
        # shows its own name and its displays' names; recorded keys show their names and glyphs.
        supplied = {"Windows PC", "192.0.2.20", "24820", "synthetic-render-only",
                    ", ".join(clipboard.DEFAULT_EXCLUSIONS),
                    socket.gethostname(), socket.gethostname().split(".", 1)[0]}
        supplied.update(str(screen.localizedName()) for screen in self.AppKit.NSScreen.screens())
        supplied.update(pairing.POCKET_URLS.values())
        supplied.update(peer["name"] for peer in control.settings_store.current()["peers"])
        from core import peerlist
        peers = control.settings_store.current()["peers"]
        for group in (peerlist.desktops(peers), [peer for peer in peers if peerlist.is_phone(peer)]):
            names = [str(peer.get("label") or peer.get("name") or "") for peer in group]
            names = [name for name in names if name]
            if names:
                supplied.add(tr("{count} paired").format(count=len(group)) + " · " + ", ".join(names))
        supplied.update(peer["name"] + tr(" · unavailable")
                        for peer in control.settings_store.current()["peers"])
        supplied.update(url.removeprefix("https://") for url in pairing.POCKET_URLS.values())
        # The address under the download QR is typed as shown, not translated.
        supplied.add(mobile_page.shown_url(mobile_access.DOWNLOAD_URL))
        supplied.update(KEY_TITLES.values())
        # A recorded combination (a virtual-desktop shortcut) joins modifier and key names.
        names = {"Control", "Option", "Shift", "Command"} | set(KEY_TITLES.values()) | {"Left", "Right", "Up", "Down"}
        supplied.update(f"{mod} {key}" for mod in ("Control", "Option", "Shift", "Command") for key in names)
        supplied.update(KEY_SYMBOLS.values())
        supplied.update(f"{symbol} {KEY_TITLES[key]}" for key, symbol in KEY_SYMBOLS.items())
        for row in control.app_shortcut_customiser.rows.values():
            supplied.update(shortcut_customiser.keycaps(row['entry'].value, 'mac'))
        supplied.add(control.home_chord._title())
        for key in control.pages:
            control._select_page(key)
            settle(control.window)
            with self.subTest(page=key):
                self._assert_qps_text(walk(self.AppKit, control.window.contentView()), supplied)
        control._select_page("computers")
        control.panel._toggle_sheet()
        settle(control.window)
        self._assert_qps_text(walk(self.AppKit, control.window.contentView()), supplied)
        self.assertFalse(control.window.isVisible())

    def _assert_qps_text(self, views, supplied):
        for view in views:
            if isinstance(view, self.AppKit.NSTextField):
                text = str(view.attributedStringValue().string())
            elif isinstance(view, self.AppKit.NSButton):
                text = str(view.title())
                if isinstance(view, self.AppKit.NSPopUpButton):
                    for index in range(view.numberOfItems()):
                        self._assert_translated(str(view.itemTitleAtIndex_(index)), supplied)
            else:
                continue
            self._assert_translated(text, supplied)
            label = view.accessibilityLabel()
            if label:
                self._assert_translated(str(label), supplied)

    def _assert_translated(self, text, supplied):
        text = text.strip().removesuffix(" ›")
        if text.startswith(("✓ ", "+ ")):
            text = text[2:]
        if not text or text == "›" or text in supplied or set(text) <= set("0123456789 ·:/.-%"):
            return
        from core.i18n import tr
        for suffix in (tr(" · unavailable"), " · " + tr("Offline")):
            if text.endswith(suffix):
                self.assertIn(text[:-len(suffix)], supplied, repr(text))
                return
        if re.fullmatch(r"\d+(?:\.\d+)?(?: ms| px| pt| s|%)", text):
            return
        if re.fullmatch(r"— (?:ms|px|pt|s)", text):
            return
        if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
            return
        # Language names stay in their own language; key symbols and the product name are not prose.
        if text in {"Beamer", "English", "Italiano", "Español", "Deutsch", "Français",
                    "Português (Brasil)", "简体中文", "Русский", "Türkçe", "⌃", "⌥", "⇧", "⌘"}:
            return
        self.assertTrue(text.startswith("⟦") and text.endswith("⟧"), repr(text))


class ItalianLayoutTests(_Localised):
    LANGUAGE = "it"

    def test_comparison_answers_fit_at_compact_and_wide_widths(self):
        from mac_app.tests.design_offscreen import settle

        control = self.control
        control._select_page("parity")
        for width in (640, 1100, 1728, 640):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                self._assert_label_geometry(control.pages["parity"].documentView())
                for _feature, answers in control.systems_comparison.rows:
                    self.assertEqual(len(answers), 4)
                    self.assertTrue(all(answer.cell().wraps() for answer in answers))
        self.assertFalse(control.window.isVisible())

    def test_design_triggers_reflow_after_width_only_resize(self):
        from mac_app.tests.design_offscreen import settle

        control = self.control
        control._select_page("design")
        minimum = max(320, control.window.minSize().width)
        for width in (minimum, 1440, minimum):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                self._assert_label_geometry(control.style_for_select.view)
                frames = [cell.frame() for _key, cell, _words in control.style_for_select.cells]
                for frame in frames:
                    self.assertAlmostEqual(frame.size.width, frames[0].size.width, delta=1)
                    self.assertAlmostEqual(frame.size.height, frames[0].size.height, delta=1)

    def test_shake_sensitivity_choices_fit_beside_the_heading(self):
        from mac_app.tests.design_offscreen import settle

        control = self.control
        control._select_page("crossing")
        control.window.setFrame_display_(
            ((100000, 100000), (max(320, control.window.minSize().width), 900)), False)
        figure = control.shake_sensitivity
        original = figure.value
        try:
            for value, _title in figure.choices:
                figure.value = value
                settle(control.window)
                with self.subTest(sensitivity=value):
                    self._assert_label_geometry(control.pages["crossing"].documentView())
                    self.assertFalse(figure.view.hasAmbiguousLayout())
        finally:
            figure.value = original
        self.assertFalse(control.window.isVisible())

    def fit_states(self):
        from mac_app.tests.design_offscreen import settle
        from feature_details import _DisclosureStack
        control = self.control
        for key, width in itertools.product(control.pages, (max(320, control.window.minSize().width), 1440)):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control._select_page(key)
            settle(control.window)
            yield key, width, "page"
            if key == "computers":
                control.panel._toggle_sheet()
                settle(control.window)
                yield key, width, "pairing"
                control.panel._toggle_sheet()
            ledger = control.capability_ledgers.get(key)
            if ledger is not None:
                for capability in ledger.sections:
                    ledger.show_extras(capability in ledger.extra_keys)
                    ledger.select(capability)
                    settle(control.window)
                    for disclosure in list(walk(self.AppKit, control.pages[key].documentView())):
                        if isinstance(disclosure, _DisclosureStack) and disclosure.feature_body.isHidden():
                            disclosure.feature_button.target.fire_(None)
                    settle(control.window)
                    yield key, width, capability

    def test_labels_fit_at_the_narrowest_window(self):
        import objc

        control = self.control
        for key, width, state in self.fit_states():
            with objc.autorelease_pool(), self.subTest(page=key, width=width, state=state):
                print(f"RENDER Mac {self.LANGUAGE} {width:g} {key} {state}", flush=True)
                root = control.pages[key].documentView()
                self._assert_raster(root)
                self._assert_label_geometry(root)
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            self.assertLess(peak, MAX_RENDER_RSS,
                            f"render peak {peak / 1024**3:.2f} GiB after {self.LANGUAGE} {width:g} {key} {state}")
        self.assertFalse(control.window.isVisible())

    def _assert_raster(self, root):
        from mac_app.tests.design_offscreen import raster

        image = raster(root)
        self.assertGreater(image.pixelsWide(), 0)
        self.assertGreater(image.pixelsHigh(), 0)

    def _assert_label_geometry(self, root):
        AppKit = self.AppKit

        def describe(label):
            chain = []
            view = label
            while view is not None and view != root:
                frame = view.frame()
                owner = getattr(view, "__dict__", {}).get("owner")
                state = ""
                if owner is not None:
                    if hasattr(owner, "stacked"):
                        state += f" stacked={owner.stacked}"
                    if hasattr(owner, "count"):
                        state += f" columns={owner.count}"
                chain.append(f"{type(view).__name__}@{frame.origin.x:g},{frame.origin.y:g},"
                             f"{frame.size.width:g},{frame.size.height:g}{state}")
                view = view.superview()
            return " < ".join(chain)

        def assert_height(measured, label, text):
            available = label.bounds().size.height + 1.5
            if measured > available:
                self.fail(f"{str(text.string())!r}: height {measured:g} > {available:g}; {describe(label)}")

        state_rows = {id(row.state.view): row for ledger in self.control.capability_ledgers.values()
                      for row in ledger.rows.values() if getattr(row, "state", None) is not None}
        # Grouped Design sections carry no state pill; only a section that still has one is a state row.
        state_rows.update({id(section.row.state.view): section.row
                           for section in self.control.design_sections
                           if getattr(section.row, "state", None) is not None})
        labels = [view for view in walk(AppKit, root)
                  if isinstance(view, (AppKit.NSTextField, AppKit.NSButton))]
        for label in labels:
            if isinstance(label, AppKit.NSButton):
                if isinstance(label, AppKit.NSPopUpButton):
                    selected = label.indexOfSelectedItem()
                    try:
                        for index in range(label.numberOfItems()):
                            label.selectItemAtIndex_(index)
                            self.control.window.contentView().layoutSubtreeIfNeeded()
                            text = label.attributedTitle()
                            available = label.cell().drawingRectForBounds_(label.bounds()).size.width
                            with self.subTest(choice=str(text.string())):
                                self.assertGreater(available, 0)
                                if text.size().width <= available + 1:
                                    self.assertLessEqual(text.size().width, available + 1, str(text.string()))
                                else:
                                    # Native menu faces are bounded; their menu and spoken value retain the complete choice.
                                    self.assertEqual(label.cell().lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
                                    self.assertEqual(label.toolTip(), str(text.string()))
                                    self.assertEqual(label.itemAtIndex_(index).toolTip(), str(text.string()))
                                    self.assertEqual(label.accessibilityValue(), str(text.string()))
                    finally:
                        label.selectItemAtIndex_(selected)
                        self.control.window.contentView().layoutSubtreeIfNeeded()
                    continue
                text = label.attributedTitle()
                available = label.cell().drawingRectForBounds_(label.bounds()).size.width
                if label.cell().wraps():
                    measured = text.boundingRectWithSize_options_(
                        (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    assert_height(measured.size.height, label, text)
                else:
                    self.assertLessEqual(text.size().width, available + 1, str(text.string()))
            else:
                text = label.attributedStringValue()
                available = label.cell().drawingRectForBounds_(label.bounds()).size.width
                if id(label) in state_rows:
                    self.assertGreater(available, 0, str(text.string()))
                    if text.length():
                        paragraph = text.attribute_atIndex_effectiveRange_(
                            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
                        # Row style C's value pill wraps; the older rows truncate.
                        self.assertIn(paragraph.lineBreakMode(),
                                      (AppKit.NSLineBreakByTruncatingTail, AppKit.NSLineBreakByWordWrapping))
                    self.assertEqual(label.toolTip(), str(text.string()))
                    self.assertIn(str(text.string()), str(state_rows[id(label)].view.accessibilityValue()))
                    measured = text.boundingRectWithSize_options_(
                        (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    assert_height(measured.size.height, label, text)
                    if not label.cell().wraps():
                        self.assertLessEqual(text.size().width, available + 1, str(text.string()))
                elif label.cell().isScrollable():
                    continue
                elif label.cell().wraps():
                    measured = text.boundingRectWithSize_options_(
                        (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    assert_height(measured.size.height, label, text)
                else:
                    self.assertLessEqual(text.size().width, available + 1, str(text.string()))
        def shown(view):
            # Only the part a scroller's clip shows can overlap: a register's rows beyond its
            # clip lie under the detail well in page coordinates but are never drawn there.
            bounds = (view.alignmentRectForFrame_(view.bounds()) if isinstance(view, AppKit.NSTextField)
                      else AppKit.NSInsetRect(view.bounds(), 0, 4) if isinstance(view, AppKit.NSPopUpButton)
                      else view.bounds())
            rect = view.convertRect_toView_(bounds, root)
            parent = view.superview()
            while parent is not None and parent != root:
                if isinstance(parent, AppKit.NSClipView):
                    rect = AppKit.NSIntersectionRect(rect, parent.convertRect_toView_(parent.bounds(), root))
                parent = parent.superview()
            return rect

        frames = [(label, shown(label)) for label in labels
                  if not isinstance(label, AppKit.NSButton) or label.title()]
        for index, (first, rect) in enumerate(frames):
            for second, other in frames[index + 1:]:
                overlap = AppKit.NSIntersectionRect(rect, other)
                if overlap.size.width > 1 and overlap.size.height > 1:
                    first_text = first.title() if isinstance(first, AppKit.NSButton) else first.stringValue()
                    second_text = second.title() if isinstance(second, AppKit.NSButton) else second.stringValue()
                    self.fail(f"labels overlap: {first_text!r} and {second_text!r}; "
                              f"{describe(first)} / {describe(second)}")


class GermanLayoutTests(ItalianLayoutTests):
    LANGUAGE = "de"


class RussianLayoutTests(ItalianLayoutTests):
    LANGUAGE = "ru"


class SimplifiedChineseLayoutTests(ItalianLayoutTests):
    LANGUAGE = "zh_Hans"


class EnglishLayoutTests(ItalianLayoutTests):
    LANGUAGE = "en"


class FrenchLayoutTests(ItalianLayoutTests):
    LANGUAGE = "fr"


class SpanishLayoutTests(ItalianLayoutTests):
    LANGUAGE = "es"


class BrazilianPortugueseLayoutTests(ItalianLayoutTests):
    LANGUAGE = "pt_BR"


class TurkishLayoutTests(ItalianLayoutTests):
    LANGUAGE = "tr"


class PseudoLayoutTests(ItalianLayoutTests):
    LANGUAGE = "qps"


if __name__ == "__main__":
    unittest.main()
