"""GATE5 synthetic Qt evidence; never loads installed settings or sends input/files."""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
from pathlib import Path
import re
import sys
import threading
import uuid
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("pages", "menus"))
parser.add_argument("palette", choices=("light", "dark"))
parser.add_argument("destination", type=Path)
parser.add_argument("working", type=Path)
args = parser.parse_args()
args.destination.mkdir(parents=True, exist_ok=True)
args.working.mkdir(parents=True, exist_ok=True)
for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP"):
    if not os.environ.get(name) or not Path(os.environ[name]).resolve().is_relative_to(args.working.resolve()):
        raise RuntimeError(f"{name} must be inside the synthetic working directory")
if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
    raise RuntimeError("QT_QPA_PLATFORM=offscreen is required")

config = args.working / "screens.json"
config.write_text(json.dumps({"windowFrameMargins": False, "screens": [
    {"name": "GATE5-primary-synthetic", "width": 1920, "height": 1080, "logicalDpi": 96},
    {"name": "GATE5-secondary-synthetic", "x": 1920, "width": 1024, "height": 768, "logicalDpi": 96},
]}), encoding="utf-8")

from PySide6.QtCore import QObject, QPoint, Qt, qVersion
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMenu, QScrollArea, QStyle, QStyleFactory, QWidget

from core import feature_flags, profiles
import app_config
import beam_page
import kvm_bridge_win as kvm
import pages_win
import theme
from phone_zone_qt import RecipientChooser
from render_settings_layout import capture_document, settle
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

previous_directory = Path.cwd()
try:
    # Qt splits platform options at colons, including a Windows drive prefix.
    os.chdir(config.parent)
    app = QApplication(["gate5", "-platform", "offscreen:configfile=" + config.name])
finally:
    os.chdir(previous_directory)
faulthandler.dump_traceback_later(90)
base_style_name = app.style().objectName()
theme.init_fonts()
app.setFont(theme.font(theme.TYPE["body"]))
if not app.font().family().lower().startswith("hanken"):
    raise AssertionError("Bundled Hanken Grotesk must be active")
theme.set_dark(args.palette == "dark")
theme.apply_stylesheet(app)
records, faults = [], []


def rect(value):
    return [value.x(), value.y(), value.width(), value.height()]


def safe(value):
    return re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")


def offscreen(widget):
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)


def save(widget, name, outlined=False):
    raster = capture_document(widget)
    if outlined:
        painter = QPainter(raster)
        painter.setPen(QPen(QColor(theme.colour("signal")), 1))
        painter.drawRect(0, 0, raster.width() / raster.devicePixelRatio() - 1,
                         raster.height() / raster.devicePixelRatio() - 1)
        painter.end()
    path = args.destination / f"{name}.png"
    if raster.isNull() or not raster.save(str(path)):
        raise AssertionError(f"Capture failed: {path}")
    return {"file": path.name, "logical_size": [widget.width(), widget.height()],
            "raster_size": [raster.width(), raster.height()], "dpr": raster.devicePixelRatio()}


def window(enabled):
    folder = args.working / ("enabled" if enabled else "production")
    folder.mkdir(exist_ok=True)
    path = write_synthetic_settings(folder)
    settings = app_config.load_settings(path)
    settings["appearance"] = args.palette
    app_config.write_settings(path, settings)
    with mock.patch.object(feature_flags, "BEAM_ENABLED", enabled), \
            mock.patch.object(feature_flags, "HEADLESS_ENABLED", enabled), \
            mock.patch.object(feature_flags, "AUDIO_FOLLOW_ENABLED", enabled), \
            mock.patch.object(threading.Thread, "start", side_effect=AssertionError("capture started a service")), \
            mock.patch.object(kvm.DesktopContextFeed, "start"), \
            mock.patch.object(kvm.WindowsApplication, "_make_pairing", return_value=None), \
            mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())):
        result = SyntheticWindow(path)
        result.full_screen_timer.stop()
        result.refresh_timer.stop()
        offscreen(result)
        result.resize(1300, 800)
        result.show()
        settle(app)
    return result


def close_window(value):
    value.server.stop()
    value.close()
    value.deleteLater()
    settle(app)


def page_document(page):
    scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
    return (scroll, scroll.widget()) if scroll is not None else (None, page)


def register_document(ledger, name):
    register = ledger.register
    previous = (register.minimumHeight(), register.maximumHeight(), register.height())
    register.setFixedHeight(ledger._register_height)
    register.verticalScrollBar().setValue(0)
    register.doItemsLayout()
    result = save(register, name)
    register.setMinimumHeight(previous[0])
    register.setMaximumHeight(previous[1])
    register.resize(register.width(), previous[2])
    return result


def design_states(owner):
    owner.resize(1300, 800)
    owner._select_page("design")
    settle(app)
    choice = owner.glow_style_choice
    records.append({"kind": "beta5-collapsed", "expanded": choice.expanded,
                    "shuffle_visible": choice.shuffle_button.isVisible(),
                    **save(owner, f"03-effects-hidden-{args.palette}")})
    choice.disclosure.click()
    settle(app)
    scroll, document = page_document(owner.stack.currentWidget())
    scroll.verticalScrollBar().setValue(max(0, choice.shuffle_button.mapTo(document, QPoint()).y() - 12))
    settle(app)
    records.append({"kind": "beta5-favourites", "category": choice._category,
                    "favourites": sorted(choice._favourites),
                    **save(owner, f"04-seeded-favourites-{args.palette}"),
                    "tiles": save(choice.view, f"win-design-tiles-after-{args.palette}")})
    ledger = owner._page_ledgers["design"]
    ledger.select("colour-palette")
    settle(app)
    assert ledger._active_capability.key == "colour-palette"
    assert ledger._sheet_open and ledger.detail.isVisible()
    scroll.ensureWidgetVisible(ledger.detail)
    settle(app)
    records.append({"kind": "design-settings", **save(owner, f"win-design-settings-after-{args.palette}"),
                    "settings": save(owner._page_ledgers["design"].detail,
                                     f"win-design-settings-after-{args.palette}-panel", True),
                    "stage": save(owner.design_preview_stage, f"design-stage-{args.palette}"),
                    "labels": [{"text": label.text(), "geometry": rect(label.geometry()),
                                "height_for_width": label.heightForWidth(label.width()),
                                "visible": label.isVisible()}
                               for label in owner._page_ledgers["design"].detail.findChildren(QLabel)]})
    for size, width, height in (("default", 1300, 800), ("narrow", 900, 640)):
        owner.resize(width, height)
        owner._select_feature_capability("drag-protection")
        settle(app)
        records.append({"kind": "beta5-drawer", "size": size,
                        **save(owner.features_page.detail, f"01-light-submenu-{args.palette}-{size}", True),
                        "header": save(owner.features_page.detail_header,
                                       f"02-narrow-header-{args.palette}-{size}", True)})
    import effect_previews
    from core import effects
    for style in ("two_portals", "thread", "weave", "jacquard", "rocket_spark", "rupture"):
        for reduced in (False, True):
            preview = effect_previews.EffectStill(style, ("#ff7300", "#20bdeb", "#9d64d9"))
            offscreen(preview)
            preview.resize(380, 180)
            preview.show()
            with mock.patch.object(effect_previews, "system_reduced_motion", return_value=reduced):
                settle(app)
                record = {"kind": "design-prominent-halves", "effect": style, "reduced_motion": reduced,
                          "half_times": list(effects.still_halves(effects.preview_effect(style), "edge")),
                          **save(preview, f"design-halves-{safe(style)}-{args.palette}-{'reduced' if reduced else 'still'}")}
                records.append(record)
            preview.close()
            preview.deleteLater()
    settle(app)


def pages():
    production = window(False)
    try:
        production._select_page("features")
        settle(app)
        visibility = {cap.key: not item.isHidden() for item, cap in production.features_page._records}
        records.append({"kind": "production-visibility", "rows": visibility,
                        "beam_constructed": hasattr(production, "beam_settings_page"),
                        "audio_constructed": hasattr(production, "audio_page")})
        for key in ("vm-display", "headless-screen", "beam", "beam-library", "beam-draft"):
            if visibility.get(key, False):
                faults.append({"kind": "production-visibility", "key": key})
        for size, width, height in (("default", 1300, 800), ("narrow", 900, 640)):
            production.resize(width, height)
            for key, _, _ in pages_win.PAGES:
                production._select_page(key)
                settle(app)
                scroll, document = page_document(production.stack.currentWidget())
                record = {"kind": "page", "page": key, "requested_size": [width, height],
                          **save(production, f"{key}-{args.palette}-{size}"),
                          "document": save(document, f"{key}-{args.palette}-{size}-full-page")}
                if scroll is not None:
                    record.update(vertical_scroll=scroll.verticalScrollBar().maximum(),
                                  horizontal_scroll=scroll.horizontalScrollBar().maximum())
                ledger = production.features_page if key == "features" else production._page_ledgers.get(key)
                if ledger is not None:
                    record["full_register"] = register_document(ledger, f"{key}-{args.palette}-{size}-full-register")
                records.append(record)
        production._select_page("design")
        production.resize(480, 300)
        settle(app)
        records.append({"kind": "design-minimum", "requested_size": [480, 300],
                        **save(production, f"design-{args.palette}-minimum"),
                        "document": save(page_document(production.stack.currentWidget())[1],
                                         f"design-{args.palette}-minimum-full-page")})
        design_states(production)
    finally:
        close_window(production)
    enabled = window(True)
    try:
        from core.beam_store import BeamStore
        store = BeamStore(args.working / "synthetic-beam.json", "AQEBAQEBAQEBAQEBAQEBAQ")
        store.create_set(str(uuid.uuid4()), "Synthetic published set")
        store.create_set(str(uuid.uuid4()), "Synthetic personal set", private=True)
        enabled.beam_settings_page.store = store
        enabled.beam_settings_page.refresh()
        enabled.beam_settings_page._new_action()
        for size, width, height in (("default", 1300, 800), ("narrow", 900, 640)):
            enabled.resize(width, height)
            for _, capability in enabled.features_page._records:
                enabled._select_feature_capability(capability.key)
                settle(app)
                ledger = enabled.features_page
                records.append({"kind": "feature", "key": capability.key,
                                "available": capability.controls.property("ledger_available") is not False,
                                "requested_size": [width, height],
                                **save(enabled, f"feature-{capability.key}-{args.palette}-{size}"),
                                "detail": save(ledger.detail,
                                               f"feature-{capability.key}-{args.palette}-{size}-panel", True),
                                "detail_viewport": rect(ledger.detail_column.viewport().rect()),
                                "detail_scroll": ledger.detail_column.verticalScrollBar().maximum()})
    finally:
        close_window(enabled)


def list_record(view):
    model = view.model()
    rows = [view.visualRect(model.index(row, 0)) for row in range(model.rowCount())]
    return {"item_count": len(rows), "row_heights": [row.height() for row in rows],
            "viewport_height": view.viewport().height(),
            "scrollbar_maximum": view.verticalScrollBar().maximum(),
            "visible_rows": [index for index, row in enumerate(rows)
                             if row.top() >= 0 and row.bottom() < view.viewport().height()]}


def popup_record(widget, screen_name):
    screen = next(screen for screen in app.screens() if screen.name() == screen_name)
    area = screen.availableGeometry()
    geometry = widget.geometry()
    return {"screen_name": screen.name(), "available_geometry": rect(area),
            "screen_geometry": rect(screen.geometry()), "logical_dpi": screen.logicalDotsPerInch(),
            "screen_dpr": screen.devicePixelRatio(), "popup_geometry": rect(geometry),
            "within_work_area": area.contains(geometry),
            "popup_screen": widget.screen().name()}


def menu_cases(name, menu):
    print(f"Capturing QMenu {name}", flush=True)
    for screen_name in [screen.name() for screen in app.screens()]:
        screen = next(screen for screen in app.screens() if screen.name() == screen_name)
        area = screen.availableGeometry()
        for location, y in (("top", area.top() + 8), ("centre", area.center().y()),
                            ("taskbar", area.bottom() - 32)):
            point = QPoint(area.left() + 60, y)
            menu.popup(point)
            settle(app)
            record = {"kind": "qmenu", "name": name, "location": location,
                      "actions": [{"text": action.text(), "separator": action.isSeparator(),
                                   "enabled": action.isEnabled(), "visible": action.isVisible(),
                                   "row": rect(menu.actionGeometry(action))} for action in menu.actions()],
                      **popup_record(menu, screen_name),
                      **save(menu, f"menu-{safe(name)}-{args.palette}-{os.environ.get('QT_SCALE_FACTOR', '1')}-{safe(screen_name)}-{location}")}
            records.append(record)
            if not record["within_work_area"]:
                faults.append({"kind": "qmenu-work-area", "file": record["file"]})
            actions = [action for action in menu.actions() if action.isVisible() and not action.isSeparator()]
            if actions:
                QTest.keyClick(menu, Qt.Key.Key_End)
                settle(app)
                last_rect = menu.actionGeometry(actions[-1])
                record["last_action_geometry"] = rect(last_rect)
                record["last_action_reachable"] = menu.rect().contains(last_rect)
                record["last_action_is_active"] = menu.activeAction() is actions[-1]
                record["end_capture"] = save(menu, Path(record["file"]).stem + "-end")
                if not record["last_action_reachable"]:
                    faults.append({"kind": "qmenu-last-action", "file": record["file"]})
            record["viewport_height"] = menu.height()
            record["scrollbar_maximum"] = None
            record["scrolling_mechanism"] = "Qt QMenu arrows or columns; no QAbstractScrollBar"
            menu.hide()
            settle(app)


def menus():
    owner = window(True)
    retained = []
    try:
        # The production profile limit is eight. Fourteen synthetic labels stress the popup only.
        owner.profile_choice.blockSignals(True)
        owner.profile_choice.clear()
        owner.profile_choice.addItems([f"Synthetic profile {number + 1}" for number in range(14)])
        aliases = {id(value): name for name, value in vars(owner).items() if isinstance(value, QComboBox)}
        for name, component in vars(owner).items():
            if isinstance(component, dict):
                aliases.update((id(value), f"{name}.{key}") for key, value in component.items()
                               if isinstance(value, QComboBox))
            elif isinstance(component, QObject):
                for child_name, value in vars(component).items():
                    if isinstance(value, QComboBox):
                        aliases.setdefault(id(value), f"{name}.{child_name}")
        extras = [beam_page._ConditionFields({"kind": "last_result", "is": "success"}),
                  beam_page._StepDialog({"kind": "wait", "milliseconds": 250}),
                  beam_page._StepDialog({"kind": "click", "button": "left"}),
                  beam_page._StepDialog({"kind": "beamer", "action": "show_action_list"})]
        retained.extend(extras)
        all_combos = [(aliases.get(id(combo), f"{type(combo.parentWidget()).__name__}-{index}"), combo)
                      for index, combo in enumerate(owner.findChildren(QComboBox))]
        for index, extra in enumerate(extras):
            all_combos.extend((f"beam-dialog-{index}-{child}", combo)
                              for child, combo in enumerate(extra.findChildren(QComboBox)))
        host = QWidget()
        retained.append(host)
        host.resize(420, 60)
        host.show()
        for name, combo in all_combos:
            combo.blockSignals(True)
            original_count = combo.count()
            if not original_count:
                combo.addItems([f"Synthetic recipient {number + 1}" for number in range(12)])
            old_parent, old_geometry, old_hidden = combo.parentWidget(), combo.geometry(), combo.isHidden()
            combo.setParent(host)
            combo.resize(340, 32)
            combo.move(4, 4)
            combo.show()
            for screen_name in [screen.name() for screen in app.screens()]:
                screen = next(screen for screen in app.screens() if screen.name() == screen_name)
                area = screen.availableGeometry()
                for location, y in (("top", area.top() + 8), ("centre", area.center().y()),
                                    ("taskbar", area.bottom() - 58)):
                    host.move(area.left() + 40, y)
                    settle(app)
                    combo.showPopup()
                    settle(app)
                    popup = combo.view().window()
                    record = {"kind": "combo", "name": name, "location": location,
                              "accessible_name": combo.accessibleName(), "object_name": combo.objectName(),
                              "original_enabled": combo.isEnabled(),
                              "menu_style_hint": combo.style().styleHint(QStyle.StyleHint.SH_ComboBox_Popup, None, combo),
                              "original_item_count": original_count,
                              "synthetic_population": not original_count or combo is owner.profile_choice,
                              "owner_geometry": rect(host.geometry()),
                              **list_record(combo.view()), **popup_record(popup, screen_name),
                              **save(popup, f"combo-{safe(name)}-{args.palette}-{os.environ.get('QT_SCALE_FACTOR', '1')}-{safe(screen_name)}-{location}")}
                    combo.view().scrollToBottom()
                    settle(app)
                    last = combo.model().index(combo.count() - 1, 0)
                    record["last_item_reachable"] = combo.view().viewport().rect().intersects(combo.view().visualRect(last))
                    records.append(record)
                    if not record["within_work_area"] or not record["last_item_reachable"]:
                        faults.append({"kind": "combo-geometry", "file": record["file"]})
                    combo.hidePopup()
                    settle(app)
            combo.setParent(old_parent)
            combo.setGeometry(old_geometry)
            combo.setHidden(old_hidden)
        profiles_menu = QMenu(owner)
        for number in range(14):
            profiles_menu.addAction(f"Synthetic profile {number + 1}")
        menu_cases("profile-submenu-fourteen-synthetic", profiles_menu)
        synthetic_profiles = [{"id": profiles.DESK_ID if number == 0 else f"synthetic-{number}",
                               "name": f"Synthetic profile {number + 1}",
                               "label": f"Synthetic profile {number + 1}"} for number in range(14)]
        with mock.patch.object(profiles, "profile_list", return_value=synthetic_profiles), \
                mock.patch.object(profiles, "same_ways_on", return_value=True):
            with mock.patch.object(kvm, "QSystemTrayIcon", mock.MagicMock()):
                kvm.WindowsApplication._build_tray(owner)
            menu_cases("tray-synthetic-peers", owner.tray_menu)
            menu_cases("tray-profile-submenu-fourteen-synthetic", owner.profile_menu)
            menu_cases("profile-delete", owner._profile_delete_menu())
        class CapturedMenu(QMenu):
            def exec(self, *_):
                menu_cases(self.capture_name, self)
        CapturedMenu.capture_name = "profile-rename-delete-active"
        with mock.patch.object(kvm, "QMenu", CapturedMenu):
            owner._profile_tab_menu(profiles.DESK_ID, owner.profile_choice, QPoint())
        owner.beam_settings_page._new_action()
        CapturedMenu.capture_name = "beam-add-step"
        with mock.patch.object(beam_page, "QMenu", CapturedMenu):
            owner.beam_settings_page._add_step_menu()
        overflow = QMenu(owner)
        for number in range(200):
            overflow.addAction(f"Synthetic overflow row {number + 1}")
            if number and number % 10 == 0:
                overflow.addSeparator()
        menu_cases("synthetic-overflow", overflow)
        recipients()
    finally:
        for item in retained:
            item.close()
        close_window(owner)


def recipients():
    for count in (1, 6, 12, 100):
        peers = [{"id": number.to_bytes(16, "big"),
                  "name": "Duplicate phone" if number < 2 else
                          f"Synthetic phone with a deliberately long wrapped display name {number + 1}",
                  "platform": "android", "connected": number != 2, "eligible": number != 2}
                 for number in range(count)]
        for screen_name in [screen.name() for screen in app.screens()]:
            screen = next(screen for screen in app.screens() if screen.name() == screen_name)
            for location in ("top", "centre", "taskbar"):
                controller = SimpleNamespace(choose=lambda peer: {"state": "synthetic-choice", "peer": peer})
                handled = []
                chooser = RecipientChooser(SimpleNamespace(controller=controller, handle=handled.append), {"peers": peers})
                offscreen(chooser)
                screen = next(screen for screen in app.screens() if screen.name() == screen_name)
                chooser.setScreen(screen)
                area = screen.availableGeometry()
                chooser.adjustSize()
                y = area.top() + 8 if location == "top" else area.center().y() if location == "centre" else area.bottom() - 32
                chooser.move(area.left() + 20, y)
                chooser.show()
                settle(app)
                record = {"kind": "recipient-chooser", "count": count, "location": location,
                          **list_record(chooser.rows), **popup_record(chooser, screen_name),
                          **save(chooser, f"recipients-{count}-{args.palette}-{os.environ.get('QT_SCALE_FACTOR', '1')}-{safe(screen_name)}-{location}")}
                chooser.rows.scrollToBottom()
                settle(app)
                record["last_item_reachable"] = chooser.rows.viewport().rect().intersects(
                    chooser.rows.visualItemRect(chooser.rows.item(count - 1)))
                chooser.rows.setCurrentRow(0)
                QTest.keyClick(chooser.rows, Qt.Key.Key_Home)
                record["keyboard_first_row"] = chooser.rows.currentRow()
                record["send_enabled_for_online"] = chooser.send.isEnabled()
                if count > 2:
                    chooser.rows.setCurrentRow(2)
                    record["send_disabled_for_offline"] = not chooser.send.isEnabled()
                chooser.reject()
                record["cancel_did_not_handle"] = not handled
                chooser.rows.setCurrentRow(0)
                chooser.send.click()
                record["send_stub_calls"] = len(handled)
                records.append(record)
                if not record["within_work_area"] or not record["last_item_reachable"] or not record["cancel_did_not_handle"]:
                    faults.append({"kind": "recipient-geometry-or-cancel", "file": record["file"]})
                chooser.close()
                chooser.deleteLater()
                settle(app)


try:
    (pages if args.mode == "pages" else menus)()
finally:
    manifest = {"mode": args.mode, "palette": args.palette,
                "qt_version": qVersion(), "base_style": base_style_name,
                "active_style": app.style().metaObject().className(), "available_styles": QStyleFactory.keys(),
                "platform": app.platformName(), "scale_factor": os.environ.get("QT_SCALE_FACTOR", "1"),
                "screens_are_synthetic": True,
                "screen_configuration_source": "https://raw.githubusercontent.com/qt/qtbase/v6.11.2/src/plugins/platforms/offscreen/qoffscreenintegration.cpp",
                "screens": [{"name": screen.name(), "available_geometry": rect(screen.availableGeometry()),
                             "dpi": screen.logicalDotsPerInch(), "dpr": screen.devicePixelRatio()} for screen in app.screens()],
                "records": records, "faults": faults}
    path = args.destination / f"measurements-{args.mode}-{args.palette}-{os.environ.get('QT_SCALE_FACTOR', '1')}.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    faulthandler.cancel_dump_traceback_later()
    print(f"{path.name}: records={len(records)}, geometry_faults={len(faults)}, style={app.style().objectName()}", flush=True)
