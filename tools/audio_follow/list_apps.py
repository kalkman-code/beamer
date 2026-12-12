"""Print the production picker list without capture, settings or a GUI."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.audio_apps import app_sources


def main():
    if sys.platform == 'win32':
        from core.audio_windows import WindowsAudioAdapter
        adapter = WindowsAudioAdapter()
    elif sys.platform == 'darwin':
        from core.audio_macos import MacAudioAdapter
        adapter = MacAudioAdapter()
    else:
        from core.audio_linux import PipeWireAdapter
        adapter = PipeWireAdapter()
    try:
        print(json.dumps(app_sources(adapter.enumerate_sources()), ensure_ascii=False, indent=2))
    finally:
        adapter.close()


if __name__ == '__main__':
    main()
