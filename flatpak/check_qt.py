"""Check the loaded Qt libraries against the Flatpak BaseApp's exact PySide pin."""

from pathlib import Path
import re


def check_versions(qt, pyside):
    requirements = Path(__file__).with_name("requirements.txt").read_text(encoding="utf-8")
    pins = re.findall(r"^PySide6-Essentials==(\d+\.\d+\.\d+)$", requirements, re.MULTILINE)
    if pins != [qt] or qt != pyside:
        raise RuntimeError(f"Flatpak requires one matching Qt/PySide patch version. "
                           f"Pins {pins}, loaded Qt {qt}, PySide {pyside}")


if __name__ == "__main__":
    import PySide6
    from PySide6 import QtCore, QtGui, QtWidgets

    # Resolve the GUI bindings as well as QtCore. Private symbols can differ
    # between patch releases on the same KDE runtime branch.
    check_versions(QtCore.qVersion(), PySide6.__version__)
    print(f"Flatpak Qt and PySide {PySide6.__version__} loaded successfully")
