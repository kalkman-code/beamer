"""AppKit controls for sound and microphone while input crosses computers."""

import logging
import threading
from functools import partial

LOGGER = logging.getLogger(__name__)

import AppKit
from Foundation import NSURL
from PyObjCTools import AppHelper

from core import display_identity
from core.audio_page_model import UPDATE_PAGE, HEAR, MIC, approval_row, approval_row_content, audio_page_model, hear_countdown, sound_location
from core.i18n import N_, tr
from setup_once_ui import countdown
from grouped_settings import OptionRow, SectionPanel
import macos_compat
import theme
import widgets


class TaskRow(OptionRow):
    def __init__(self, *, actions=1, inline=False, caption=None):
        self.buttons, self.callbacks = [], [None] * actions
        self.action_bar = widgets.stack(False, spacing=8) if actions else None
        for index in range(actions):
            button = widgets.action_button('', partial(self.press, index), single_line=actions == 2)
            self.action_bar.addArrangedSubview_(widgets.hug(button.view))
            self.buttons.append(button)
        super().__init__(description=' ', control=self.action_bar if inline else None, caption=caption)
        if actions and not inline:
            self.add(self.action_bar)
        self.render()

    def press(self, index):
        if self.callbacks[index] is not None:
            self.callbacks[index]()

    def render(self, message='', *actions, detail=''):
        self.description.set('\n'.join(filter(None, (message, detail))))
        self.view.setHidden_(not (message or detail))
        if self.action_bar is not None:
            self.action_bar.setHidden_(not actions)
        for index, button in enumerate(self.buttons):
            shown = index < len(actions)
            if shown:
                title, self.callbacks[index] = actions[index]
                button.set_title(title)
                button.view.setAccessibilityLabel_(title)
                button.view.setAccessibilityHelp_(message)
            else:
                self.callbacks[index] = None
            button.view.setHidden_(not shown)

    def reveal_action(self):
        button = self.buttons[0].view
        if button.window() is not None and button.window().isKeyWindow():
            button.scrollRectToVisible_(button.bounds())
            button.window().makeFirstResponder_(button)
            return True
        return False


def switch(panel, title, on_change):
    control = widgets.Switch(tr(title), on_change)
    control.words.view.setHidden_(True)
    panel.add(OptionRow(tr(title), control.view, wrap_title=True))
    return control


class HearPrompt:
    """Present the crossing offer without making Beamer the active app."""

    def __init__(self):
        self.decision = self.open_audio = None
        self.timer = None
        self.deadline = None
        self.panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (520, 68)),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered, False)
        self.panel.setTitle_(tr('Audio'))
        self.panel.setReleasedWhenClosed_(False)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setBecomesKeyOnlyIfNeeded_(True)
        self.panel.setFloatingPanel_(True)
        self.panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorMoveToActiveSpace)
        self.content = content = widgets.stack(False, spacing=8)
        content.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.question = widgets.Label('', wrap=True)
        widgets.add(content, widgets.squeeze(self.question.view))
        self.question_link = widgets.action_button(
            '', self.open, style='link', cap=326, text_alignment=AppKit.NSTextAlignmentLeft)
        widgets.add(content, widgets.squeeze(self.question_link.view))
        self.countdown_label = widgets.Label('')
        widgets.add(content, widgets.hug(self.countdown_label.view))
        self.buttons = [widgets.action_button('', partial(self.respond, allow), single_line=True)
                        for allow in (True, False)]
        for button in self.buttons:
            widgets.add(content, widgets.hug(button.view))
        view = self.panel.contentView()
        view.addSubview_(content)
        widgets.pin(content, view, (12, 16, 12, 16))

    def show(self, message, labels, decision, *, open_audio=None, deadline=None):
        self.decision, self.open_audio = decision, open_audio
        self.question.view.setHidden_(open_audio is not None)
        self.question_link.view.setHidden_(open_audio is None)
        if open_audio is None:
            self.question.set(message)
        else:
            self.question_link.set_title(message)
            self.question_link.view.setAccessibilityLabel_(message)
        for button, label in zip(self.buttons, labels):
            button.set_title(label)
            button.view.setAccessibilityLabel_(label)
        if deadline != self.deadline:
            self._stop_countdown()
            self.deadline = deadline
            if deadline is not None:
                self.timer = countdown(self.countdown_label.set, self.hide, deadline=deadline)
        self.countdown_label.view.setHidden_(deadline is None)
        self.panel.contentView().layoutSubtreeIfNeeded()
        self.panel.setContentSize_((520, max(68, self.content.fittingSize().height + 24)))
        screens = AppKit.NSScreen.screens() or ()
        screen = AppKit.NSScreen.mainScreen() or (screens[0] if screens else None)
        if screen is None:
            self.hide()
            return False
        frame = screen.visibleFrame()
        self.panel.setFrameTopLeftPoint_((AppKit.NSMaxX(frame) - 536, AppKit.NSMaxY(frame) - 16))
        try:
            self.panel.orderFrontRegardless()
        except Exception:
            LOGGER.info('Audio approval prompt failed to show: orderFrontRegardless failed', exc_info=True)
            self.hide()
            return False
        return True

    def _stop_countdown(self):
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        self.deadline = None

    def hide(self):
        self._stop_countdown()
        self.decision = self.open_audio = None
        self.panel.orderOut_(None)

    def open(self):
        open_audio = self.open_audio
        if open_audio is None:
            return
        open_audio()
        if self.open_audio is open_audio:
            self.hide()

    def respond(self, allow):
        decision = self.decision
        if decision is None:
            return
        decision(allow=allow)
        if self.decision is decision:
            self.hide()


class AutomaticAudio(SectionPanel):
    def __init__(self, page, service, open_computers, open_url, *, mic_panel=None, more_panel=None):
        super().__init__('')
        self.heading.setHidden_(True)
        self.page, self.service, self.open_computers = page, service, open_computers
        self.open_url = open_url or (lambda url: AppKit.NSWorkspace.sharedWorkspace().openURL_(
            NSURL.URLWithString_(url)))
        self.highlight = self.permission_request = None
        self.approval_peer = None
        self._announced_approval = None
        self._mic_panel = mic_panel
        self._more_panel = more_panel
        self.approval_title = widgets.Label('', weight=600, wrap=True)
        self.approval_clock = AppKit.NSImageView.alloc().init()
        self.approval_clock.setImage_(macos_compat.system_symbol(AppKit, 'clock'))
        macos_compat.configure_symbol(AppKit, self.approval_clock, 13)
        self.approval_clock.setAccessibilityElement_(False)
        heading = widgets.stack(False, spacing=6)
        heading.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        # Side by side: a full-width fill on either one collapses the row to the clock's width.
        widgets.add(heading, widgets.hug(self.approval_clock), full_width=False)
        widgets.add(heading, self.approval_title.view, full_width=False)
        self.incoming = self.add(TaskRow(actions=2, caption=heading))
        self.prompt = self.add(TaskRow(actions=2, inline=True))
        hearing_host = more_panel if getattr(page, 'switch_panel', None) is not None else self
        self.toggle = switch(hearing_host, HEAR, page.set_hearing)
        self.mic = switch(mic_panel if mic_panel is not None else self, MIC,
                          lambda enabled: page._change(mic_enabled=enabled))
        sound_host = more_panel if more_panel is not None else self
        mic_host = mic_panel if mic_panel is not None else self
        self.routes = {
            'sound': sound_host.add(TaskRow(actions=2)),
            'mic': mic_host.add(TaskRow()),
        }
        self._sound_status = self.routes['sound']
        self._sound_fix = self.add(TaskRow(actions=2)) if more_panel is not None else self._sound_status
        self.help = self.add(TaskRow(actions=0))
        self.feedback = self.add(TaskRow(actions=0))
        self.location = sound_host.add(TaskRow(actions=0))
        self.sound_setup = self.add(TaskRow(actions=2))
        self._sound_setup_pending = False
        self.mic_setup = mic_host.add(TaskRow())
        self._mic_setup_pending = False

    def save_action(self, action, *args, **kwargs):
        self.help.render()
        self.page.set_error('' if action(*args, **kwargs) else tr('The audio setting could not be saved. Try again.'))
        self.page.refresh()

    def perform_switch_action(self, peer_id, action, reason='', owner='', *, sending=False):
        """Handle an inline action button on a standalone switch computer row."""
        service = self.service
        if action == 'computers':
            self.open_computers()
        elif action == 'update':
            self.open_url(UPDATE_PAGE)
        elif action == 'resume':
            self.page._resume()
        elif action == 'choose':
            self.page.focus_output()
        elif service is None:
            return
        elif action == 'cancel':
            self.save_action(service.approvals.cancel, peer_id, service.approvals.snapshot(peer_id).request)
        elif action == 'ask':
            self.save_action(service.ensure_hear_approval, peer_id, **({'sending': True} if sending else {}))
        elif action == 'allow':
            self.save_action(service.allow_visit_sound, peer_id)
        elif action == 'fix':
            if owner == 'remote':
                self.save_action(service.show_remote_audio_fix, 'sound')
                return
            state = service.snapshot(discover=False) if callable(getattr(service, 'snapshot', None)) else {}
            fix = (service.product.local_automatic_fix(reason, state)
                   if hasattr(service, 'product') and reason else service.local_automatic_fix('sound'))
            if fix and fix['action'] == 'open_url':
                self.open_url(fix['url'])
            elif fix and fix['action'] == 'show_info':
                self.help.render(fix['details'])
            elif fix and fix['action'] == 'request_permission':
                self._prepare_sound_capture()
            else:
                self.page._resume()

    def perform(self, key, peer, status):
        service = self.service
        if status.action == 'computers':
            self.open_computers()
        elif status.action == 'update':
            self.open_url(UPDATE_PAGE)
        elif status.action == 'cancel':
            self.save_action(service.approvals.cancel, peer, service.approvals.snapshot(peer).request)
        elif status.action == 'ask':
            if service.automatic_status()['peer'] == peer:
                self.save_action(service.ensure_hear_approval, peer)
        elif status.action == 'allow':
            self.save_action(service.allow_visit_sound, peer)
        elif status.action == 'resume':
            if service.automatic_status()['peer'] == peer:
                self.page._resume()
        elif status.action in ('fix', 'choose'):
            self.fix(key, peer, status)

    def fix(self, key, peer, status):
        model = self.service.automatic_status()
        task = model['rows'].get(key, {})
        if (model['peer'], task.get('reason'), task.get('owner')) != (
                peer, status.reason, status.owner) or task.get('state') not in ('blocked', 'paused'):
            self.page.refresh()
            return
        if status.action == 'choose':
            self.page.focus_choice('output' if key == 'sound' else 'mic_input')
            return
        if status.owner == 'remote':
            self.save_action(self.service.show_remote_audio_fix, key)
            return
        fix = self.service.local_automatic_fix(key)
        action = fix['action'] if fix else 'retry'
        if action == 'open_url':
            self.open_url(fix['url'])
        elif action == 'show_info':
            self.help.render(fix['details'])
        elif action == 'request_permission':
            if self.permission_request is None:
                self.permission_request = (key, peer, status.reason)
                self.page.refresh()
                threading.Thread(target=self._request_permission,
                                 args=self.permission_request, name='audio-permission', daemon=True).start()
        else:
            self.save_action(self.service.retry_automatic, key)

    def _request_permission(self, key, peer, reason):
        try:
            self.service.request_automatic_permission(key, peer, reason, confirmed=True)
        finally:
            AppHelper.callAfter(self._permission_finished)

    def _permission_finished(self):
        self.permission_request = None
        self.page.refresh()

    def _prepare_sound_capture(self):
        if self._sound_setup_pending:
            return
        self._sound_setup_pending = True
        self.page.refresh()

        def request():
            try:
                self.service.request_sound_capture_setup(confirmed=True)
            finally:
                AppHelper.callAfter(self._sound_setup_finished)

        threading.Thread(target=request, name='audio-permission', daemon=True).start()

    def _sound_setup_finished(self):
        self._sound_setup_pending = False
        self.page.refresh()

    def _mark_sound_permission_already_on(self):
        report = getattr(self.service, 'report_sound_permission_already_on', None)
        if callable(report):
            report()
        self.page.refresh()

    def _prepare_mic_capture(self):
        if self._mic_setup_pending:
            return
        self._mic_setup_pending = True
        self.page.refresh()

        def request():
            try:
                self.service.request_mic_capture_setup(confirmed=True)
            finally:
                AppHelper.callAfter(self._mic_setup_finished)

        threading.Thread(target=request, name='audio-mic-permission', daemon=True).start()

    def _mic_setup_finished(self):
        self._mic_setup_pending = False
        self.page.refresh()

    def _refresh_sound_setup(self, sound, incoming):
        # The active route already offers its own repair on the same page.
        if self._sound_setup_pending:
            self.sound_setup.render(tr('Waiting for macOS permission…'))
            return
        if self.service is None or incoming or (sound.owner == 'local' and sound.reason.startswith('sound_permission_')):
            self.sound_setup.render()
            return
        setup = getattr(self.service, 'sound_capture_setup', None)
        fix = setup() if callable(setup) else None
        if not fix:
            self.sound_setup.render()
            return
        action = partial(self.open_url, fix['url']) if fix['action'] == 'open_url' else self._prepare_sound_capture
        actions = [(fix['label'], action)]
        if (not fix.get('stale')
                and callable(getattr(self.service, 'report_sound_permission_already_on', None))):
            actions.append((tr('Already on in System Settings'), self._mark_sound_permission_already_on))
        self.sound_setup.render(fix['message'], *actions)

    def _refresh_mic_setup(self, mic, raw):
        if self._mic_setup_pending:
            self.mic_setup.render(tr('Waiting for macOS permission…'))
            return
        if (self.service is None or not raw.get('mic_enabled')
                or (mic.owner == 'local' and mic.reason.startswith('mic_permission_'))):
            self.mic_setup.render()
            return
        setup = getattr(self.service, 'mic_capture_setup', None)
        fix = setup() if callable(setup) else None
        if not fix:
            self.mic_setup.render()
            return
        action = partial(self.open_url, fix['url']) if fix['action'] == 'open_url' else self._prepare_mic_capture
        self.mic_setup.render(fix['message'], (fix['label'], action))

    def _announce_approval(self, entry, title, message):
        peer, _name, state = entry
        key = peer, state.request, state.state
        window = self.incoming.view.window()
        if window is not None and window.isKeyWindow() and key != self._announced_approval:
            self._announced_approval = key
            AppKit.NSAccessibilityPostNotificationWithUserInfo(
                window, AppKit.NSAccessibilityAnnouncementRequestedNotification,
                {AppKit.NSAccessibilityAnnouncementKey: f'{title}. {message}',
                 AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityMedium})

    def refresh(self, settings):
        raw, peer, sound, mic, prompt, incoming = audio_page_model(settings, self.service)
        self.toggle.value = raw['hear_controlled']
        self.mic.value = raw['mic_enabled']
        self.toggle.set_enabled(self.service is not None)
        self.mic.set_enabled(self.service is not None)
        self.toggle.view.setAccessibilityHelp_(sound.message)
        self.mic.view.setAccessibilityHelp_(mic.message)
        if self.service is not None:
            take = getattr(self.service, 'take_audio_fix_highlight', None)
            if callable(take):
                self.highlight = take() or self.highlight
        # Keep routine status in More, but surface a broken route immediately.
        target = self._sound_fix if sound.needs_attention else self._sound_status
        if self.routes['sound'] is not target:
            self.routes['sound'].render()
            self.routes['sound'] = target
        for key, status in (('sound', sound), ('mic', mic)):
            row = self.routes[key]
            if key == 'sound' and (prompt or incoming):
                row.render()
                continue
            if self.permission_request == (key, peer, status.reason) and status.owner == 'local':
                row.render(tr('Waiting for macOS permission…'))
                continue
            actions = [(status.label, partial(self.perform, key, peer, status))] if status.action else []
            if (key == 'sound' and status.owner == 'local'
                    and status.reason in ('sound_permission_required', 'sound_permission_denied')
                    and callable(getattr(self.service, 'report_sound_permission_already_on', None))
                    and not (callable(getattr(self.service, 'sound_permission_stale', None))
                             and self.service.sound_permission_stale())):
                actions.append((tr('Already on in System Settings'), self._mark_sound_permission_already_on))
            row.render(status.message, *actions,
                       detail=display_identity.redact(status.detail, settings.get('hide_addresses', False)))
            if self.highlight == (peer, key, status.reason) and actions and row.reveal_action():
                self.highlight = None
        if prompt:
            offer, message = prompt
            self.prompt.render(message, *((tr(title), partial(self.save_action,
                self.service.respond_to_hear_prompt, offer, allow=allow))
                for title, allow in ((N_('Turn on'), True), (N_('Not now'), False))),
                detail=hear_countdown(self.service, offer))
        else:
            self.prompt.render()
        entry = approval_row(settings, self.service, self.approval_peer)
        if entry is None:
            self.approval_peer = self._announced_approval = None
            self.incoming.render()
        else:
            title, message, countdown, actions = approval_row_content(entry, self.service)
            pending = entry[2].state == 'incoming'
            self.approval_title.set(title, ink='signal' if pending else 'ink')
            self.approval_clock.setHidden_(not pending)
            if pending:
                self.approval_clock.setContentTintColor_(theme.colour('signal'))
            widgets.paint(self.incoming.view, stroke='signal' if pending else None, radius=4)
            self.incoming.render(message, *((label, partial(self.save_action, action))
                                            for label, action in actions), detail=countdown)
            for button in self.incoming.buttons:
                button.view.setAccessibilityHelp_(f'{title}. {message}')
            self._announce_approval(entry, title, message)
        self.feedback.render(self.page.error)
        self.location.render(sound_location(settings, peer))
        self._refresh_sound_setup(sound, incoming)
        self._refresh_mic_setup(mic, raw)
        super().refresh()
        if self._mic_panel is not None:
            self._mic_panel.refresh()
        if self._more_panel is not None:
            self._more_panel.refresh()
        # Hide the top banner card completely when no approval, prompt, setup, or error is shown.
        if self._mic_panel is not None or self._more_panel is not None:
            self.view.setHidden_(all(row.view.isHidden() for row in self.rows))
