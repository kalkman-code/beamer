"""The 1.6 alpha's marks in the Qt window: every surface core.alpha lists carries its badge, every
1.6 setting is under one, and each badge fits the narrowest window. Offscreen, synthetic settings,
one module per process."""

import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication, QLabel, QWidget

import test_crossing_page_parity as fixture
import app_config
import effect_library
import kvm_bridge_win as kvm
import pages_win
import theme
import tokens
import widgets
from core import alpha, feature_flags

# Built only with something this fixture does not have: a paired phone on a Windows host, or no
# paired desktop at all (that one has its own test below).
NEEDS_OTHER_STATE = {"overview-phone-context", "overview-use-on-this-pc"}
# Not constructed while its feature flag is off.
NOT_BUILT = {"connection-audio-follow"} if not feature_flags.AUDIO_FOLLOW_ENABLED else set()
# Custom colour shares the Effects heading's marker in the Design browser.
CATALOGUE_COVERED = {"design-custom-colour"}


def settle(app):
    for _ in range(6):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()


def marks_in(window):
    """{surface: [widgets]} for every Alpha mark the window holds, badge, sidebar row or effect row."""
    found = {}
    for badge in window.findChildren(widgets.AlphaBadge):
        found.setdefault(badge.surface, []).append(badge)
    for button in window.findChildren(widgets.PageButton):
        if button.alpha:
            found.setdefault(button.alpha, []).append(button)
    for library in (window.glow_style_choice, window.switch_style_choice):
        for item in library._items.values():
            surface = item.data(0, effect_library.ALPHA_ROLE)
            if surface:
                found.setdefault(surface, []).append(item)
    return found


class ExperimentalMarkTests(unittest.TestCase):
    """Audio keeps the mark in every build, release included, and it reads Experimental."""

    setUp = fixture.CrossingPageParityTests.setUp
    _open_window = fixture.CrossingPageParityTests._open_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    tearDown = fixture.CrossingPageParityTests.tearDown
    _close_window = fixture.CrossingPageParityTests._close_window

    def test_the_audio_heading_and_sidebar_row_carry_the_mark(self):
        marks = marks_in(self.window)
        self.assertIn("page-audio", marks)
        if not (alpha.ACTIVE or alpha.BETA_ACTIVE):
            # Beta surfaces keep their Beta mark in every build; nothing else is marked.
            # The Mobile page, and its mark with it, is there only while phone features are on.
            beta = alpha.BETA_SURFACES - (set() if feature_flags.PHONE_FEATURES else {"page-mobile"})
            self.assertEqual(set(marks), {"page-audio"} | beta)
            for surface in beta:
                badge = next(mark for mark in marks[surface] if isinstance(mark, widgets.AlphaBadge))
                self.assertEqual(badge.accessibleName(), "Beta")
                self.assertEqual(badge.toolTip(), alpha.BETA_TIP)
        kinds = {type(mark) for mark in marks["page-audio"]}
        self.assertEqual(kinds, {widgets.AlphaBadge, widgets.PageButton})
        badge = next(mark for mark in marks["page-audio"] if isinstance(mark, widgets.AlphaBadge))
        self.assertEqual(badge.accessibleName(), "Experimental")
        self.assertEqual(badge.toolTip(), alpha.EXPERIMENTAL_TIP)
        self.assertEqual(badge.size(), widgets.alpha_size("page-audio"))
        self.assertGreater(badge.width(), widgets.alpha_size().width())
        button = next(mark for mark in marks["page-audio"] if isinstance(mark, widgets.PageButton))
        self.assertEqual(button.accessibleDescription(), alpha.EXPERIMENTAL_TIP)


@unittest.skipUnless(alpha.ACTIVE, "the marks show only in an alpha build")
class AlphaMarksTests(unittest.TestCase):
    setUp = fixture.CrossingPageParityTests.setUp
    _open_window = fixture.CrossingPageParityTests._open_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    tearDown = fixture.CrossingPageParityTests.tearDown
    _close_window = fixture.CrossingPageParityTests._close_window

    def test_every_badged_surface_has_its_mark(self):
        missing = set(alpha.BADGED) - set(marks_in(self.window)) - NEEDS_OTHER_STATE - NOT_BUILT - CATALOGUE_COVERED
        self.assertEqual(missing, set())

    def test_a_1_6_setting_never_renders_without_its_badge(self):
        on_screen = marks_in(self.window)
        for key, surface in alpha.SETTINGS.items():
            if surface not in alpha.BADGED or surface in NEEDS_OTHER_STATE | NOT_BUILT | CATALOGUE_COVERED:
                continue
            with self.subTest(setting=key):
                self.assertIn(surface, on_screen, f"{key} renders under {surface}, which has no Alpha badge")

    def test_custom_colour_has_no_separate_chip(self):
        marks = marks_in(self.window)
        self.assertIn("design-effect-library", marks)
        self.assertIn("design-saved-designs", marks)
        self.assertNotIn("design-custom-colour", marks)

    def test_every_new_effect_row_is_marked_and_no_old_one_is(self):
        for library in (self.window.glow_style_choice, self.window.switch_style_choice):
            for key, item in library._items.items():
                with self.subTest(effect=key):
                    self.assertEqual(item.data(0, effect_library.ALPHA_ROLE), alpha.EFFECTS.get(key))

    def test_new_colour_packs_are_marked_on_the_swatches(self):
        swatches = self.window.glow_colour_choice._swatches
        marked = {key for key, swatch in swatches.items() if swatch.accessibleName().endswith("(Alpha)")}
        offered = set(self.window.glow_colour_choice.values)
        self.assertEqual(marked, alpha.PACKS & offered)
        self.assertTrue(marked)

    def test_badges_fit_at_the_narrowest_window(self):
        width, height = tokens.MIN_WINDOW["windows"]
        self.window.resize(width, height)
        settle(self.app)
        for key, _name, _purpose in pages_win.PAGES:
            self.window._select_page(key)
            settle(self.app)
            page = self.window.stack.currentWidget()
            for badge in page.findChildren(widgets.AlphaBadge):
                if not badge.isVisibleTo(page):
                    continue
                with self.subTest(page=key, surface=badge.surface):
                    left = badge.mapTo(self.window, QPoint()).x()
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(left + badge.width(), self.window.width())
                    self.assertEqual(badge.size(), widgets.alpha_size())
                    title = badge.parentWidget().title
                    beside = title.geometry().right() < badge.geometry().left()
                    below = title.geometry().bottom() < badge.geometry().top()
                    self.assertTrue(beside or below, "the mark overlaps its title")

    def test_phone_module_hides_groups_marks_with_their_controls(self):
        self.window._select_page("mobile")
        settle(self.app)
        module = self.window.phone_machines
        self.assertFalse(module.groups_button.isVisibleTo(module))
        badges = [badge for badge in module.findChildren(widgets.AlphaBadge)
                  if badge.surface == "overview-groups"]
        self.assertTrue(badges)
        for badge in badges:
            self.assertFalse(badge.isVisibleTo(module), "a hidden Groups control leaves an orphan mark")

    def test_sidebar_marks_clear_the_page_name_or_stand_down(self):
        for width in (tokens.MIN_WINDOW["windows"][0], 900):
            self.window.resize(width, 700)
            settle(self.app)
            for button in self.window.findChildren(widgets.PageButton):
                rect = button.alpha_rect()
                if rect is None:
                    continue
                with self.subTest(width=width, page=button.text()):
                    bold = button.font()
                    bold.setBold(True)
                    from PySide6.QtGui import QFontMetrics
                    self.assertLessEqual(38 + QFontMetrics(bold).horizontalAdvance(button.text()), rect.left())
                    self.assertLessEqual(rect.right(), button.width())
        self.window.resize(1100, 760)
        settle(self.app)
        self.assertTrue(any(b.alpha_rect() for b in self.window.findChildren(widgets.PageButton)),
                        "a wide window shows the sidebar marks")

    def test_no_mark_outside_an_alpha(self):
        label = QLabel("Title")
        with patch.object(alpha, "ACTIVE", False):
            self.assertIs(widgets.with_alpha(label, "page-files"), label)
        self.assertIs(widgets.with_alpha(label, None), label)
        with patch.object(alpha, "ACTIVE", False):
            button = widgets.PageButton("Files")
            button.set_alpha("page-files")
            self.assertIsNone(button.alpha)
            self.assertEqual(alpha.titled("Beamer"), "Beamer")
        self.assertEqual(alpha.titled("Beamer"), "Beamer (Alpha)")

    def test_the_mark_follows_the_palette(self):
        badge = widgets.AlphaBadge("page-files")
        badge.resize(widgets.alpha_size())
        for dark in (True, False):
            theme.set_dark(dark)
            image = badge.grab().toImage()
            amber = theme.colour("amber").lstrip("#").lower()
            colours = {image.pixelColor(x, y).name()[1:] for x in range(image.width()) for y in range(image.height())}
            self.assertIn(amber, colours, "the outline is drawn in the palette's amber")
        theme.set_dark(True)


@unittest.skipUnless(alpha.ACTIVE, "the marks show only in an alpha build")
class AlphaMarksUnpairedTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.patches = [patch.object(kvm.platform_parts, "WAYLAND", False)]
        for name, value in (("installed_exe", lambda: Path("Beamer.exe")),
                            ("is_enabled", lambda: False),
                            ("can_run_for_current_user", lambda: False)):
            self.patches.append(patch.object(kvm.autostart_win, name, value))
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        import tempfile
        root = Path(__file__).resolve().parents[1] / ".test-tmp"
        root.mkdir(parents=True, exist_ok=True)
        tempdir = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(tempdir.cleanup)
        path = Path(tempdir.name) / "settings.json"
        app_config.write_settings(path, app_config.migrate({"name": "Alpha PC", "peers": [], "check_updates": False}))
        self.window = kvm.WindowsApplication(path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.addCleanup(self.window.close)

    def test_the_single_machine_module_is_marked(self):
        self.assertIn("overview-use-on-this-pc", marks_in(self.window))


if __name__ == "__main__":
    unittest.main()
