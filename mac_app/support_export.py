"""Explicit, local-only support export for the Mac. Never opens or reads Beamer.log."""

import copy
import json
import os
import platform

import AppKit
import Foundation
import objc

from core import protocol
from core.diagnostics import DiagnosticBuffer
from core import alpha as core_alpha
from core.i18n import N_, tr
import theme
import widgets

SAVE_FAILED = N_("Could not save the report. Choose another location and try again.")


def packaged_build():
    """Only a packaged app's own Info.plist is the build; a source run would read Python's."""
    if not os.environ.get("RESOURCEPATH"):
        return None
    return str(AppKit.NSBundle.mainBundle().infoDictionary().get("CFBundleVersion") or "") or None


class DiagnosticSource:
    """The one buffer for this running app, and the aggregate connection state that feeds it.

    Either direction keeps the Mac connected, so the state is derived from both and an event is
    recorded only when it changes. Main thread only: `note` runs on the status tick."""

    def __init__(self, version, buffer=None):
        self.buffer = buffer or DiagnosticBuffer()
        self.version = version
        self.state = "disconnected"
        self.outcome = "never_attempted"

    def note(self, sending, receiving_state):
        state = ("connected" if sending or receiving_state == "connected"
                 else "unknown" if receiving_state == "error" else "disconnected")
        if state == self.state:
            return
        self.buffer.record(
            code="connection_transition", feature="connection", from_state=self.state, to_state=state,
            error="unknown" if state == "unknown" else "none")
        self.state = state
        self.outcome = "failed" if state == "unknown" else state

    def export(self, include_diagnostics=False):
        return self.buffer.export(
            platform="macos", app_version=self.version, app_build=packaged_build(),
            os_version=platform.mac_ver()[0], wire_version=protocol.LINK_VERSION, feature="connection",
            last_connection_outcome=self.outcome, include_diagnostics=include_diagnostics)


def choose_path():
    panel = AppKit.NSSavePanel.savePanel()
    panel.setTitle_(core_alpha.titled(tr("Save support report")))
    panel.setNameFieldStringValue_(N_("Beamer-support.json"))
    panel.setAllowedContentTypes_([])
    if panel.runModal() != AppKit.NSModalResponseOK:
        return None
    return str(panel.URL().path())


def write_atomically(path, data):
    blob = Foundation.NSData.dataWithBytes_length_(data, len(data))
    return bool(blob.writeToFile_options_error_(path, Foundation.NSDataWritingAtomic, None)[0])


class SupportExportPanel(AppKit.NSObject):
    """Frozen preview of one report: Include diagnostics starts off, Close discards it all."""

    def initWithSnapshot_(self, snapshot):
        self = objc.super(SupportExportPanel, self).init()
        if self is None:
            return None
        self._snapshot = copy.deepcopy(snapshot)
        self.choose_path = choose_path
        self.write = write_atomically
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (560, 520)),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable | AppKit.NSWindowStyleMaskResizable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(core_alpha.titled(tr("Save support report")))
        self.window.setDelegate_(self)
        self.window.setReleasedWhenClosed_(False)
        self.window.setAppearance_(theme.appearance_named(theme.is_dark()))
        self.window.setBackgroundColor_(theme.colour("ground"))
        self.window.setContentMinSize_(AppKit.NSMakeSize(420, 360))
        producer = self._snapshot["producer"]
        body = widgets.stack(spacing=12)
        widgets.add(body, widgets.note(
            tr("Review this report before saving. It contains app and system versions. Optional diagnostics contain recent connection outcomes, without computer names, addresses, input or raw logs. Nothing is sent automatically.")).view)
        widgets.add(body, widgets.note(
            tr("Beamer {version}; build {build}; {platform} {os_version}.").format(
                version=producer['app_version'] or tr("Unknown"),
                build=producer['app_build'] or tr("Unknown"),
                platform=producer['platform'], os_version=producer['os_version'] or tr("Unknown"))).view)
        self.include = widgets.Switch(tr("Include diagnostics"), on_change=lambda _on: self._refresh())
        widgets.add(body, self.include.view)
        self.summary = widgets.note("")
        widgets.add(body, self.summary.view)
        self.show_json = widgets.Switch(tr("Show full JSON"), on_change=self._show_json)
        widgets.add(body, self.show_json.view)
        self.text = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (500, 260)))
        self.text.setEditable_(False)
        self.text.setRichText_(False)
        self.text.setFont_(AppKit.NSFont.monospacedSystemFontOfSize_weight_(11, AppKit.NSFontWeightRegular))
        self.text.setAutoresizingMask_(AppKit.NSViewWidthSizable)
        self.text.textContainer().setWidthTracksTextView_(True)
        self.text.setAccessibilityLabel_(tr("Report contents"))
        self.scroll = AppKit.NSScrollView.alloc().init()
        self.scroll.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setHasHorizontalScroller_(False)
        self.scroll.setDocumentView_(self.text)
        self.scroll.heightAnchor().constraintGreaterThanOrEqualToConstant_(160).setActive_(True)
        widgets.add(body, self.scroll)
        self.scroll.setHidden_(True)
        self.status = widgets.note()
        widgets.add(body, self.status.view)
        row = widgets.stack(vertical=False, spacing=8)
        self.close_button = widgets.action_button(tr("Close"), self.window.performClose_)
        self.save_button = widgets.action_button(tr("Save JSON…"), self.save, style="primary")
        for button in (self.close_button, self.save_button):
            row.addArrangedSubview_(button.view)
        widgets.add(body, row, full_width=False)
        content = self.window.contentView()
        content.addSubview_(body)
        widgets.pin(body, content, (20, 20, 20, 20))
        self._refresh()
        return self

    def windowWillClose_(self, _notification):
        self._snapshot.clear()
        self.text.setString_("")

    @objc.python_method
    def preview_text(self):
        payload = copy.deepcopy(self._snapshot)
        if not self.include.value:
            payload.pop("diagnostics", None)
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    @objc.python_method
    def _show_json(self, visible):
        self.scroll.setHidden_(not visible)

    @objc.python_method
    def _refresh(self):
        events = self._snapshot.get("diagnostics", {}).get("events", ())
        self.summary.set(tr("Connection events: {count}").format(count=len(events))
                         if self.include.value else tr("Diagnostics: not included"))
        self.text.setString_(self.preview_text())
        self.status.set(tr("Attach the saved JSON file to your feedback if you choose."))

    @objc.python_method
    def save(self):
        path = self.choose_path()
        if not path:
            return
        ok = self.write(path, self.preview_text().encode("utf-8"))
        self.status.set(tr("Report saved. Nothing has been sent.") if ok else tr(SAVE_FAILED))

    @objc.python_method
    def show(self):
        self.window.center()
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
