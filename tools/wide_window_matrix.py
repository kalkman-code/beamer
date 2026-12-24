"""Offscreen full-width page measurements and renders (one renderer per process).

Run from an isolated source snapshot with a synthetic HOME. WIDEWIN_OUT selects
the render directory; WIDEWIN_CAPTURE_ONLY records an unfixed baseline.
"""
from __future__ import annotations
import keychain_guard  # noqa: F401

import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = os.environ.get("WIDEWIN_PLATFORM", "qt")
WIDTHS = tuple(map(int, os.environ.get("WIDEWIN_WIDTHS", "640,900,1100,1440,1920,2560").split(",")))
APPEARANCES = tuple(os.environ.get("WIDEWIN_APPEARANCES", "light,dark").split(","))
COMPUTERS = int(os.environ["WIDEWIN_COMPUTERS"]) if os.environ.get("WIDEWIN_COMPUTERS") else None
ONLY_PAGES = os.environ.get("WIDEWIN_PAGES", "").split(",")


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


def native_descendant(view, ancestor):
    while view is not None:
        if view is ancestor:
            return True
        view = view.superview()
    return False


def is_descendant(widget, ancestor):
    while widget is not None:
        if widget is ancestor:
            return True
        widget = widget.parentWidget()
    return False


def qt_button_measurement(button):
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    metrics = button.fontMetrics()
    text = metrics.boundingRect(button.text())
    text_width = max(metrics.horizontalAdvance(button.text()), text.width())
    option = QStyleOptionButton()
    button.initStyleOption(option)
    contents = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
    # Settings links fit the whole caption and native chrome (f3798c5b2).
    # Keep the generic cap for buttons without this intrinsic size contract.
    natural = (button.sizeHint().width() if button.property("settings_link")
               else min(240, max(64, text_width + 26)))
    return dict(text=button.text(), width=button.width(), minimum=button.minimumWidth(),
                maximum=button.maximumWidth(), height=button.height(),
                contents_width=contents.width(), contents_height=contents.height(),
                text_width=text_width, text_height=text.height(),
                natural=natural)


def button_geometry_failures(button):
    fixed = 'minimum' in button and button['minimum'] == button['maximum']
    limit = button['minimum'] if fixed else button['natural']
    failures = ['button exceeds declared width'] if button['width'] > limit + 2 else []
    if button.get('text_width', 0) > button.get('contents_width', math.inf) + 1:
        failures.append('button text is clipped horizontally')
    if button.get('text_height', 0) > button.get('contents_height', math.inf) + 1:
        failures.append('button text is clipped vertically')
    return failures


def qt_stage_measurement(stage, root, name):
    from PySide6.QtCore import QPoint
    parent = stage.parentWidget()
    contents = parent.contentsRect()
    local_left = stage.mapTo(parent, QPoint()).x()
    page_error = stage.mapTo(root, QPoint()).x() + stage.width()/2 - root.width()/2
    return dict(name=name, width=stage.width(), parent_type=type(parent).__name__,
                parent_name=parent.objectName(), parent_width=parent.width(),
                parent_contents_width=contents.width(), parent_left=parent.mapTo(root, QPoint()).x(),
                stage_left=stage.mapTo(root, QPoint()).x(),
                parent_centre_error=local_left + stage.width()/2 - contents.x() - contents.width()/2,
                left=local_left - contents.x(), right=local_left + stage.width() - contents.x(),
                page_centre_error=page_error,
                centre_error=local_left + stage.width()/2 - contents.x() - contents.width()/2)


class WideWindowMatrix(unittest.TestCase):
    platform = PLATFORM

    def test_every_page(self):
        sys.path[:0] = [str(ROOT), str(ROOT / ("mac_app" if self.platform == "mac" else "win_app")),
                        str(ROOT / "mac_app/tests"), str(ROOT / "win_app/tests")]
        # The page cap is the design token, never a copied number.
        import tokens
        cap = tokens.PAGE_CONTENT_MAX
        output = Path(os.environ.get("WIDEWIN_OUT") or self.enterContext(tempfile.TemporaryDirectory()))
        output.mkdir(parents=True, exist_ok=True)
        records = self.mac(output) if self.platform == "mac" else self.qt(output)
        (output / "measurements.json").write_text(json.dumps(records, indent=2) + "\n")
        if not os.environ.get("WIDEWIN_CAPTURE_ONLY"):
            failures = []
            if not records:
                failures.append("matrix produced no page measurements")
            for record in records:
                context = f"{record['page']} {record['width']} {record['state']}"
                crossing = self.platform == 'mac' and record["page"] == "crossing"
                page_cap = tokens.CROSSING_CONTENT_MAX if crossing else cap
                if record.get("content_max"):
                    # The Overview column fills the window by design and sets its own limit.
                    page_cap = max(page_cap, record["content_max"])
                if not record["rows"]:
                    failures.append(f"{context}: no mounted row measurements")
                if record["horizontal_scroll"] > 0:
                    failures.append(f"{context}: horizontal scroll range {record['horizontal_scroll']}")
                if record["column_width"] > page_cap + 1:
                    failures.append(f"{context}: column {record['column_width']} > {page_cap}")
                floor = cap if record.get("content_max") else page_cap
                if record["width"] >= (1920 if crossing else 1440) and record["column_width"] < floor - 1:
                    failures.append(f"{context}: column narrowed to {record['column_width']}")
                if abs(record["actual_width"] - record["width"]) > 1:
                    failures.append(f"{context}: window changed width to {record['actual_width']}")
                if abs(record.get("centre_error", 0)) > 1:
                    failures.append(f"{context}: column is off centre by {record['centre_error']}")
                for stage in record.get("stages", []):
                    if stage["width"] > page_cap + 1:
                        failures.append(f"{context}: pinned stage {stage}")
                    if abs(stage.get("centre_error", 0)) > 9:
                        failures.append(f"{context}: pinned stage off centre {stage}")
                    if 'left' in stage and (stage['left'] < -1 or stage['right'] > stage['parent_contents_width'] + 1):
                        failures.append(f"{context}: pinned stage exceeds native parent clearance {stage}")
                for button in record["buttons"]:
                    for issue in button_geometry_failures(button):
                        failures.append(f"{context}: {issue} {button}")
                for row in record["rows"]:
                    if row["control_left"] < -1 or row["control_right"] > record["column_width"] + 1:
                        failures.append(f"{context}: row control exceeds column clearance {row}")
                    for label in row.get("labels", ()):
                        if label["width"] <= 0 or label["height"] + 1 < label["needed_height"]:
                            failures.append(f"{context}: row label is clipped {label}")
                        if (label.get("needed_width", 0) > label["width"] + 1
                                and not label.get("elides") and not label.get("full_text")):
                            failures.append(f"{context}: row label is clipped horizontally {label}")
                        if "left" in label and (label["left"] < max(0, row["row_left"]) - 1
                                                or label["right"] > min(record["column_width"], row["row_right"]) + 1
                                                or label["top"] < -1 or label["bottom"] > label["row_height"] + 1):
                            failures.append(f"{context}: row label exceeds card/column clearance {label}")
            (output / "failures.json").write_text(json.dumps(failures, indent=2) + "\n")
            self.assertFalse(failures, f"{len(failures)} geometry failures; first 10: {failures[:10]}")
        print(f"{self.platform}: {len(records)} page/state/width measurements; {output}")

    def mac(self, output):
        from mac_app.tests.test_window_geometry import offscreen_control_window, kvm_bridge_app as kvm
        from mac_app.tests.design_offscreen import settle
        from mac_app.tests.render_gate5 import opaque_capture
        widgets = kvm.widgets
        AppKit = kvm.AppKit
        control = offscreen_control_window(paired=True, computers=COMPUTERS, cleanup=self.addCleanup)
        window = control.window
        self.addCleanup(window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        records = []
        for index, width in enumerate(WIDTHS * len(APPEARANCES)):
            appearance = APPEARANCES[index // len(WIDTHS)]
            control._apply_appearance(appearance)
            window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control.windowDidResize_(None)
            for page, scroll in control.pages.items():
                if ONLY_PAGES != [""] and page not in ONLY_PAGES:
                    continue
                control._select_page(page)
                if page == "crossing":
                    control.crossing_page.show_extras(False)
                settle(window)
                document, body = scroll.documentView(), control.page_bodies[page]
                states = [("top", None)]
                ledger = control.capability_ledgers.get(page)
                if ledger is not None:
                    states += [(key, lambda key=key: ledger.select(key)) for key, *_ in ledger.capabilities]
                for section in (*control.page_sections.get(page, ()),
                                *(control.design_sections if page == "design" else ())):
                    if not section.row.view.isHiddenOrHasHiddenAncestor():
                        states.append((section.key, lambda section=section: section.set_open(True)))
                if page == "crossing":
                    states += [("extras", lambda: control.crossing_page.show_extras(True))]
                for state, action in states:
                    if action:
                        action()
                        settle(window)
                    buttons, rows, excluded_rows = [], [], []
                    stages = [getattr(control, attr) for attr in
                              (("design_stage_host",) if page == "design" else
                               ("crossing_stage_host",) if page == "crossing" else ())]
                    stages = [stage for stage in stages if stage.window() is window
                              and not stage.isHiddenOrHasHiddenAncestor()]
                    roots = [document, *[s for s in stages if s.superview() is not None and s.superview() != body]]
                    for view in {item for root in roots for item in walk(root)}:
                        if view.isHiddenOrHasHiddenAncestor() or view.bounds().size.height <= 0:
                            continue
                        if isinstance(view, widgets._WrappingButton):
                            # Settings links keep their caption on one line up to their own cap (afb7bf868).
                            # Keep the generic cap for buttons without this intrinsic size contract.
                            cap = (view.button_cap
                                   if (getattr(view, "settings_destination", None)
                                       or getattr(view, "button_style", None) == "disclosure")
                                   else 240)
                            natural = max(64, min(cap, math.ceil(view.attributedTitle().size().width) + 24))
                            buttons.append(dict(text=str(view.title()), width=view.bounds().size.width, natural=natural))
                        metadata = vars(view) if type(view).__hasdict__ else {}
                        owner = getattr(view, "list_row_owner", None)
                        if owner is not None:
                            title = getattr(owner, "title", None)
                            label = str(title.text if title is not None else owner.view.accessibilityLabel() or "")
                            if not native_descendant(owner.view, body):
                                excluded_rows.append(dict(text=label, reason="outside-mounted-page-body"))
                            elif owner.view.isHiddenOrHasHiddenAncestor():
                                excluded_rows.append(dict(text=label, reason="hidden"))
                            else:
                                rect = owner.view.convertRect_toView_(owner.view.bounds(), body)
                                owned_control = getattr(owner, "control", None)
                                row_control = getattr(owned_control, "view", owned_control)
                                if row_control is not None and not native_descendant(row_control, owner.view):
                                    excluded_rows.append(dict(text=label, reason="control-not-mounted-in-row"))
                                elif row_control is not None and row_control.isHiddenOrHasHiddenAncestor():
                                    excluded_rows.append(dict(text=label, reason="hidden-control"))
                                else:
                                    control_rect = (row_control.convertRect_toView_(row_control.bounds(), body)
                                                    if row_control is not None else rect)
                                    labels = []
                                    for item in (getattr(owner, "title", None), getattr(owner, "description", None)):
                                        if item is None or not item.text or item.view.isHiddenOrHasHiddenAncestor():
                                            continue
                                        allocation = item.view.cell().drawingRectForBounds_(item.view.bounds())
                                        needed = item.view.attributedStringValue().boundingRectWithSize_options_(
                                            (max(1, allocation.size.width), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                        labels.append(dict(text=item.text, width=allocation.size.width,
                                                           height=allocation.size.height, needed_height=math.ceil(needed.size.height)))
                                    rows.append(dict(text=label, labels=labels, row_left=rect.origin.x,
                                                     row_right=rect.origin.x + rect.size.width,
                                                     control_left=control_rect.origin.x,
                                                     control_right=control_rect.origin.x + control_rect.size.width))
                        else:
                            legacy_owner = metadata.get("property_owner") or metadata.get("field_owner")
                            if legacy_owner and hasattr(legacy_owner, "words"):
                                excluded_rows.append(dict(text=str(legacy_owner.words.text),
                                    reason="legacy-row-excluded-from-mounted-card-inventory"))
                    if page == 'overview':
                        overview = control.overview_page
                        for key, view in overview.rows.items():
                            if view.isHiddenOrHasHiddenAncestor():
                                continue
                            rect = view.convertRect_toView_(view.bounds(), body)
                            editor = overview.controls.get(key)
                            native_control = editor.view if editor is not None else view
                            bounds = native_control.convertRect_toView_(native_control.bounds(), body)
                            labels = []
                            caption = overview.captions.get(key)
                            if caption is not None:
                                label = caption.view
                                allocation = label.cell().drawingRectForBounds_(label.bounds())
                                needed = label.attributedStringValue().boundingRectWithSize_options_(
                                    (max(1, allocation.size.width), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                labels.append(dict(text=caption.text, width=allocation.size.width,
                                                   height=allocation.size.height, needed_height=math.ceil(needed.size.height)))
                            rows.append(dict(text=key, labels=labels, row_left=rect.origin.x,
                                             row_right=AppKit.NSMaxX(rect), control_left=bounds.origin.x,
                                             control_right=AppKit.NSMaxX(bounds)))
                    records.append(dict(page=page, appearance=appearance, width=width, state=state,
                                        column_width=body.bounds().size.width, buttons=buttons, rows=rows,
                                        content_max=(scroll.contentView().bounds().size.width
                                                     if page == 'overview' else None),
                                        excluded_rows=excluded_rows,
                                        horizontal_scroll=max(0, document.bounds().size.width
                                                              - scroll.contentView().bounds().size.width),
                                        actual_width=window.frame().size.width,
                                        centre_error=(body.convertPoint_toView_((body.bounds().size.width / 2, 0),
                                                      scroll.contentView()).x
                                                      - scroll.contentView().bounds().size.width / 2),
                                        stages=[dict(width=s.bounds().size.width,
                                                     centre_error=(s.convertPoint_toView_((s.bounds().size.width / 2, 0),
                                                                    scroll.contentView()).x
                                                                   - scroll.contentView().bounds().size.width / 2))
                                                for s in stages]))
                    if state == "top":
                        scroll.contentView().scrollToPoint_((0, 0))
                        scroll.reflectScrolledClipView_(scroll.contentView())
                        settle(window)
                        self.assertFalse(window.isVisible())
                        (output / f"{page}-{width}.png").write_bytes(opaque_capture(window.contentView()))
        return records

    def qt(self, output):
        from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
        from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFrame, QLabel, QPushButton, QScrollArea, QWidget
        from PySide6.QtTest import QTest
        from win_app.tests.test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
        from grouped_settings import OptionRow
        import theme
        import tokens
        import widgets
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        app.setFont(theme.font(theme.TYPE["body"]))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = write_synthetic_settings(Path(folder))
        if COMPUTERS is not None:
            import app_config
            from core.tests import responder_harness
            settings = app_config.load_settings(path)
            settings["peers"] = [responder_harness.entry(bytes([40+i])*16, f"Synthetic computer {i+1}",
                                  side=("left", "right", "top", "bottom")[i % 4]) for i in range(COMPUTERS-1)]
            settings["zones"] = []
            app_config.write_settings(path, settings)
        window = SyntheticWindow(path)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.show()

        def settle():
            for _ in range(100):
                moving = [view for view in window.findChildren(QWidget) if getattr(view, "_motion_runs", {}).get("shown")]
                if not moving:
                    break
                QTest.qWait(10)
            self.assertFalse([view for view in window.findChildren(QWidget) if getattr(view, "_motion_runs", {}).get("shown")],
                             "disclosure animations did not finish before geometry collection")
            for _ in range(8):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                app.processEvents()

        records = []
        try:
            for index, width in enumerate(WIDTHS * len(APPEARANCES)):
                appearance = APPEARANCES[index // len(WIDTHS)]
                window._apply_appearance(appearance)
                window.resize(width, 900)
                settle()
                import pages_win
                for page in (*pages_win.KEYS, "parity"):
                    if ONLY_PAGES != [""] and page not in ONLY_PAGES:
                        continue
                    if page == "crossing":
                        window.crossing_page.show_extras(False)
                    if page in window.sidebar._buttons:
                        QTest.mouseClick(window.sidebar._buttons[page], Qt.MouseButton.LeftButton)
                    else:
                        window._select_page(page)
                    settle()
                    self.assertEqual(window._page, page)
                    root = window.stack.currentWidget()
                    scroll = root if isinstance(root, QScrollArea) else root.findChild(QScrollArea)
                    column = scroll.widget().findChild(QWidget, "page_column") or getattr(root, "column", root)
                    states = [("top", None)]
                    ledger = window._page_ledgers.get(page)
                    if ledger is not None:
                        states += [(cap.key, lambda key=cap.key: ledger.select(key)) for _, cap in ledger._records]
                    if page == "crossing":
                        states += [("arranging", lambda: QTest.mouseClick(window.crossing_page.arrange_button, Qt.MouseButton.LeftButton)),
                                   ("other-controls", lambda: QTest.mouseClick(window.crossing_page.other_ways_button, Qt.MouseButton.LeftButton)),
                                   ("ways-help", lambda: QTest.mouseClick(window.crossing_page.ways_help_button, Qt.MouseButton.LeftButton)),
                                   ("extras", lambda: QTest.mouseClick(window.crossing_extra_button, Qt.MouseButton.LeftButton))]
                    for state, action in states:
                        if action:
                            action()
                            settle()
                        buttons = [qt_button_measurement(b)
                                   for b in root.findChildren(QPushButton)
                                   if type(b) in (widgets.ActionButton, QPushButton) and b.text()
                                   and b.property("vernier") != "choice"
                                   and b.isVisibleTo(root)]
                        rows, excluded_rows = [], []
                        overview_cards = tuple(window.overview_page.rows.values())
                        candidates = (row for row in window.findChildren(QWidget)
                                      if isinstance(row, (widgets.FormRow, OptionRow)) or row in overview_cards)
                        for row in candidates:
                            overview_card = row in overview_cards
                            text = (row.heading.text() if isinstance(row, widgets.FormRow)
                                    else row.findChildren(QLabel)[0].text() if overview_card
                                    else row.title.text())
                            if isinstance(row, widgets.FormRow):
                                if is_descendant(row, column):
                                    excluded_rows.append(dict(text=text,
                                        reason="legacy-form-row-excluded-from-mounted-card-inventory"))
                                continue
                            if not is_descendant(row, column):
                                if row.isVisible():
                                    excluded_rows.append(dict(text=text, reason="visible-outside-page-column"))
                                continue
                            if not row.isVisibleTo(column):
                                excluded_rows.append(dict(text=text, reason="hidden"))
                                continue
                            overview_key = (next(key for key, view in window.overview_page.rows.items() if view is row)
                                            if overview_card else None)
                            control = (window.overview_page.controls.get(overview_key)
                                       or window.overview_page.links.get(overview_key) or row
                                       if overview_card else row.control)
                            if control is not None and not is_descendant(control, row):
                                excluded_rows.append(dict(text=text, reason="control-not-mounted-in-row"))
                                continue
                            if control is not None and not control.isVisibleTo(row):
                                excluded_rows.append(dict(text=text, reason="hidden-control"))
                                continue
                            row_point = row.mapTo(column, QPoint())
                            row_right = row_point.x() + row.width()
                            control_left = control.mapTo(column, QPoint()).x() if control is not None else row_point.x()
                            control_right = control_left + control.width() if control is not None else row_right
                            labels = []
                            if overview_card:
                                if overview_key in window.overview_page.controls:
                                    self.assertIsInstance(row, QWidget)
                                    self.assertIsInstance(control, QComboBox if overview_key in ('input', 'profile', 'output', 'appearance')
                                                          else QPushButton if overview_key == 'phones' else QCheckBox)
                                else:
                                    self.assertIsInstance(control, QPushButton)
                                    self.assertFalse(control.isCheckable())
                                visible_labels = [label for label in row.findChildren(QLabel) if label.isVisibleTo(row)]
                                self.assertTrue(visible_labels)
                                for label in visible_labels:
                                    self.assertTrue(is_descendant(label, row))
                                    self.assertTrue(label.isVisibleTo(row))
                                    allocation = label.contentsRect()
                                    point = label.mapTo(column, allocation.topLeft())
                                    local = label.mapTo(row, allocation.topLeft())
                                    metrics = label.fontMetrics()
                                    needed = (metrics.boundingRect(QRect(0, 0, allocation.width(), 16777215),
                                                                  int(Qt.TextFlag.TextWordWrap), label.text())
                                              if label.wordWrap() else metrics.boundingRect(label.text()))
                                    labels.append(dict(text=label.text(),
                                        full_text=label.property("overviewText"),
                                        # An eliding label counts as complete only when its tooltip holds the full text.
                                        elides=isinstance(label, widgets.ElidingLabel) and label.toolTip() == label.text(),
                                        width=allocation.width(), height=allocation.height(),
                                        needed_width=(needed.width() if label.wordWrap() else
                                                      max(metrics.horizontalAdvance(label.text()), needed.width())),
                                        needed_height=(label.heightForWidth(allocation.width())
                                                       if label.hasHeightForWidth() else needed.height()), left=point.x(),
                                        right=point.x() + allocation.width(), top=local.y(),
                                        bottom=local.y() + allocation.height(), row_height=row.height()))
                            rows.append(dict(text=text, distance=control_left - row_point.x(),
                                             row_height=row.height(),
                                             row_left=row_point.x(), row_right=row_right,
                                             control_left=control_left, control_right=control_right,
                                             **(dict(labels=labels) if overview_card else {})))
                        records.append(dict(page=page, appearance=appearance, width=width, state=state,
                                            column_width=column.width(), buttons=buttons, rows=rows,
                                            content_max=column.property('content_max'),
                                            column_available=scroll.viewport().width() - 2 * tokens.GROUPED['column_inset'],
                                            excluded_rows=excluded_rows,
                                            horizontal_scroll=scroll.horizontalScrollBar().maximum(),
                                            actual_width=window.width(),
                                            stages=[qt_stage_measurement(getattr(window, attr), root, attr) for attr in
                                                    (("design_preview_stage",) if page == "design" else
                                                     ("crossing_stage", "crossing_title_row") if page == "crossing" else ())
                                                    if getattr(window, attr).isVisibleTo(root)]))
                        if state == "top":
                            scroll.verticalScrollBar().setValue(0)
                            settle()
                            self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
                            self.assertTrue(window.grab().save(str(output / f"{page}-{width}.png")))
        finally:
            # _closing skips quit(), which is what closes the Beam runtime's execution journal;
            # left open, Windows refuses to delete beam-library.execution.sqlite with the folder.
            window._closing = True
            window.server.stop()
            if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
                window.beam_endpoint.runtime.close()
            window.close()
            window.deleteLater()
            settle()
        return records


if __name__ == "__main__":
    unittest.main()
