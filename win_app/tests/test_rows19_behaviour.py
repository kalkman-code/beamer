"""ROWS19b: every Qt settings page's fold-outs, the Windows row acceptance on Windows and Linux.

Per page, by real clicks (QTest) on a paired synthetic fixture: the fold is attached under its
title inside its row and pushes what follows down, it slides over at most `motion.DURATION` with
a frame between start and end, it cannot stick under 200 rapid clicks, no fold opens empty, a
switch changes its setting without opening any fold, and idle page scroll bars paint nothing
but the ground except for the overflowing Computers page. Overview belongs to MAP161d and is left out.
One module per process.
"""
import json
import sys
import time
import unittest
from unittest import mock

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

import motion
import test_settings_ledger as fixtures
import theme
import widgets
from grouped_settings import DisclosureRow, SectionPanel

EXCLUDED_PAGES = {"overview"}
TABLE = {}


class Rows19Behaviour(unittest.TestCase):
    setUpClass = classmethod(fixtures.SettingsLedgerJourneys.setUpClass.__func__)
    setUp = fixtures.SettingsLedgerJourneys.setUp
    tearDown = fixtures.SettingsLedgerJourneys.tearDown
    settle = fixtures.SettingsLedgerJourneys.settle

    @classmethod
    def tearDownClass(cls):
        fixtures.SettingsLedgerJourneys.tearDownClass.__func__(cls)
        print("ROWS19B_TABLE " + json.dumps({"platform": sys.platform, "pages": TABLE}, sort_keys=True))

    def pages(self):
        return [page for page in self.window._page_indexes if page not in EXCLUDED_PAGES]

    def scroll(self, page):
        return self.window.stack.widget(self.window._page_indexes[page])

    def open_page(self, page, width=900):
        self.window.resize(width, 900)
        self.window._select_page(page)
        self.settle()
        return self.scroll(page)

    def folds(self, scroll):
        return [row for row in scroll.findChildren(DisclosureRow)
                if row.isVisibleTo(scroll) and row.button.isVisibleTo(scroll)]

    def record(self, page, behaviour, failures, **extra):
        entry = TABLE.setdefault(page, {}).setdefault(behaviour, {"checked": 0, "failures": []})
        entry["checked"] += 1
        entry["failures"].extend(failures)
        entry.update(extra)
        return entry

    def press(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)

    def wait(self, ms):
        QTest.qWait(ms)

    def run_animation_out(self, row):
        for _ in range(40):
            if getattr(row.well, "_motion_runs", {}).get("shown") is None:
                break
            self.wait(20)
        self.settle()

    def sample_slide(self, row):
        """The well's height caps seen every 8 ms until the slide lands, and how long that took."""
        started = time.perf_counter()
        caps = []
        for _ in range(100):
            caps.append(row.well.maximumHeight())
            if getattr(row.well, "_motion_runs", {}).get("shown") is None:
                break
            self.wait(8)
        return caps, (time.perf_counter() - started) * 1000

    def label(self, page, row):
        return f"{page}/{row.button.accessibleName()}"

    def test_every_page_folds_like_the_windows_rows(self):
        failures_by_page = {}
        with mock.patch.object(motion, "reduced", return_value=False):
            for page in self.pages():
                for width in (900, 640, 1400):
                    scroll = self.open_page(page, width)
                    folds = self.folds(scroll)
                    TABLE.setdefault(page, {})[f"folds@{width}"] = len(folds)
                    for row in folds:
                        self.exercise(page, scroll, row, width)
        for page, items in TABLE.items():
            problems = [problem for entry in items.values() if isinstance(entry, dict)
                        for problem in entry.get("failures", [])]
            if problems:
                failures_by_page[page] = problems
        self.assertEqual(failures_by_page, {}, json.dumps(failures_by_page, indent=1))

    def below(self, scroll, row):
        """The settings cards under this fold in its own column, by their top edge before it opens."""
        document = scroll.widget() if isinstance(scroll, QScrollArea) else scroll
        mine = row.mapTo(document, QPoint(0, 0))
        left, right, bottom = mine.x(), mine.x() + row.width(), mine.y() + row.height()
        found = {}
        for panel in document.findChildren(SectionPanel):
            if panel.isAncestorOf(row) or row.isAncestorOf(panel) or not panel.isVisibleTo(document):
                continue
            origin = panel.mapTo(document, QPoint(0, 0))
            if origin.y() >= bottom - 1 and origin.x() < right and origin.x() + panel.width() > left:
                found[panel] = origin.y()
        return document, found

    def exercise(self, page, scroll, row, width=900):
        label = f"{self.label(page, row)}@{width}"
        if row.is_open:
            self.press(row.button)
            self.run_animation_out(row)
        self.assertFalse(row.is_open, label)
        closed_height = row.height()
        document, under = self.below(scroll, row)

        # One real click opens it, with a slide whose length is short and whose middle is seen.
        self.press(row.button)
        run = getattr(row.well, "_motion_runs", {}).get("shown")
        slide = []
        if not row.is_open:
            slide.append(f"{label}: a click did not open the fold")
        if run is None:
            slide.append(f"{label}: opening did not animate")
        elif not 0 < run.duration() <= motion.DURATION:
            slide.append(f"{label}: slide lasts {run.duration()} ms, over {motion.DURATION}")
        # The middle frame is read by holding the slide a third of the way in, so a slow offscreen
        # event loop cannot skip it; the sampled caps below only record the frame rate.
        middle = None
        if run is not None:
            run.pause()
            run.setCurrentTime(run.duration() // 3)
            middle = row.well.maximumHeight()
            run.resume()
        caps, elapsed = self.sample_slide(row)
        self.settle()
        final = row.well.height()
        between = sorted({cap for cap in caps if 0 < cap < final})
        if run is not None and not 0 < middle < final:
            slide.append(f"{label}: no frame between shut and open (middle cap {middle}, final {final})")
        # The slide itself is capped at DURATION above; heavy folds land late on a CPU-bound
        # offscreen run, so the landing time is recorded and only a second or more fails.
        if elapsed > 1000:
            slide.append(f"{label}: the slide took {elapsed:.0f} ms to land")
        entry = self.record(page, "animation", slide)
        entry["landed_ms_max"] = max(entry.get("landed_ms_max", 0), round(elapsed))
        entry["frames_min"] = min(entry.get("frames_min", 10 ** 6), len(between))

        # Attached: inside the row, under the title, pushing the rest down by its own height.
        attached = []
        well = row.well.mapTo(row, QPoint(0, 0))
        if well.x() < 0 or well.x() + row.well.width() > row.width() + 1:
            attached.append(f"{label}: the fold sits outside its row (x {well.x()}, width {row.well.width()})")
        title_bottom = row.title.mapTo(row, QPoint(0, row.title.height())).y()
        if well.y() < title_bottom - 1:
            attached.append(f"{label}: the fold starts above its title's bottom ({well.y()} < {title_bottom})")
        if row.height() - closed_height < final - 1:
            attached.append(f"{label}: the row grew {row.height() - closed_height}, less than the fold's {final}")
        grew = row.height() - closed_height
        # A card under it in its own column moves down by what the fold grew. Where cards share a
        # grid row (Crossing at 1400: Map beside the edges card) the row only grows past the taller
        # one, so the rule there is that a card never moves up or by more than the fold, and the
        # fold's own card never overlaps the one under it.
        owner = next((p for p in document.findChildren(SectionPanel) if p.isAncestorOf(row)), None)
        for panel, top in under.items():
            after = panel.mapTo(document, QPoint(0, 0)).y()
            moved = after - top
            if moved < -1 or moved > grew + 1:
                attached.append(f"{label}: a card under it moved {moved}, the fold grew {grew}")
            if owner is not None:
                owner_bottom = owner.mapTo(document, QPoint(0, owner.height())).y()
                if owner_bottom > after + 1:
                    attached.append(f"{label}: its card ends at {owner_bottom}, over the card under it at {after}")
            if width <= 900 and abs(moved - grew) > 1:
                attached.append(f"{label}: a card under it moved {moved}, the fold grew {grew}")
        self.record(page, "attached", attached)

        # No empty fold: it has something visible, with height, and a row without content offers none.
        empty = []
        shown = [child for child in row.well.findChildren(QWidget)
                 if child.isVisibleTo(row.well) and child.height() > 0 and child.width() > 0]
        if not row.has_content or final < 20 or not shown:
            empty.append(f"{label}: opened empty (height {final}, {len(shown)} visible children)")
        self.record(page, "no_empty", empty)

        # Closes by a click, with a slide.
        self.press(row.button)
        close = []
        if row.is_open:
            close.append(f"{label}: a click on the open fold did not close it")
        if getattr(row.well, "_motion_runs", {}).get("shown") is None:
            close.append(f"{label}: closing did not animate")
        self.run_animation_out(row)
        if row.well.isVisibleTo(scroll):
            close.append(f"{label}: the closed fold is still on screen")
        self.record(page, "animation", close)

        # No sticking: 200 clicks with a variable gap, and the next click still works.
        stuck = []
        for index in range(200):
            self.press(row.button)
            if index % 4 == 3:
                self.wait(7)
            else:
                self.app.processEvents()
        self.run_animation_out(row)
        if row.is_open:
            stuck.append(f"{label}: 200 clicks left the fold open")
        if row.well.isVisibleTo(scroll) or row.well.maximumHeight() != 16777215:
            stuck.append(f"{label}: 200 clicks left the closed fold on screen or height-capped")
        self.press(row.button)
        self.run_animation_out(row)
        if not row.is_open or not row.well.isVisibleTo(scroll) or row.well.height() < 20:
            stuck.append(f"{label}: after 200 clicks the next click did not open a usable fold")
        self.record(page, "no_sticking", stuck)
        self.press(row.button)
        self.run_animation_out(row)

    @staticmethod
    def overlapping_sections(scroll):
        """Pairs of sections that share a column and draw over each other, as the page lays out now."""
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        columns = {}
        for panel in scroll.findChildren(SectionPanel):
            if panel.isVisibleTo(scroll):
                columns.setdefault(panel.parentWidget(), []).append(panel)
        found = []
        for panels in columns.values():
            panels.sort(key=lambda panel: panel.y())
            found += [(above.title.text(), below.title.text(), above.y() + above.height() - below.y())
                      for above, below in zip(panels, panels[1:])
                      if above.y() + above.height() > below.y() + 1]
        return found

    def test_an_opening_fold_never_draws_one_section_over_another(self):
        """The page's height waits for the slide to land; until then it must not squeeze its sections."""
        failures = []
        with mock.patch.object(motion, "reduced", return_value=False):
            for page in self.pages():
                scroll = self.open_page(page)
                for row in self.folds(scroll)[:2]:
                    if row.is_open:
                        self.press(row.button)
                        self.run_animation_out(row)
                    self.press(row.button)
                    for _ in range(100):
                        failures += [f"{self.label(page, row)}: {pair}" for pair in self.overlapping_sections(scroll)]
                        if getattr(row.well, "_motion_runs", {}).get("shown") is None:
                            break
                        self.wait(8)
                    self.run_animation_out(row)
                    self.press(row.button)
                    self.run_animation_out(row)
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_a_slide_the_page_first_sees_mid_way_still_moves_the_page(self):
        """On a busy machine the slide's first frame can run before the page fit first sees it.

        On Fedora 44 the Crossing VM screen fold drew Getting back
        78 px over Switch with a shortcut, because the fit took the height it first saw as the
        slide's start. Here the first third of the slide runs before any event is processed."""
        failures = []
        # Told of the slide as it starts, the fit follows before any event. Not told (a page
        # fitted at another size, or hidden, when the slide started), a ledger page's fit first
        # sees the slide from its layout request and from then on must take the slide's own start
        # as its base.
        for told in (True, False):
            with mock.patch.object(motion, "reduced", return_value=False), \
                    mock.patch.object(motion, "_tell_watchers", wraps=motion._tell_watchers) as tell:
                if not told:
                    tell.side_effect = lambda *_args: None
                for page in self.pages():
                    scroll = self.open_page(page)
                    for row in self.folds(scroll)[:2]:
                        if row.is_open:
                            self.press(row.button)
                            self.run_animation_out(row)
                        self.press(row.button)
                        animation = getattr(row.well, "_motion_runs", {}).get("shown")
                        label = f"{self.label(page, row)} ({'told' if told else 'not told'})"
                        if animation is None:
                            failures.append(f"{label}: opening did not animate")
                            continue
                        animation.setCurrentTime(motion.DURATION // 3)
                        if told:
                            # Before any event: the frame alone must have moved the page.
                            failures += [f"{label} before any event: {pair}"
                                         for pair in self.overlapping_sections(scroll)]
                        else:
                            # The recorded start only counts once the fit follows the slide: until
                            # its layout request reaches the column, an untold fit cannot see it.
                            fit = getattr(scroll, "column_fit", None)
                            if fit is None or fit._ledger() is None:
                                self.run_animation_out(row)
                                self.press(row.button)
                                self.run_animation_out(row)
                                continue
                            for _ in range(200):
                                if fit._slide_base is not None or not motion.slides_within(fit.column):
                                    break
                                self.wait(2)
                        for _ in range(100):
                            failures += [f"{label}: {pair}" for pair in self.overlapping_sections(scroll)]
                            if getattr(row.well, "_motion_runs", {}).get("shown") is None:
                                break
                            self.wait(8)
                        self.run_animation_out(row)
                        self.press(row.button)
                        self.run_animation_out(row)
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_each_slide_frame_lays_the_fold_out_in_one_pass(self):
        """After one layout pass a frame's fold is at its cap, nothing else took the change and no
        section draws over another.

        One posted layout request per level left the fold a frame behind the page. On Crossing,
        the spare height stretched the control below (the Shortcut key box
        drew 119 px tall instead of 67); on Features the page lagged its first section and Keyboard
        drew 22 px over Pointer. The slide is stepped by hand."""
        failures = []
        with mock.patch.object(motion, "reduced", return_value=False):
            for page in self.pages():
                scroll = self.open_page(page)
                for row in self.folds(scroll)[:2]:
                    if row.is_open:
                        self.press(row.button)
                        self.run_animation_out(row)
                    document = scroll.widget() if isinstance(scroll, QScrollArea) else scroll
                    others = [widget for widget in document.findChildren(widgets.InputRecorder)
                              if widget.isVisibleTo(scroll) and not row.well.isAncestorOf(widget)]
                    heights = [widget.height() for widget in others]
                    self.press(row.button)
                    animation = getattr(row.well, "_motion_runs", {}).get("shown")
                    if animation is None:
                        failures.append(f"{self.label(page, row)}: opening did not animate")
                        continue
                    animation.pause()
                    # The event pass the app has between the click and the first frame.
                    QApplication.processEvents()
                    for fraction in (0.1, 0.35, 0.65):
                        animation.setCurrentTime(int(motion.DURATION * fraction))
                        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        cap = row.well.maximumHeight()
                        if row.well.height() + 1 < min(cap, row.well.minimumSizeHint().height()):
                            failures.append(f"{self.label(page, row)} at {fraction}: fold {row.well.height()}, cap {cap}")
                        stretched = [(widget.accessibleName(), before, widget.height())
                                     for widget, before in zip(others, heights) if widget.height() > before + 1]
                        if stretched:
                            failures.append(f"{self.label(page, row)} at {fraction}: stretched {stretched}")
                        failures += [f"{self.label(page, row)} at {fraction}: {pair}"
                                     for pair in self.overlapping_sections(scroll)]
                    animation.resume()
                    self.run_animation_out(row)
                    self.press(row.button)
                    self.run_animation_out(row)
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_a_closing_fold_takes_its_row_up_with_it(self):
        """The row is its title plus what is left of the fold at every step of the slide, never the full open height."""
        failures = []
        with mock.patch.object(motion, "reduced", return_value=False):
            for page in self.pages():
                scroll = self.open_page(page)
                for row in self.folds(scroll)[:2]:
                    if row.is_open:
                        self.press(row.button)
                        self.run_animation_out(row)
                    closed = row.height()
                    self.press(row.button)
                    self.run_animation_out(row)
                    self.press(row.button)
                    for _ in range(100):
                        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        left = row.well.height()
                        if row.height() - closed > left + 2 or row.well.height() > row.well.maximumHeight():
                            failures.append(f"{self.label(page, row)}: row {row.height()}, closed {closed}, "
                                            f"fold {left}, cap {row.well.maximumHeight()}")
                        if getattr(row.well, "_motion_runs", {}).get("shown") is None:
                            break
                        self.wait(8)
                    self.settle()
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_a_row_without_content_offers_no_fold(self):
        for page in self.pages():
            scroll = self.open_page(page)
            problems = []
            for row in scroll.findChildren(DisclosureRow):
                if not row.has_content and row.isVisibleTo(scroll) and row.button.isEnabled():
                    problems.append(f"{page}/{row.button.accessibleName()}: an empty row offers a fold")
            self.record(page, "no_empty", problems)
        failed = {page: v["no_empty"]["failures"] for page, v in TABLE.items()
                  if "no_empty" in v and v["no_empty"]["failures"]}
        self.assertEqual(failed, {}, json.dumps(failed, indent=1))

    def test_switches_change_their_setting_without_opening_any_fold(self):
        with mock.patch.object(motion, "reduced", return_value=True):
            for page in self.pages():
                scroll = self.open_page(page)
                failures, skipped, checked = [], [], 0
                switches = [view for view in scroll.findChildren(widgets.Switch)
                            if view.isVisibleTo(scroll) and view.isEnabled()]
                for index, switch in enumerate(switches):
                    label = f"{page}/{switch.accessibleName() or switch.text() or index}"
                    states = [(row, row.is_open) for row in scroll.findChildren(DisclosureRow)]
                    before = switch.isChecked()
                    self.press(switch)
                    self.settle()
                    if switch.isChecked() == before:
                        skipped.append(label)
                        continue
                    checked += 1
                    for row, was in states:
                        if row.is_open != was:
                            failures.append(f"{label}: pressing it opened or closed {row.button.accessibleName()}")
                    self.press(switch)
                    self.settle()
                    if switch.isChecked() != before:
                        failures.append(f"{label}: a second press did not restore it")
                entry = TABLE.setdefault(page, {}).setdefault("toggle_without_opening", {"checked": 0, "failures": []})
                entry["checked"] += checked
                entry["skipped"] = skipped
                entry["failures"].extend(failures)
        failed = {page: v["toggle_without_opening"]["failures"] for page, v in TABLE.items()
                  if "toggle_without_opening" in v and v["toggle_without_opening"]["failures"]}
        self.assertEqual(failed, {}, json.dumps(failed, indent=1))

    def test_only_pages_with_a_scroll_cue_paint_it_at_rest(self):
        failures = {}
        for width in (900, 640):
            for page in self.pages():
                page_widget = self.open_page(page, width)
                area = page_widget if isinstance(page_widget, QScrollArea) else next(
                    (child for child in page_widget.findChildren(QScrollArea) if child.isVisibleTo(page_widget)), None)
                if area is None:
                    continue
                bar = area.verticalScrollBar()
                problems = []
                if bar.maximum() > 0 and bar.isVisible():
                    image = bar.grab().toImage()
                    colours = {image.pixelColor(x, y).rgb() for x in range(0, image.width(), 2)
                               for y in range(0, image.height(), 6)}
                    ground = QColor(theme.colour("ground")).rgb()
                    if page in ("audio", "computers", "overview"):
                        if not colours - {ground}:
                            problems.append(f"{page}@{width}: overflowing page has no visible scroll thumb")
                    elif colours - {ground}:
                        problems.append(f"{page}@{width}: {len(colours)} colours in the idle scroll bar")
                self.record(page, "scrollbar", problems)
                if problems:
                    failures[f"{page}@{width}"] = problems
        self.assertEqual(failures, {}, json.dumps(failures, indent=1))


if __name__ == "__main__":
    unittest.main()
