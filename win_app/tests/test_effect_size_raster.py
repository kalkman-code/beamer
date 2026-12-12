import os
import sys
from pathlib import Path

# This module measures the Qt renderer on every platform, a Mac's offscreen runs included.
os.environ["BEAMER_RENDER_APP"] = "win_app"
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.tests.effect_size_probe import NativeSizeRasterTests
