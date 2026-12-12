"""First-launch setup on the Mac: one needed step at a time, above Readiness.

Each button uses the page's existing control: the Accessibility and Input Monitoring requests,
the Computers pairing sheet, and System Settings for Local Network and Screen Recording, which
macOS grants only there. Steps come from core.first_setup; each one can be skipped.
"""

import AppKit
import Quartz

import motion
import theme
import tokens
import widgets
from core import first_setup
from core.i18n import tr

LOCAL_NETWORK_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork"
SCREEN_RECORDING_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"


def screen_recording_granted():
    return bool(Quartz.CGPreflightScreenCaptureAccess())


def setup_flow(control):
    return first_setup.SetupFlow(
        "macos", first_setup.SetupRecord(first_setup.record_path(control.settings_store.path)))


def setup_needs(control):
    access, listening = control._setup_grants()
    paired = control._paired()
    return {"accessibility": not access, "input_monitoring": not listening,
            "local_network": not paired, "screen_recording": not control._grant("screen_recording"),
            "pair": not paired}


def open_settings(url):
    AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(url))


class SetupCard:
    def __init__(self, control, flow=None):
        self.control = control
        self.flow = flow if flow is not None else setup_flow(control)
        self.current = None
        module = widgets.Module(spacing=10)
        self.view = module.view
        self.view.layer().setCornerRadius_(tokens.RADIUS["section"])
        module.add(widgets.eyebrow(tr(first_setup.TITLE)))
        self.count = widgets.Label("", theme.TYPE["small"], ink="ink_3")
        module.add(self.count.view)
        self.title = widgets.Label("", theme.TYPE["body"], 700)
        module.add(self.title.view)
        self.text = widgets.note("")
        module.add(self.text.view)
        self.grant = widgets.action_button(tr("Request Accessibility access…"), self._grant, style="primary")
        self.local_network = widgets.action_button(
            tr("Open Local Network settings"), self._local_network, style="primary")
        self.pair = widgets.action_button(tr("Pair a computer"), self._pair, style="primary")
        self.actions = {"accessibility": self.grant, "input_monitoring": self.grant,
                        "screen_recording": self.grant, "local_network": self.local_network, "pair": self.pair}
        line = widgets.stack(vertical=False, spacing=8)
        for button in (self.grant, self.local_network, self.pair):
            line.addArrangedSubview_(button.view)
        line.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        module.add(line)
        self.cross = widgets.note(tr(first_setup.CROSS))
        module.add(self.cross.view)
        module.add(widgets.hairline())
        self.skip = widgets.action_button(tr(first_setup.SKIP), self._skip)
        self.skip_all = widgets.action_button(tr(first_setup.SKIP_ALL), self._skip_all, style="quiet")
        footer = widgets.stack(vertical=False, spacing=8)
        for button in (self.skip, self.skip_all):
            footer.addArrangedSubview_(button.view)
        footer.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        module.add(footer)
        self.skip_help = widgets.note("")
        module.add(self.skip_help.view)
        self.view.setAccessibilityLabel_(tr(first_setup.TITLE))

    def needs(self):
        return setup_needs(self.control)

    def is_open(self):
        return self.flow.view(self.needs()) is not None

    def refresh(self):
        view = self.current = self.flow.view(self.needs())
        motion.set_hidden(self.view, view is None)
        self._refresh_page_actions()
        if view is None:
            return
        self.count.set(tr(first_setup.STEP_COUNT).format(number=view.number, total=view.total))
        self.title.set(tr(first_setup.TITLES[view.key]))
        self.text.set(tr(first_setup.TEXTS[view.key]))
        shown = self.actions[view.key]
        if shown is self.grant:
            if view.key == "accessibility":
                title = tr("Request Accessibility access…")
            elif view.key == "input_monitoring":
                title = tr("Request Input Monitoring access…")
            elif view.key in self.flow.record.asked:
                title = tr("Open Screen Recording settings")
            else:
                title = tr("Request Screen Recording access…")
            self.grant.set_title(title)
        self.skip_help.set(tr(first_setup.SKIP_ALL_HELP if view.total == 1 else first_setup.SKIP_HELP))
        for button in (self.grant, self.local_network, self.pair):
            motion.set_hidden(button.view, button is not shown)
        motion.set_hidden(self.cross.view, view.key != "pair")
        # These are mutually exclusive labels; cross-fading briefly shows both actions.
        motion.set_hidden_now(self.skip.view, view.total == 1)
        motion.set_hidden_now(self.skip_all.view, view.total != 1)

    def run_again(self):
        self.flow.reopen()
        self.refresh()
        return self.current is not None

    def _grant(self):
        key = self.current.key if self.current is not None else None
        if key == "accessibility":
            self.control.requestAccessibility_(None)
        elif key == "input_monitoring":
            self.control.requestInputMonitoring_(None)
        elif key == "screen_recording":
            # macOS asks once per install; after that only System Settings can grant it.
            if key in self.flow.record.asked:
                open_settings(SCREEN_RECORDING_URL)
            else:
                Quartz.CGRequestScreenCaptureAccess()
                self.flow.record.mark_asked(key)
        self.refresh()

    def _local_network(self):
        # macOS reports no Local Network state, so opening its settings completes the step;
        # pairing proves the access, and Run setup again shows the step while still unpaired.
        open_settings(LOCAL_NETWORK_URL)
        self.flow.skip("local_network")
        self.refresh()

    def _pair(self):
        self.control._open_computer_pairing()

    def _skip(self):
        if self.current is not None:
            self.flow.skip(self.current.key)
        self.refresh()

    def _skip_all(self):
        self.flow.skip_all(self.needs())
        self.refresh()

    def _refresh_page_actions(self):
        if hasattr(self.control, "readiness_setup_again_row"):
            import readiness_page
            readiness_page.refresh_actions(self.control)
