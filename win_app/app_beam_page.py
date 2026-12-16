"""View-only App Beam controls in three native Grouped sections."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from core import display_identity, peerlist
from core.i18n import approval_countdown, tr
from app_beam_capture import decode_image
import widgets
import tokens
from grouped_settings import OptionRow, SectionPanel, StatusPill
import theme


class AppBeamPage(QWidget):
    def __init__(self, settings, feature, parent=None):
        super().__init__(parent)
        self._settings, self.feature = settings, feature
        self._image_bytes = None
        self._image = None
        self.setAccessibleName(tr('App Beam'))
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(round(tokens.GROUPED['section_gap']))
        self.session = SectionPanel(tr('Session'))
        self.state = widgets.label(tr('Ready to share one app'), 'body', wrap=True)
        self.feedback = widgets.label('', 'note', wrap=True)
        self.feedback.setAccessibleName(tr('App Beam status'))
        self.allow = widgets.ActionButton(tr('Allow once'))
        self.allow.setProperty('vernier', 'primary')
        self.allow.clicked.connect(lambda: self._decide(True))
        self.decline = widgets.ActionButton(tr('Decline'))
        self.decline.clicked.connect(lambda: self._decide(False))
        self.stop = widgets.ActionButton(tr('Stop App Beam'))
        self.stop.clicked.connect(self._stop)
        self.status_actions = QWidget()
        self.status_actions.setProperty('vernier', 'plain')
        status_actions = QHBoxLayout(self.status_actions)
        status_actions.setContentsMargins(0, 0, 0, 0)
        status_actions.setSpacing(12)
        for button in (self.allow, self.decline, self.stop):
            status_actions.addWidget(button)
        status_actions.addStretch()
        status_body = QWidget()
        status_body.setProperty('vernier', 'plain')
        status_layout = QVBoxLayout(status_body)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.addWidget(self.feedback)
        status_layout.addWidget(self.status_actions)
        self.session.add(OptionRow(tr('App Beam'), StatusPill(self.state),
            tr('View only. Audio and input stay here.'), content=status_body))
        column.addWidget(self.session)

        send = SectionPanel(tr('Send an app window'))
        self.app = self._choice(send, tr('App window'))
        self.destination = self._choice(send, tr('Send to'))
        self.quality = self._choice(send, tr('Picture quality'))
        self.quality.addItem(tr('Balanced · 5 fps'), 'balanced')
        self.quality.addItem(tr('Low bandwidth · 2 fps'), 'low')
        self.start = widgets.ActionButton(tr('Start App Beam'))
        self.start.setProperty('vernier', 'primary')
        self.start.clicked.connect(self._start)
        self.refresh_button = widgets.ActionButton(tr('Refresh windows'))
        self.refresh_button.clicked.connect(self._refresh_windows)
        self.send_actions = QWidget()
        self.send_actions.setProperty('vernier', 'plain')
        send_actions = QHBoxLayout(self.send_actions)
        send_actions.setContentsMargins(0, 0, 0, 0)
        send_actions.setSpacing(12)
        for button in (self.start, self.refresh_button):
            send_actions.addWidget(button)
        send_actions.addStretch()
        send.add(OptionRow(content=self.send_actions))
        send.body.addWidget(widgets.label(tr('The other computer must allow each session. Closing the app window stops sharing.'),
                                         'note', wrap=True))
        column.addWidget(send)

        receive = SectionPanel(tr('Receive an app window'))
        self.incoming = widgets.label('', 'note', wrap=True)
        receive.body.addWidget(self.incoming)
        self.picture = QLabel()
        self.picture.setAccessibleName(tr('Shared app window, view only'))
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setFixedHeight(220)
        self.picture.setMinimumWidth(0)
        self.picture.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.picture_row = receive.add(OptionRow(content=self.picture))
        self.sections = (self.session, send, receive)
        column.addWidget(receive)
        column.addStretch()
        for choice in (self.app, self.destination, self.quality):
            choice.currentIndexChanged.connect(self.refresh)
        if feature is not None:
            feature.arm_approval()
            feature.changed.connect(self.refresh)
        self.refresh()

    def _choice(self, module, caption):
        choice = QComboBox()
        choice.setAccessibleName(caption)
        choice.setMinimumWidth(0)
        choice.setMaximumWidth(252)
        choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        choice.setMinimumContentsLength(12)
        module.add(OptionRow(caption, choice))
        return choice

    def _reflect(self, choice, rows, enabled):
        selected = choice.currentData()
        blocked = choice.blockSignals(True)
        if [(choice.itemData(i), choice.itemText(i)) for i in range(choice.count())] != rows:
            choice.clear()
            for key, label in rows:
                choice.addItem(label, key)
        choice.setCurrentIndex(max(0, choice.findData(selected)))
        choice.setEnabled(enabled)
        choice.blockSignals(blocked)

    def _refresh_windows(self):
        if self.feature is not None:
            self.feature.refresh_windows()
        self.refresh()

    def _start(self):
        if self.feature is not None:
            self.feature.start(self.destination.currentData(), self.app.currentData(),
                               self.app.currentText(), self.quality.currentData())
        self.refresh()

    def _decide(self, approved):
        if self.feature is not None:
            self.feature.decide(approved)
        self.refresh()

    def _stop(self):
        if self.feature is not None:
            self.feature.stop()
        self.refresh()

    def refresh(self, *_):
        feature = self.feature
        snapshot = feature.service.snapshot() if feature else dict(state='idle', incoming=None, links=[], image=None)
        idle = snapshot['state'] == 'idle'
        headings = {'idle': tr('Ready to share one app'), 'offering': tr('Waiting for approval'),
                    'pending': tr('An app window is waiting'), 'sending': tr('Sharing an app window'),
                    'viewing': tr('Viewing an app window')}
        self.state.setText(headings.get(snapshot['state'], tr('App Beam')))
        detail = {'pending': tr('A paired computer wants to share a window.'),
                  'offering': tr('Allow the session on the other computer.'),
                  'sending': snapshot.get('label') or tr('The selected window is being shared.'),
                  'viewing': snapshot.get('label') or tr('The other computer is sharing an app window.')}
        self.feedback.setText(detail.get(snapshot['state'], tr(feature.status) if feature else
                                         tr('App Beam is unavailable here.')))
        windows = feature.windows if feature else []
        self._reflect(self.app, [('', tr('Choose a window'))] + windows, idle and bool(windows))
        settings = self._settings()
        peers = {entry['id']: entry for entry in settings.get('peers', ()) if entry.get('id')}
        hide = settings.get('hide_addresses', False)
        labels = {ident: (peerlist.label_for(list(peers.values()), peer_id=ident, hide=True)
                         if hide else entry.get('name')) or tr('Paired computer')
                  for ident, entry in peers.items()}
        links, seen = [], set()
        for key, peer in snapshot['links']:
            if peer not in seen and peer in peers:
                seen.add(peer)
                links.append((key, labels[peer]))
        self._reflect(self.destination, [('', tr('Choose a computer'))] + links, idle and bool(links))
        self.quality.setEnabled(idle)
        self.start.setEnabled(feature is not None and idle and bool(self.app.currentData()) and bool(self.destination.currentData()))
        live = snapshot['state'] in ('offering', 'sending', 'viewing')
        self.stop.setVisible(live)
        self.stop.setEnabled(live)
        self.refresh_button.setEnabled(idle and feature is not None)
        incoming = snapshot['incoming']
        if incoming:
            peer = labels.get(incoming['peer'], tr('Paired computer'))
            self.feedback.setText(tr('{computer} wants to share {app}.').format(computer=peer, app=incoming['label']))
            text = tr('Allow or decline the request above.')
        elif snapshot['state'] == 'viewing':
            text = tr('View only. Stop clears the picture.')
        else:
            text = tr('Incoming requests appear here. Pair and connect a computer to receive.')
        names = [entry.get(key) for entry in peers.values() for key in ('name', 'label', 'host')]
        self.feedback.setText(display_identity.redact(self.feedback.text(), hide, names))
        if incoming and incoming.get('expires_at') is not None:
            text = '\n'.join((text, approval_countdown(incoming['expires_at'])))
        self.incoming.setText(text)
        self.allow.setEnabled(incoming is not None)
        self.decline.setEnabled(incoming is not None)
        self.allow.setVisible(incoming is not None)
        self.decline.setVisible(incoming is not None)
        self.status_actions.setVisible(incoming is not None or live)
        raw = snapshot['image'] if snapshot['state'] == 'viewing' else None
        if raw != self._image_bytes:
            self._image_bytes = raw
            self._image = decode_image(raw) if raw else None
        self._show_image()

    def _show_image(self):
        if self._image is None:
            self.picture.clear()
            self.picture.hide()
        else:
            image = self._image.scaled(max(1, self.picture.width()), 220, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
            self.picture.setPixmap(QPixmap.fromImage(image))
            self.picture.show()
        self.picture_row.refresh_visibility()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._show_image()
