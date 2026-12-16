"""Pocket download link and live local pairing codes."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QFrame, QSizePolicy, QVBoxLayout, QWidget

from core import pairing, mobile_access
from core.i18n import N_, tr
from machines_win import QrView
import qr_code
import widgets
import theme


class PocketPairing(QWidget):
    def __init__(self, on_refresh, on_cancel, parent=None):
        super().__init__(parent)
        self.setObjectName('pocket_pairing')
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        layout.addWidget(widgets.label(tr('Pair a phone'), 'heading', wrap=True))
        self.cards_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.cards_layout.setSpacing(12)
        self.qrs = {}
        self.cards = []
        for platform, name in (('ios', N_('iPhone and iPad')), ('android', N_('Android'))):
            card = QFrame()
            card.setProperty('vernier', 'module')
            card.setMinimumWidth(0)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            body = QVBoxLayout(card)
            body.setContentsMargins(10, 10, 10, 10)
            body.addWidget(widgets.label(tr(name), 'key', wrap=True))
            qr = self.qrs[platform] = QrView()
            qr.setAccessibleName(tr('{platform} phone pairing code').format(platform=tr(name)))
            body.addWidget(qr, 0, Qt.AlignmentFlag.AlignHCenter)
            self.cards.append(card)
            self.cards_layout.addWidget(card, 1)
        layout.addLayout(self.cards_layout)
        self.status = widgets.label('', 'note', wrap=True)
        self.status.setAccessibleName(tr('Phone pairing status'))
        layout.addWidget(self.status)
        self.manual = widgets.label('', 'note', wrap=True)
        self.manual.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.manual.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout.addWidget(self.manual)
        self.refresh_button = widgets.ActionButton(tr('New codes'))
        self.refresh_button.clicked.connect(lambda: on_refresh())
        self.cancel_button = widgets.ActionButton(tr('Cancel pairing'))
        self.cancel_button.clicked.connect(lambda: on_cancel())
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.cancel_button)
        self._texts = None
        self.set_offer(None)

    def set_offer(self, inner, seconds=0, code='', address='', note=''):
        live = bool(inner and seconds > 0)
        for card in self.cards:
            card.setVisible(live)
        texts = tuple(pairing.pocket_qr_text(inner, platform) if live else None
                      for platform in self.qrs)
        if texts != self._texts:
            rows = [qr_code.modules(text) if text else None for text in texts]
            for qr, modules in zip(self.qrs.values(), rows):
                qr.set_rows(modules or [])
                qr.setVisible(modules is not None)
                qr.setAccessibleDescription(tr('Live pairing code; expires with the other platform code.') if live
                                           else tr('Beta signup only. Refresh pairing codes in Beamer’s Mobile page to pair.'))
            self._texts = texts
            self._adapt(self.width())
        self.status.setText(note or (tr('Expires in {n} s').format(n=seconds) if live else
                                    tr('Pairing expired or cancelled. Refresh pairing codes to pair.')))
        if not note and qr_code.segno is None:
            self.status.setText(tr('QR codes are unavailable. Use the Pocket download link or manual pairing details.'))
        self.manual.setText(tr('Older Pocket? Enter this address and code in Pocket: {address} · {code}. Update Pocket to scan these codes.').format(address=address, code=code) if live and code and address else '')
        self.manual.setVisible(bool(self.manual.text()))

    def _adapt(self, width):
        required = sum(card.minimumSizeHint().width() for card in self.cards) + self.cards_layout.spacing()
        self.cards_layout.setDirection(QBoxLayout.Direction.LeftToRight if width >= max(680, required)
                                       else QBoxLayout.Direction.TopToBottom)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt(event.size().width())
