"""This machine's capture approval, deliberately outside shared Design settings."""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
import widgets
from core.i18n import tr


class PortalPeekSettings(QWidget):
    def __init__(self, enabled, changed):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        module = widgets.Module(tr('Live portals'), alpha='design-live-portals')
        self.enabled = widgets.Switch(tr('Show the other side in portals'))
        self.enabled.setChecked(enabled)
        self.enabled.toggled.connect(changed)
        module.body.addWidget(self.enabled)
        self.explanation = widgets.label(tr('Shares a small live view of this screen with a directly paired computer while its pointer approaches a portal. Both computers must enable this. Screen permission is requested only when you turn this on.'), 'hint')
        self.explanation.setWordWrap(True)
        module.body.addWidget(self.explanation)
        self.note = widgets.label('', 'hint')
        self.note.setWordWrap(True)
        module.body.addWidget(self.note)
        layout.addWidget(module)

    def reflect(self, enabled, note=''):
        blocker = QSignalBlocker(self.enabled)
        self.enabled.setChecked(enabled)
        del blocker
        self.note.setText(note)
