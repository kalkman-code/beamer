"""Render the synthetic Crossing page and every one-to-five editing-map layout."""

import json
from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import test_winzone as fixture
import theme
from PySide6.QtCore import QCoreApplication, QEvent


def main():
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=True)
    fixture.WinzoneTests.setUpClass()
    case = fixture.WinzoneTests("runTest")
    try:
        case.setUp()
        window = case.window
        rows = []
        for dark in (False, True):
            theme.set_dark(dark)
            window._apply_theme()
            for width in (640, 1300):
                window.resize(width, 1100)
                case.settle()
                window.grab().save(str(output / f"crossing-{'dark' if dark else 'light'}-{width}.png"))
                for count in range(1, 6):
                    context = window._zone_editor_context()
                    context["computer"] = case.own
                    context["atlas"] = {case.own: {"displays": {"1": {}, "2": {}}}}
                    for index in range(count - 1):
                        context["atlas"][f"peer-{index}"] = {"displays": {"remote": {}}}
                        context["labels"][f"peer-{index}"] = f"Studio computer {index + 1}"
                    editor = window.crossing_zone_editor
                    with mock.patch.object(editor, "context", return_value=context):
                        editor.refresh_context()
                        case.settle()
                        canvas = editor.canvas
                        frames = canvas.map_frames()
                        assert len(frames) == count + 1
                        assert all(0 <= rect.left() < rect.right() <= canvas.width()
                                   and rect.bottom() <= canvas.height() for *_, rect in frames)
                        canvas.grab().save(str(output / f"map-{'dark' if dark else 'light'}-{width}-{count}.png"))
                        rows.append(dict(dark=dark, window_width=width, computers=count,
                                         canvas_width=canvas.width(), canvas_height=canvas.height()))
        (output / "geometry.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(f"{len(rows)} map layouts and four Crossing pages rendered; zero map clipping")
    finally:
        case.doCleanups()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == "__main__":
    main()
