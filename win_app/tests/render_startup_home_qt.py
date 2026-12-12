"""Render the startup states and Home control using a synthetic desktop portal."""

import argparse
import json
import os
from pathlib import Path
import time
from unittest import mock

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

import flatpak_startup_qt
import home_pill
import theme
from win_app.tests.test_flatpak_startup_qt import BackgroundBus


def render(app, output, mode, width, state):
    theme.set_dark(mode == "dark")
    bus = BackgroundBus()
    answer = (1, {}) if state == "denied" else (0, {"autostart": state == "on"})
    bus.answers["RequestBackground"] = answer
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.setSpacing(20)
    module = flatpak_startup_qt.FlatpakStartupModule(connect=lambda: bus)
    layout.addWidget(module)
    pill = home_pill.HomePill(lambda: None)
    try:
        if state != "unknown":
            (module.disable if state == "off" else module.enable).click()
            deadline = time.monotonic() + 2
            while module._worker is not None and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.002)
            if module._worker is not None:
                raise RuntimeError("Synthetic startup response did not finish")
        elif bus.calls:
            raise AssertionError("Rendering unknown startup state requested consent")
        with mock.patch.object(home_pill, "support_reason", return_value=""):
            pill.sync(True, "Studio PC · upstairs workspace")
            app.processEvents()
            pill_image = pill.grab()
        pill.hide()
        caption = QLabel("Home control while this computer is driven")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        preview = QLabel()
        preview.setPixmap(pill_image)
        layout.addWidget(preview)
        host.setStyleSheet(theme.stylesheet())
        host.setFixedWidth(width)
        host.adjustSize()
        host.show()
        app.processEvents()
        host.adjustSize()
        app.processEvents()
        image = host.grab().toImage()
        name = f"startup-home-{mode}-{width}-{state}.png"
        if not image.save(str(output / name)):
            raise OSError(f"Could not save {name}")
        measurements = {}
        for key, label in (("status", module.status), ("hint", module.hint)):
            bounds = label.fontMetrics().boundingRect(
                QRect(0, 0, label.width(), 10000), int(Qt.TextFlag.TextWordWrap), label.text())
            if bounds.height() > label.height() + 2:
                raise AssertionError(f"{name}: {key} text needs {bounds.height()}, has {label.height()}")
            measurements[key] = {"width": label.width(), "height": label.height(),
                                 "text_height": bounds.height()}
        return image, {"file": name, "width": width, "height": host.height(),
                       "portal_requests": len(bus.made("RequestBackground")), "labels": measurements}
    finally:
        module.shutdown()
        if module._worker is not None:
            module._worker.join(1)
        pill.shutdown()
        pill.deleteLater()
        host.close()
        host.deleteLater()
        os.close(bus._read)
        os.close(bus._write)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    if app.platformName() != "offscreen":
        raise RuntimeError("This fixture requires Qt's offscreen platform")
    options.output.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    rows = []
    evidence = []
    for state in ("unknown", "on", "off", "denied"):
        row = []
        for mode in ("light", "dark"):
            for width in (440, 640):
                image, measurements = render(app, options.output, mode, width, state)
                row.append((image, f"{mode} · {width}px · {state}"))
                evidence.append(measurements)
        rows.append(row)
    gap, caption = 16, 28
    row_heights = [max(image.height() for image, _ in row) + caption for row in rows]
    composite = QImage(440 * 2 + 640 * 2 + gap * 5, sum(row_heights) + gap * 5,
                       QImage.Format.Format_ARGB32)
    composite.fill(QColor("#30322e"))
    painter = QPainter(composite)
    painter.setFont(QFont("Segoe UI", 10))
    painter.setPen(QColor("#ffffff"))
    y = gap
    for row, height in zip(rows, row_heights):
        x = gap
        for image, title in row:
            painter.drawText(x, y + 18, title)
            painter.drawImage(x, y + caption, image)
            x += image.width() + gap
        y += height + gap
    painter.end()
    if not composite.save(str(options.output / "startup-home-composite.png")):
        raise OSError("Could not save startup composite")
    (options.output / "startup-home-measurements.json").write_text(
        json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"Rendered {len(evidence)} startup/Home states; all wrapped labels fit.")


if __name__ == "__main__":
    main()
