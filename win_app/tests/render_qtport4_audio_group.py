"""Render synthetic Audio and Groups states through Qt's offscreen platform."""

import keychain_guard  # noqa: F401
import base64
import copy
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from audio_page import AudioPage
from group_controls import GroupControls
import theme
import widgets


PEER = base64.urlsafe_b64encode(bytes([1]) * 16).decode().rstrip("=")


class AudioService:
    available = True

    def __init__(self, state):
        self.state = state

    def snapshot(self):
        return copy.deepcopy(self.state)


class GroupRuntime:
    def __init__(self, state):
        self.state = state

    def view(self):
        return copy.deepcopy(self.state)


def render(destination):
    app = QApplication.instance() or QApplication([])
    if app.platformName() != "offscreen":
        raise RuntimeError("Synthetic page renders require the offscreen Qt platform")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    records = []
    for dark in (False, True):
        theme.set_dark(dark)
        app.setStyleSheet(theme.stylesheet())
        for width in (440, 640, 1200):
            for state in ("normal", "empty", "offline", "long-label"):
                name = "Studio desktop" if state != "long-label" else "Studio desktop with a very long synthetic display name"
                settings = dict(machine_id="self", peers=[] if state == "empty" else [dict(
                    id=PEER, name=name, platform="macos", port=24800, in_use=True)],
                    audio_follow=dict(destination=PEER if state != "empty" else "",
                                      output="headphones" if state != "empty" else ""))
                service = AudioService(dict(status="Ready for your selected route.",
                    sources=[] if state in ("empty", "offline") else [dict(id="windows:player", name=(
                        "Music player" if state != "long-label" else "Music player with a long synthetic application title"))],
                    outputs=[] if state in ("empty", "offline") else [dict(
                        id="headphones", name="Studio headphones", available=True)]))
                audio = AudioPage(lambda: copy.deepcopy(settings), lambda _: None, "windows", service=service)
                if audio.capture_app.count() > 1:
                    audio.capture_app.setCurrentIndex(1)
                group_state = dict(enabled=True, self_id="self", groups=[] if state == "empty" else [dict(
                    id="group", name="Studio group", members=[dict(id="self", name="This desktop", platform="windows"),
                        dict(id=PEER, name=name, platform="macos")], pending_removals=0)],
                    peers=[] if state == "empty" else [dict(id=PEER, name=name, available=state != "offline")],
                    pending=[dict(id="queue", kind="progress", name=name, group="Studio group",
                                  detail="Desktop is offline. Retry when it reconnects.")] if state == "offline" else [])
                group = GroupControls(GroupRuntime(group_state))
                if group.group.count() > 1:
                    group.group.setCurrentIndex(1)
                    group.member.setCurrentIndex(1)
                    group.target.setCurrentIndex(1)
                for key, page in (("audio", audio), ("groups", group)):
                    frame = QWidget()
                    frame.setObjectName("qtport4-render")
                    frame.setStyleSheet(f"QWidget#qtport4-render {{ background: {theme.colour('ground')}; }}")
                    frame.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                    frame.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                    layout = QVBoxLayout(frame)
                    layout.setContentsMargins(24, 24, 24, 24)
                    if key == "groups":
                        module = widgets.Module("Machines", heading=True)
                        module.body.addWidget(page)
                        layout.addWidget(module)
                    else:
                        layout.addWidget(page)
                    frame.resize(width, 1100)
                    frame.show()
                    for _ in range(4):
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        app.processEvents()
                    frame.resize(width, layout.heightForWidth(width))
                    app.processEvents()
                    stem = f"{key}-{'dark' if dark else 'light'}-{width}-{state}"
                    output = destination / (stem + ".png")
                    if not frame.grab().save(str(output)):
                        raise RuntimeError(f"Could not save {output}")
                    overflow = []
                    for child in page.findChildren(QWidget):
                        if not child.isVisible():
                            continue
                        point = child.mapTo(frame, QPoint())
                        if point.x() < 0 or point.x() + child.width() > width:
                            overflow.append(dict(kind=type(child).__name__, x=point.x(), width=child.width()))
                    records.append(dict(file=output.name, width=frame.width(), requested_width=width,
                                        height=frame.height(), overflow=overflow, platform=app.platformName()))
                    frame.close()
                    frame.deleteLater()
                    app.processEvents()
    (destination / "geometry.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    assert all(item["width"] == item["requested_width"] and not item["overflow"] for item in records), records
    print(f"Saved {len(records)} synthetic Audio/Groups renders; no horizontal overflow")


if __name__ == "__main__":
    render(sys.argv[1])
