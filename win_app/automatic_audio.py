"""Qt controls for sound and microphone while input crosses computers."""

import logging
from functools import partial
from html import escape

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

LOGGER = logging.getLogger(__name__)

from core.audio_page_model import UPDATE_PAGE, HEAR, MIC, approval_row, approval_row_content, audio_page_model, hear_countdown, sound_location
from core import display_identity
from core.i18n import N_, tr
from setup_once_ui import countdown
from grouped_settings import OptionRow, SectionPanel
import theme
import widgets


class AudioChoice(QComboBox):
    @theme.qt_override
    def paintEvent(self, event):
        if not widgets.paint_elided_choice(self):
            super().paintEvent(event)


class TaskRow(QFrame):
    def __init__(self, *, actions=1, inline=False):
        super().__init__()
        self.setProperty('vernier', 'plain')
        layout = QHBoxLayout(self) if inline else QVBoxLayout(self)
        layout.setContentsMargins(16, 11, 16, 11)
        layout.setSpacing(8 if inline else 6)
        self.description = widgets.label(' ', 'grouped-description', wrap=True)
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.description, 1 if inline else 0)
        self.buttons, self.callbacks = [], [None] * actions
        if actions:
            self.action_bar = QWidget()
            self.action_bar.setProperty('vernier', 'plain')
            buttons = QHBoxLayout(self.action_bar)
            buttons.setContentsMargins(0, 0, 0, 0)
            buttons.setSpacing(8)
            for index in range(actions):
                button = widgets.ActionButton('')
                button.clicked.connect(partial(self._press, index))
                buttons.addWidget(button)
                self.buttons.append(button)
            if not inline:
                buttons.addStretch()
            if inline:
                layout.addWidget(self.action_bar, alignment=Qt.AlignmentFlag.AlignVCenter)
            else:
                layout.addWidget(self.action_bar)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.set_status()

    def _press(self, index, _checked=False):
        if self.callbacks[index] is not None:
            self.callbacks[index]()

    def set_status(self, message='', *actions, detail=''):
        self.description.setText('\n'.join(filter(None, (message, detail))))
        self.description.setVisible(bool(message or detail))
        self.setVisible(bool(message or detail))
        if self.buttons:
            self.action_bar.setVisible(bool(actions))
        for index, button in enumerate(self.buttons):
            shown = index < len(actions)
            if shown:
                title, self.callbacks[index] = actions[index]
                if button.text() != title:
                    button.setText(title)
                button.setAccessibleDescription(message)
            else:
                self.callbacks[index] = None
            button.setVisible(shown)


def switch(panel, title, on_change, *, child=False):
    label = tr(title)
    control = widgets.Switch('')
    control.setFixedWidth(44)
    control.setAccessibleName(label)
    control.toggled.connect(on_change)
    row = panel.add(OptionRow(label, control, child=child))
    row.title.setWordWrap(True)
    return control


def reflect_switch(control, checked, enabled=True):
    previous = control.blockSignals(True)
    control.setChecked(checked)
    control.setEnabled(enabled)
    control.blockSignals(previous)


class HearPrompt(QWidget):
    """A passive prompt so a crossing does not activate the settings window."""

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setObjectName('audioHearPrompt')
        self.decision = self.open_audio = None
        self.timer = None
        self.deadline = None
        line = QHBoxLayout(self)
        line.setContentsMargins(16, 12, 16, 12)
        self.question = widgets.label('', 'body', wrap=True)
        self.question.setTextFormat(Qt.TextFormat.PlainText)
        self.question.setMaximumWidth(360)
        self.question.linkActivated.connect(self._open)
        line.addWidget(self.question)
        self.countdown_label = widgets.label('', 'body')
        line.addWidget(self.countdown_label)
        self.buttons = []
        for allow in (True, False):
            button = widgets.ActionButton('')
            self.buttons.append(button)
            button.clicked.connect(lambda _checked=False, allow=allow: self._respond(allow))
            line.addWidget(button)

    def present(self, message, labels, decision, *, open_audio=None, deadline=None):
        self.decision, self.open_audio = decision, open_audio
        self.question.setTextFormat(Qt.TextFormat.RichText if open_audio else Qt.TextFormat.PlainText)
        self.question.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                              if open_audio else Qt.TextInteractionFlag.NoTextInteraction)
        text = f'<a href="audio" style="color:{theme.colour("signal")}">{escape(message)}</a>' if open_audio else message
        self.question.setText(text)
        for button, label in zip(self.buttons, labels):
            button.setText(label)
        if deadline != self.deadline:
            self._stop_countdown()
            self.deadline = deadline
            if deadline is not None:
                self.timer = countdown(self, self.countdown_label.setText, self.hide, deadline=deadline)
        self.countdown_label.setVisible(deadline is not None)
        parent = self.parentWidget()
        screen_obj = parent.screen() if parent is not None else None
        if screen_obj is None:
            screen_obj = QApplication.primaryScreen()
        if screen_obj is None:
            self.hide()
            return False
        screen = screen_obj.availableGeometry()
        self.adjustSize()
        self.move(screen.right() - self.width() - 16, screen.top() + 16)
        try:
            self.show()
        except Exception:
            LOGGER.info('Audio approval prompt failed to show: Qt show failed', exc_info=True)
            self.hide()
            return False
        return True

    def _stop_countdown(self):
        if self.timer is not None:
            self.timer.stop()
            self.timer.deleteLater()
            self.timer = None
        self.deadline = None

    @theme.qt_override
    def hideEvent(self, event):
        self._stop_countdown()
        self.decision = self.open_audio = None
        super().hideEvent(event)

    def _open(self, _link):
        if self.open_audio is not None and self.open_audio():
            self.hide()

    def _respond(self, allow):
        if self.decision is not None and self.decision(allow=allow):
            self.hide()


class ApprovalClock(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(14, 14)

    @theme.qt_override
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.colour('signal')), 1.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawEllipse(QRectF(1.5, 1.5, 11, 11))
        painter.drawLine(7, 4, 7, 7)
        painter.drawLine(7, 7, 9, 8)


class AutomaticAudio(SectionPanel):
    def __init__(self, page, service, open_computers, open_url, *, mic_panel=None, more_panel=None):
        super().__init__('')
        self.title.hide()
        self.layout().setSpacing(0)
        self.setProperty('grouped', 'audio-section')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.body.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.page, self.service = page, service
        self.open_computers, self.open_url = open_computers, open_url or QDesktopServices.openUrl
        self._mic_panel = mic_panel
        self._more_panel = more_panel
        self.approval_peer = None
        self.incoming = self.add(TaskRow(actions=2))
        self.incoming.setObjectName('audioApproval')
        self._announced_approval = None
        heading = QHBoxLayout()
        heading.setSpacing(6)
        self.approval_clock = ApprovalClock()
        self.approval_title = widgets.label('', 'audio-approval-title', wrap=True)
        heading.addWidget(self.approval_clock)
        heading.addWidget(self.approval_title, 1)
        self.incoming.layout().insertLayout(0, heading)
        self.prompt = self.add(TaskRow(actions=2, inline=True))
        hearing_host = more_panel if getattr(page, 'switch_panel', None) is not None else self
        self.toggle = switch(hearing_host, HEAR, page.set_hearing)
        self.mic = switch(mic_panel if mic_panel is not None else self, MIC,
                          lambda enabled: page._change(mic_enabled=enabled), child=mic_panel is not None)
        sound_host = more_panel if more_panel is not None else self
        mic_host = mic_panel if mic_panel is not None else self
        self.routes = {
            'sound': sound_host.add(TaskRow()),
            'mic': mic_host.add(TaskRow()),
        }
        self._sound_status = self.routes['sound']
        self._sound_fix = self.add(TaskRow()) if more_panel is not None else self._sound_status
        self.help = self.add(TaskRow(actions=0))
        self.feedback = self.add(TaskRow(actions=0))
        self.location = sound_host.add(TaskRow(actions=0))
        self._highlight = None

    def _save_action(self, action, *args, **kwargs):
        self.help.set_status()
        self.page.set_error('' if action(*args, **kwargs) else tr('The audio setting could not be saved. Try again.'))
        self.page.refresh()

    def perform_switch_action(self, peer_id, action, reason='', owner='', *, sending=False):
        """Handle an inline action button on a standalone switch computer row."""
        service = self.service
        if action == 'computers':
            self.open_computers()
        elif action == 'update':
            self.open_url(QUrl(UPDATE_PAGE))
        elif action == 'resume':
            self.page._resume()
        elif action == 'choose':
            self.page.focus_output()
        elif service is None:
            return
        elif action == 'cancel':
            self._save_action(service.approvals.cancel, peer_id, service.approvals.snapshot(peer_id).request)
        elif action == 'ask':
            self._save_action(service.ensure_hear_approval, peer_id, **({'sending': True} if sending else {}))
        elif action == 'allow':
            self._save_action(service.allow_visit_sound, peer_id)
        elif action == 'fix':
            if owner == 'remote':
                self._save_action(service.show_remote_audio_fix, 'sound')
                return
            state = service.snapshot(discover=False) if callable(getattr(service, 'snapshot', None)) else {}
            fix = (service.product.local_automatic_fix(reason, state)
                   if hasattr(service, 'product') and reason else service.local_automatic_fix('sound'))
            if fix and fix['action'] == 'open_url':
                self.open_url(QUrl(fix['url']))
            elif fix and fix['action'] == 'show_info':
                self.help.set_status(fix['details'])
            else:
                self.page._resume()

    def _perform(self, key, peer, status):
        service = self.service
        if status.action == 'computers':
            self.open_computers()
        elif status.action == 'update':
            self.open_url(QUrl(UPDATE_PAGE))
        elif status.action == 'cancel':
            self._save_action(service.approvals.cancel, peer, service.approvals.snapshot(peer).request)
        elif status.action == 'ask':
            if service.automatic_status()['peer'] == peer:
                self._save_action(service.ensure_hear_approval, peer)
        elif status.action == 'allow':
            self._save_action(service.allow_visit_sound, peer)
        elif status.action == 'resume':
            if service.automatic_status()['peer'] == peer:
                self.page._resume()
        elif status.action in ('fix', 'choose'):
            model = service.automatic_status()
            row = model['rows'].get(key, {})
            if (model['peer'], row.get('reason'), row.get('owner')) != (peer, status.reason, status.owner):
                self.page.refresh()
                return
            if status.action == 'choose':
                self.page.focus_choice('output' if key == 'sound' else 'mic_input')
                return
            if status.owner == 'remote':
                self._save_action(service.show_remote_audio_fix, key)
                return
            fix = service.local_automatic_fix(key)
            if fix and fix['action'] == 'open_url':
                self.open_url(QUrl(fix['url']))
            elif fix and fix['action'] == 'show_info':
                self.help.set_status(fix['details'])
            else:
                self._save_action(service.retry_automatic, key)

    def _announce_approval(self, entry, title, message):
        peer, _name, state = entry
        key = peer, state.request, state.state
        if self.incoming.isVisible() and self.page.window().isActiveWindow() and key != self._announced_approval:
            self._announced_approval = key
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self.incoming, f'{title}. {message}'))

    def refresh(self, settings):
        raw, peer, sound, mic, prompt, incoming = audio_page_model(settings, self.service)
        reflect_switch(self.toggle, raw['hear_controlled'], self.service is not None)
        reflect_switch(self.mic, raw['mic_enabled'], self.service is not None)
        self.toggle.setAccessibleDescription(sound.message)
        self.mic.setAccessibleDescription(mic.message)
        take = getattr(self.service, 'take_audio_fix_highlight', None)
        if callable(take) and (task := take()):
            self._highlight = task[1:]
        # Keep routine status in More, but surface a broken route immediately.
        target = self._sound_fix if sound.needs_attention else self._sound_status
        if self.routes['sound'] is not target:
            self.routes['sound'].set_status()
            self.routes['sound'] = target
        for key, status in (('sound', sound), ('mic', mic)):
            row = self.routes[key]
            if key == 'sound' and (prompt or incoming):
                row.set_status()
                continue
            actions = [(status.label, partial(self._perform, key, peer, status))] if status.action else []
            row.set_status(status.message, *actions,
                       detail=display_identity.redact(status.detail, settings.get('hide_addresses', False)))
            if self._highlight == (key, status.reason) and status.owner == 'local' and actions:
                row.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
                widgets.reveal(row)
                self._highlight = None
        if prompt:
            offer, message = prompt
            self.prompt.set_status(message, *((tr(title), partial(self._save_action,
                self.service.respond_to_hear_prompt, offer, allow=allow))
                for title, allow in ((N_('Turn on'), True), (N_('Not now'), False))),
                detail=hear_countdown(self.service, offer))
        else:
            self.prompt.set_status()
        entry = approval_row(settings, self.service, self.approval_peer)
        if entry is None:
            self.approval_peer = self._announced_approval = None
            self.incoming.set_status()
        else:
            title, message, countdown, actions = approval_row_content(entry, self.service)
            self.approval_title.setText(title)
            pending = entry[2].state == 'incoming'
            self.approval_clock.setVisible(pending)
            if self.incoming.property('pending') != pending:
                self.incoming.setProperty('pending', pending)
                theme.repolish(self.incoming)
                theme.repolish(self.approval_title)
            self.incoming.set_status(message, *((label, partial(self._save_action, action))
                                                for label, action in actions), detail=countdown)
            for button in self.incoming.buttons:
                button.setAccessibleDescription(f'{title}. {message}')
            self._announce_approval(entry, title, message)
        self.feedback.set_status(self.page.error)
        self.location.set_status(sound_location(settings, peer))
        visible = [row for row in self.rows if not row.isHidden()]
        for row in visible:
            role = 'audio-row-last' if row is visible[-1] else 'audio-row'
            if row.property('grouped') != role:
                row.setProperty('grouped', role)
                theme.repolish(row)
        if self._mic_panel is not None or self._more_panel is not None:
            self.setVisible(bool(visible))
