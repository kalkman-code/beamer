"""Probe compatibility import for the shared desktop audio engine."""

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.audio_engine import *
