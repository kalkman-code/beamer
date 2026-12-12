"""The 1.6 alpha's marks in the Mac window: every surface core.alpha lists carries its badge, every
1.6 setting is under one, and each badge fits the narrowest window. Offscreen with a synthetic
store; one module per process."""

import unittest
from unittest import mock

from mac_app.tests.design_offscreen import offscreen_control_window, kvm_bridge_app, settle
from core import alpha, feature_flags
from core.tests.phone_features import phone_features
import effect_library
import pages
import theme

AppKit = kvm_bridge_app.AppKit
widgets = kvm_bridge_app.widgets

# Built only with a paired phone, so not in this fixture.
NEEDS_OTHER_STATE = {"overview-phone-context"}
# Qt-only surface: the Mac has no Fullscreen visits module.
NOT_ON_MAC = {"crossing-fullscreen-visits"}
NOT_BUILT = {"connection-audio-follow"} if not feature_flags.AUDIO_FOLLOW_ENABLED else set()


def badges(view):
    found = []
    identifier = view.accessibilityIdentifier() if view.respondsToSelector_("accessibilityIdentifier") else None
    if identifier and str(identifier).startswith("alpha:"):
        found.append(view)
    for child in view.subviews():
        found.extend(badges(child))
    return found


def surfaces(control):
    """Every surface marked anywhere in the window: only the open page is in the view tree, so each
    page is opened in turn."""
    found = set()
    for key, *_rest in pages.PAGES:
        control._select_page(key)
        found |= {str(view.accessibilityIdentifier())[len("alpha:"):] for view in badges(control.window.contentView())}
    found |= {str(view.accessibilityIdentifier())[len("alpha:"):] for view in
              badges(control.design_chooser.window.contentView())}
    for _value, surface in marked_rows(control):
        if surface:
            found.add(surface)
    return found


def marked_rows(control):
    """[(effect id, surface or None)] for every effect row in both libraries, from the table's mark."""
    rows = []
    for library in (control.glow_style_select, control.switch_style_select):
        table = library.table
        table.expandItem_expandChildren_(None, True)
        for row in range(table.numberOfRows()):
            item = table.itemAtRow_(row)
            if item.value is not None:
                rows.append((item.value, alpha.EFFECTS.get(item.value) if table.alpha_mark(row) else None))
    return rows


class ExperimentalMarkTests(unittest.TestCase):
    """Audio keeps the mark in every build, release included, and it reads Experimental."""

    @classmethod
    def setUpClass(cls):
        # Mobile carries one of the Beta marks, so this reads the window with its page present.
        cls.enterClassContext(phone_features())
        cls.control = offscreen_control_window(cleanup=cls.addClassCleanup)

    def test_the_audio_heading_carries_the_mark_and_no_other_release_page_does(self):
        marked = {}
        for key, *_rest in pages.PAGES:
            self.control._select_page(key)
            settle(self.control.window)
            for view in badges(self.control.window.contentView()):
                marked.setdefault(str(view.accessibilityIdentifier())[len("alpha:"):], []).append(view)
        self.assertIn("page-audio", marked)
        if not (alpha.ACTIVE or alpha.BETA_ACTIVE):
            # Beta surfaces keep their Beta mark in every build; nothing else is marked.
            self.assertEqual(set(marked), {"page-audio"} | alpha.BETA_SURFACES)
            for surface in alpha.BETA_SURFACES:
                for view in marked[surface]:
                    self.assertEqual(str(view.accessibilityLabel()), "Beta")
                    self.assertEqual(str(view.toolTip()), alpha.BETA_TIP)
        for view in marked["page-audio"]:
            self.assertEqual(str(view.accessibilityLabel()), "Experimental")
            self.assertEqual(str(view.toolTip()), alpha.EXPERIMENTAL_TIP)

    def test_the_mark_fits_the_narrowest_window_beside_the_title(self):
        self.control._select_page("audio")
        self.control.window.setContentSize_(self.control.window.contentMinSize())
        self.control.windowDidResize_(None)
        settle(self.control.window)
        heading = next(view for view in badges(self.control.window.contentView())
                       if not view.isHiddenOrHasHiddenAncestor() and view.window() is not None
                       and view.frame().size.height > 0)
        frame = heading.convertRect_toView_(heading.bounds(), None)
        self.assertGreaterEqual(frame.origin.x, 0)
        self.assertLessEqual(frame.origin.x + frame.size.width, self.control.window.contentView().bounds().size.width)


@unittest.skipUnless(alpha.BETA_ACTIVE and not alpha.ACTIVE, 'current beta contract')
class CurrentBetaMarksTests(unittest.TestCase):
    def test_current_beta_pages_and_gallery_have_no_alpha_badges(self):
        self.assertFalse(alpha.ACTIVE)
        self.assertTrue(alpha.BETA_ACTIVE)
        control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.window.close)
        self.addCleanup(control.settings_store._test_directory.cleanup)
        for key in control.pages:
            control._select_page(key)
            settle(control.window)
            with self.subTest(page=key):
                self.assertEqual(badges(control.window.contentView()), [])
                self.assertEqual(badges(control.pages[key]), [])
        control._select_page('design')
        settle(control.window)
        gallery = control.glow_style_select.view
        self.assertIsNotNone(gallery.superview())
        self.assertEqual(badges(gallery), [])
        self.assertFalse(control.window.isVisible())


@unittest.skipUnless(alpha.ACTIVE, "the marks show only in an alpha build")
class AlphaMarksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control = offscreen_control_window(cleanup=cls.addClassCleanup)
        for key, *_rest in pages.PAGES:
            cls.control._select_page(key)
        settle(cls.control.window)

    def test_filter_chips_match_the_approved_approach(self):
        self.assertEqual(pages.FAMILY_CATEGORIES,
                         ("All", "Favourites", "Light & Optics", "Portals & Energy",
                          "Physical & Craft", "Comic & Arcade"))

    def test_every_badged_surface_has_its_mark(self):
        missing = set(alpha.BADGED) - surfaces(self.control) - NEEDS_OTHER_STATE - NOT_ON_MAC - NOT_BUILT
        self.assertEqual(missing, set())

    def test_a_1_6_setting_never_renders_without_its_badge(self):
        on_screen = surfaces(self.control)
        for key, surface in alpha.SETTINGS.items():
            if surface not in alpha.BADGED or surface in NEEDS_OTHER_STATE | NOT_ON_MAC | NOT_BUILT:
                continue
            with self.subTest(setting=key):
                self.assertIn(surface, on_screen, f"{key} renders under {surface}, which has no Alpha badge")

    def test_moved_design_controls_keep_their_marks_in_the_chooser(self):
        marked = {str(view.accessibilityIdentifier())[len("alpha:"):] for view in
                  badges(self.control.design_chooser.window.contentView())}
        self.assertIn("design-effect-library", marked)
        self.assertIn("design-saved-designs", marked)

    def test_only_new_effect_rows_are_marked_and_names_keep_their_room(self):
        rows = marked_rows(self.control)
        self.assertTrue(rows)
        for value, surface in rows:
            with self.subTest(effect=value):
                self.assertEqual(surface, alpha.EFFECTS.get(value))
        table = self.control.glow_style_select.table
        for row in range(table.numberOfRows()):
            mark = table.alpha_mark(row)
            if mark is None:
                continue
            cell = table.frameOfCellAtColumn_row_(0, row)
            self.assertLessEqual(cell.origin.x + cell.size.width, mark[1][0][0])

    def test_new_colour_packs_are_marked_in_the_menu(self):
        choices = dict(self.control.glow_colour_select.choices)
        marked = {key for key, title in choices.items() if title.endswith("(Alpha)")}
        self.assertEqual(marked, alpha.PACKS & set(choices))
        self.assertTrue(marked)

    def test_the_vm_display_module_stays_hidden_while_headless_is_off(self):
        self.assertEqual(self.control.display_peer_editor.module.view.isHidden(), not feature_flags.VM_DISPLAY_ENABLED)

    def test_badges_fit_at_the_narrowest_window(self):
        width = theme.MIN_WINDOW[0]
        self.control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
        settle(self.control.window)
        content = self.control.window.contentView()
        for key, *_rest in pages.PAGES:
            self.control._select_page(key)
            settle(self.control.window)
            self.assert_badges_fit(content, key)
        chooser = self.control.design_chooser.window
        minimum = chooser.contentMinSize()
        chooser.setContentSize_(minimum)
        for mode in ("crossing", "switch"):
            self.control.style_for_select.value = mode
            self.control._reflect()
            settle(chooser)
            self.assert_badges_fit(chooser.contentView(), "chooser-" + mode)
        self.control.window.setFrame_display_(((100000, 100000), (1100, 760)), False)
        settle(self.control.window)
        shown = [mark for mark in self.control.sidebar.alpha_marks.values() if not mark.view.isHidden()]
        self.assertTrue(shown, "a wide window shows the sidebar marks")

    def assert_badges_fit(self, content, page):
        for badge in badges(content):
            if badge.isHiddenOrHasHiddenAncestor():
                continue
            identifier = str(badge.accessibilityIdentifier())
            with self.subTest(page=page, surface=identifier):
                frame = badge.convertRect_toView_(badge.bounds(), content)
                self.assertGreaterEqual(frame.origin.x, 0)
                self.assertLessEqual(frame.origin.x + frame.size.width, content.bounds().size.width + 0.5)
                self.assertGreater(frame.size.width, 20)
                line = badge.superview()
                if isinstance(line, AppKit.NSStackView) and line.arrangedSubviews()[0] is not badge:
                    title = line.arrangedSubviews()[line.arrangedSubviews().index(badge) - 1]
                    self.assertLessEqual(title.frame().origin.x + title.frame().size.width,
                                         badge.frame().origin.x + 0.5)

    def test_no_mark_outside_an_alpha(self):
        view = widgets.label("Title")
        with mock.patch.object(alpha, "ACTIVE", False):
            self.assertIs(widgets.with_alpha(view, "page-files"), view)
            self.assertEqual(alpha.titled("Zoom in"), "Zoom in")
        self.assertEqual(alpha.titled("Zoom in"), "Zoom in (Alpha)")


if __name__ == "__main__":
    unittest.main()
