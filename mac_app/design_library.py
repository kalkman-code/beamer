"""AppKit sheets for the entirely offline design library."""

import AppKit
import objc

from core import design_presets as presets
from core import alpha as core_alpha
from core.i18n import N_, tr
from core.design_library_flow import NOTICE, FOLLOW_NOTICE
import previews
import widgets


class _DocumentView(AppKit.NSView):
    def isFlipped(self):
        return True


class _LibraryBody(AppKit.NSStackView):
    owner_ref = None

    def cancelOperation_(self, _sender):
        owner = self.owner_ref() if self.owner_ref is not None else None
        if owner is not None:
            owner.close()


class _LibraryWindow(AppKit.NSWindow):
    def performClose_(self, _sender):
        self.owner.close()

    def cancelOperation_(self, _sender):
        self.owner.close()

    def performKeyEquivalent_(self, event):
        if ((event.charactersIgnoringModifiers() or "").lower() == "w"
                and event.modifierFlags() & AppKit.NSEventModifierFlagCommand):
            self.owner.close()
            return True
        return objc.super(_LibraryWindow, self).performKeyEquivalent_(event)


class LibrarySheet(AppKit.NSObject):
    def initWithHost_flow_capability_(self, host, flow, capability):
        return self.initWithHost_flow_capability_embedded_(host, flow, capability, False)

    def initWithHost_flow_capability_embedded_(self, host, flow, capability, embedded):
        self = objc.super(LibrarySheet, self).init()
        if self is None:
            return None
        self.host, self.flow, self.entry = host, flow, None
        self.embedded = embedded
        self.body = widgets._autolayout(_LibraryBody.alloc().init())
        self.body.owner_ref = objc.WeakRef(self)
        self.body.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.body.setSpacing_(12)
        self.body.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.body.setDistribution_(AppKit.NSStackViewDistributionFill)
        if embedded:
            self.window = host.window
        else:
            self.window = _LibraryWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (580, 720)), AppKit.NSWindowStyleMaskTitled,
                AppKit.NSBackingStoreBuffered, False)
            self.window.setTitle_(core_alpha.titled(tr("Saved designs")))
            self.window.owner = self
            self.window.setReleasedWhenClosed_(False)
            self.window.setAutorecalculatesKeyViewLoop_(True)
            self.body.setEdgeInsets_(AppKit.NSEdgeInsetsMake(20, 20, 20, 20))
            scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (580, 720)))
            scroll.setHasVerticalScroller_(True)
            scroll.setHasHorizontalScroller_(False)
            scroll.setDrawsBackground_(False)
            document = _DocumentView.alloc().init()
            document.setTranslatesAutoresizingMaskIntoConstraints_(False)
            document.addSubview_(self.body)
            scroll.setDocumentView_(document)
            self.window.setContentView_(scroll)
            AppKit.NSLayoutConstraint.activateConstraints_([
                document.leadingAnchor().constraintEqualToAnchor_(scroll.contentView().leadingAnchor()),
                document.widthAnchor().constraintEqualToAnchor_(scroll.contentView().widthAnchor()),
                self.body.leadingAnchor().constraintEqualToAnchor_(document.leadingAnchor()),
                self.body.trailingAnchor().constraintEqualToAnchor_(document.trailingAnchor()),
                self.body.topAnchor().constraintEqualToAnchor_(document.topAnchor()),
                self.body.bottomAnchor().constraintEqualToAnchor_(document.bottomAnchor()),
            ])
        widgets.add(self.body, widgets.note(tr(NOTICE)).view)
        widgets.add(self.body, widgets.note(capability).view)
        self.follow_note = widgets.note(tr(FOLLOW_NOTICE) if flow.locked() else tr("Saved on this computer · available offline"))
        widgets.add(self.body, self.follow_note.view)
        self.choice = widgets.choice_state()
        self.choice.setTarget_(self)
        self.choice.setAction_("select:")
        self.choice.setAccessibilityLabel_(tr("Saved design"))
        widgets.add(self.body, widgets.themed_popup(self.choice))
        if not embedded:
            self.window.setInitialFirstResponder_(self.choice)
        self.metadata = widgets.note()
        self.details = widgets.note()
        self.error = widgets.note()
        for label in (self.metadata, self.details, self.error):
            widgets.add(self.body, label.view)
        self.preview_host = widgets.stack(spacing=8)
        widgets.add(self.body, self.preview_host)
        self.buttons = {}
        self.button_rows = []
        captions = {
            "Save current": N_("Save current design…"),
            "Undo": N_("Undo last design application"),
            "Import": N_("Import design…"),
            "Export": N_("Export design…"),
            "Remove": N_("Remove saved design…"),
        }
        for actions in ((N_("Save current"), N_("Import"), N_("Rename")),
                        (N_("Apply"), N_("Undo")),
                        (N_("Export"), N_("Remove"), N_("Close"))):
            row = widgets._autolayout(widgets.ResponsiveRow.alloc().init())
            row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
            row.setSpacing_(8)
            row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
            row.setDistribution_(AppKit.NSStackViewDistributionFill)
            for action in actions:
                button = widgets.Button(tr(captions.get(action, action)), self, "act:", scale="small")
                button.view.setIdentifier_(action)
                if action == "Import":
                    button.view.setToolTip_(tr("Adds a .beamerdesign file to this library. Apply it separately."))
                if action == "Export":
                    button.view.setToolTip_(tr("Choose sharing terms, then save a .beamerdesign file."))
                self.buttons[action] = button
                widgets.add(row, button.view, full_width=False)
            self.button_rows.append(row)
            widgets.add(self.body, row)
        self.refresh()
        return self

    @objc.python_method
    def show(self):
        if not self.embedded:
            self.host.window.beginSheet_completionHandler_(self.window, None)

    @objc.python_method
    def close(self):
        if self.embedded:
            responder = self.window.firstResponder() if self.window is not None else None
            inside = (isinstance(responder, AppKit.NSView)
                      and (responder == self.body or responder.isDescendantOf_(self.body)))
            self.host.design_library_host.setHidden_(True)
            if self.window is not None:
                if hasattr(self.window, "key_loop_pending"):
                    self.window.key_loop_pending = True
                trigger = getattr(self.host, "saved_designs_button", None)
                if inside and trigger is not None:
                    self.window.makeFirstResponder_(trigger.view)
            return
        if self.window.sheetParent() is not None:
            self.window.sheetParent().endSheet_(self.window)
        self.window.orderOut_(None)

    @objc.python_method
    def refresh(self, selected=None):
        if selected is None and self.entry is not None:
            selected = self.entry["id"]
        self.entries = self.flow.library.list()
        self.choice.removeAllItems()
        self.choice.addItemsWithTitles_([entry["preset"]["name"] for entry in self.entries])
        if selected:
            index = next((i for i, entry in enumerate(self.entries) if entry["id"] == selected), 0)
            self.choice.selectItemAtIndex_(index)
        self.select_(None)

    def select_(self, _sender):
        index = self.choice.indexOfSelectedItem()
        self.entry = self.entries[index] if index >= 0 else None
        for view in list(self.preview_host.arrangedSubviews()):
            self.preview_host.removeArrangedSubview_(view)
            view.removeFromSuperview()
        value = self.entry["preset"] if self.entry else None
        self.metadata.set(tr("{name}\nCreator: {author}\nLicence: {licence}").format(
            name=value['name'], author=value.get('author', tr("Not supplied")),
            licence=value.get('licence', tr("Private use · no redistribution permission")))
            if value else tr("No saved designs. Save your current choices or import a .beamerdesign file."))
        self.details.set(self.flow.changes(value) if value else "")
        if value:
            settings = presets.settings_values(value)
            view = previews.effect_still(settings["glow_style"], lambda: settings["glow_colour"], self.host.logger,
                pace=lambda: settings["effect_pace"], effect_size=lambda: settings["effect_size"],
                effect_size_fraction=lambda: settings["effect_size_fraction"])
            view.heightAnchor().constraintEqualToConstant_(130).setActive_(True)
            view.setAccessibilityElement_(True)
            view.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
            view.setAccessibilityLabel_(tr("Still preview of selected crossing design"))
            widgets.add(self.preview_host, view)
        locked = self.flow.locked()
        self.follow_note.set(tr(FOLLOW_NOTICE) if locked else tr("Saved on this computer · available offline"))
        for name in ("Rename", "Export", "Remove"):
            self.buttons[name].set_enabled(value is not None)
        self.buttons["Apply"].set_enabled(value is not None and not locked)
        self.buttons["Undo"].set_enabled(self.flow.snapshot is not None and not locked)

    @objc.python_method
    def guard(self, callback):
        try:
            callback()
            self.error.set("")
        except (OSError, TypeError, ValueError) as error:
            message = tr(str(error))
            self.error.set(message, ink="fault")
            if isinstance(self.window, AppKit.NSWindow) and self.window.isKeyWindow():
                AppKit.NSAccessibilityPostNotificationWithUserInfo(
                    self.window, AppKit.NSAccessibilityAnnouncementRequestedNotification,
                    {AppKit.NSAccessibilityAnnouncementKey: message,
                     AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityHigh})

    @objc.python_method
    def text(self, title, caption, initial, confirm, callback):
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(caption)
        field = AppKit.NSTextField.alloc().initWithFrame_(((0, 0), (330, 24)))
        field.setStringValue_(initial)
        field.setAccessibilityLabel_(caption)
        alert.setAccessoryView_(field)
        alert.addButtonWithTitle_(confirm)
        alert.addButtonWithTitle_(tr("Cancel"))
        alert.layout()
        alert.window().setInitialFirstResponder_(field)
        alert.beginSheetModalForWindow_completionHandler_(self.window,
            lambda result: self.guard(lambda: callback(field.stringValue()))
            if result == AppKit.NSAlertFirstButtonReturn else None)

    def act_(self, sender):
        self.guard(lambda: self.action(str(sender.identifier())))

    @objc.python_method
    def action(self, action):
        entry = self.entry
        if action == "Close":
            self.close()
        elif action == "Save current":
            self.text(tr("Save current design"), tr("Design name"), "", tr("Continue"), lambda name:
                self.text(tr("Save current design"), tr("Creator (optional)"), "", tr("Save design"), lambda author:
                    self.refresh(self.flow.save(name, author)["id"])))
        elif action == "Rename" and entry:
            self.text(tr("Rename design"), tr("Design name"), entry["preset"]["name"], tr("Rename design"), lambda name:
                self.refresh(self.flow.library.rename(entry["id"], name)["id"]))
        elif action == "Import":
            panel = AppKit.NSOpenPanel.openPanel()
            panel.setCanChooseDirectories_(False)
            panel.setAllowsMultipleSelection_(False)
            panel.setResolvesAliases_(False)
            panel.setAllowedFileTypes_(["beamerdesign"])
            panel.beginSheetModalForWindow_completionHandler_(self.window, lambda result:
                self.guard(lambda: self.refresh(self.flow.library.save(presets.read_file(str(panel.URL().path())))["id"]))
                if result == AppKit.NSModalResponseOK else None)
        elif action == "Apply" and entry:
            self.flow.apply(entry["preset"])
            self.select_(None)
        elif action == "Undo":
            self.flow.undo()
            self.select_(None)
        elif action == "Remove" and entry:
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr("Remove saved design?"))
            alert.setInformativeText_(tr("This design is active. Use built-in Glow on this Mac and remove it?")
                if self.flow.is_active(entry["preset"]) else tr("Current choices stay in place."))
            alert.addButtonWithTitle_(tr("Remove saved design"))
            alert.addButtonWithTitle_(tr("Cancel"))
            def remove(result):
                if result == AppKit.NSAlertFirstButtonReturn:
                    self.guard(lambda: (self.flow.delete(entry), self.refresh()))
            alert.beginSheetModalForWindow_completionHandler_(self.window, remove)
        elif action == "Export" and entry:
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr("Sharing terms"))
            notice = tr("Keep any existing terms. If none are given, choose whether to allow others to share the file.")
            if entry["preset"]["version"] == 2:
                notice += " " + tr("This design uses independent Shortcut colours. Older Beamer builds cannot import its version 2 file.")
            alert.setInformativeText_(notice)
            choice = widgets.choice_state()
            terms = [entry["preset"]["licence"]] if "licence" in entry["preset"] else list(presets.LICENCES)
            choice.addItemsWithTitles_([tr("Choose a licence…")] + terms)
            choice.setAccessibilityLabel_(tr("Sharing licence"))
            terms_view = widgets.themed_popup(choice)
            alert.setAccessoryView_(terms_view.accessory(330))
            alert.addButtonWithTitle_(tr("Choose export location…"))
            alert.addButtonWithTitle_(tr("Cancel"))
            alert.layout()
            alert.window().setInitialFirstResponder_(choice)
            def export(result):
                if result != AppKit.NSAlertFirstButtonReturn:
                    return
                licence = str(choice.titleOfSelectedItem())
                self.guard(lambda: self.export(entry, licence))
            alert.beginSheetModalForWindow_completionHandler_(self.window, export)

    @objc.python_method
    def export(self, entry, licence):
        presets.dumps(entry["preset"], licence=licence)
        panel = AppKit.NSSavePanel.savePanel()
        panel.setNameFieldStringValue_("design.beamerdesign")
        panel.setAllowedFileTypes_(["beamerdesign"])
        panel.beginSheetModalForWindow_completionHandler_(self.window, lambda result:
            self.guard(lambda: presets.write_file(str(panel.URL().path()), entry["preset"], licence=licence))
            if result == AppKit.NSModalResponseOK else None)
