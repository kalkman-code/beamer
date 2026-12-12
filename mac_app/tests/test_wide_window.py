"""Every AppKit settings page keeps a bounded column and intrinsic actions."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import tools.wide_window_matrix as matrix


class WideWindowTests(matrix.WideWindowMatrix):
    platform = "mac"
