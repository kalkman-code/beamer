"""AppKit shortcut inventory, using Beamer's existing recording and settings paths."""

import copy

import AppKit
import objc

import theme
import widgets
from key_codes import KEY_NAME_TO_CODE, SPECIAL_KEY_NAMES
from core import feature_flags
from core import shortcut_customiser as shortcuts
from core.i18n import tr, N_
from settings_store import SettingsError, config_to_raw


# One shortcut is one line: its name, then its keys as a single chip that records when clicked.
ROW_HEIGHT = 40


class IconButton:
    """A borderless symbol button with Button's shape (`view`, `target`): "reset" or "more"."""

    SYMBOLS = {"reset": "arrow.counterclockwise", "more": "ellipsis"}

    def __init__(self, glyph, callback):
        self.target = widgets.callback_target(callback)
        image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(self.SYMBOLS[glyph], None)
        self.view = AppKit.NSButton.buttonWithImage_target_action_(image, self.target, "fire:")
        # buttonWithImage leaves AppKit's placeholder title "Button" behind the symbol; an icon
        # button has no title, and set_name gives it its spoken name.
        self.view.setTitle_("")
        self.view.setImagePosition_(AppKit.NSImageOnly)
        self.view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.view.setBordered_(False)
        self.view.setContentTintColor_(AppKit.NSColor.secondaryLabelColor())
        widgets.size(self.view, 24, 24)
        widgets.hug(self.view)

    def set_name(self, name):
        if str(self.view.accessibilityLabel() or "") != name:
            self.view.setAccessibilityLabel_(name)
            self.view.setToolTip_(name)


class _SearchDelegate(AppKit.NSObject):
    def controlTextDidChange_(self, _notification):
        self.owner.filter()


class Recorder(widgets.JumpKeyRecorder):
    def __init__(self, editor, entry, on_change):
        self.editor = editor
        self.entry = entry
        super().__init__(entry.value, on_change=on_change,
                         on_arm=lambda armed: editor.arming(self, armed))
        self.caps = widgets.stack(vertical=False, spacing=3)
        self.line.insertArrangedSubview_atIndex_(self.caps, 0)
        self.live = widgets.Label("", theme.TYPE["small"], ink="signal")
        self.live.view.setHidden_(True)
        self.line.insertArrangedSubview_atIndex_(self.live.view, 1)
        # A chip, not a panel: the line sits close inside the keycap face and the hint stays hidden.
        face = self.line.superview()
        self.line.removeFromSuperview()
        face.addSubview_(self.line)
        widgets.pin(self.line, face, (3, 5, 3, 5))
        self.line.setAlignment_(AppKit.NSLayoutAttributeCenterX)
        self.hint.view.setHidden_(True)
        widgets.hug(self.view)
        widgets.hug(self.line)
        self._show_title()

    def _show_title(self, ink=None):
        if not hasattr(self, "caps"):
            return super()._show_title(ink)
        for child in list(self.caps.arrangedSubviews()):
            self.caps.removeArrangedSubview_(child)
            child.removeFromSuperview()
        names = shortcuts.keycaps(self.value, "mac")
        for name in names:
            cap = widgets.box("well", radius=4)
            label = widgets.Label(name, theme.TYPE["small"], mono=True)
            cap.addSubview_(label.view)
            widgets.pin(label.view, cap, (1, 5, 1, 5))
            self.caps.addArrangedSubview_(cap)
        if not names:
            self.caps.addArrangedSubview_(widgets.Label(tr("Off"), theme.TYPE["small"], ink="ink_3").view)
        self.key.view.setHidden_(True)
        if hasattr(self, "live"):
            self.live.view.setHidden_(True)
        self.caps.setHidden_(False)
        self._show_hint()
        self.view.setAccessibilityLabel_(tr("Record {name}: {keys}").format(
            name=self.entry.title, keys=self.keys_text()))

    def keys_text(self, value=None):
        return " + ".join(shortcuts.keycaps(self.value if value is None else value, "mac")) or tr("Off")

    def _show_hint(self):
        self.hint.set((tr("Hold to switch") if self.editor.window.controller.cfg.trigger_style == "hold" else tr("Double-tap to switch"))
                      if self.entry.kind == "trigger" else tr("Click to record"))

    def set_value(self, value):
        self.value = value or ""
        self._show_title()

    def _clicked(self):
        if self.monitor is not None:
            self.cancel()
            return
        super()._clicked()
        self.caps.setHidden_(True)
        self.key.view.setHidden_(True)
        self.live.set(tr("Press a modifier or function key…") if self.entry.kind == "trigger"
                      else tr("Press keys…"), size=theme.TYPE["small"], ink="signal")
        self.live.view.setHidden_(False)
        self.hint.set(tr("Esc cancels"))

    def _recorded(self, event):
        if int(event.keyCode()) == 53 and not int(event.modifierFlags()) & (
                AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption |
                AppKit.NSEventModifierFlagShift | AppKit.NSEventModifierFlagCommand):
            self.cancel()
            return None
        if event.type() == AppKit.NSEventTypeKeyDown and event.isARepeat():
            return None
        if self.entry.kind == "trigger":
            name = SPECIAL_KEY_NAMES.get(int(event.keyCode()))
            if name in KEY_NAME_TO_CODE and name not in widgets.UNRECORDABLE_TRIGGERS:
                self.cancel()
                self.on_change(name)
            return None
        return super()._recorded(event)

    def _stop(self):
        super()._stop()
        if hasattr(self, "caps"):
            self._show_title()

    def cancel(self):
        if self.monitor is not None:
            self._stop()


class Editor:
    def __init__(self, window, scope='crossing', *, defer_refresh=False):
        self.window = window
        self.scope = scope
        # Set by a page that wraps this editor's rows; called once a search shows or hides some.
        self.on_rows_changed = None
        self.module = widgets.Module()
        self.rows = {}
        self.groups = {}
        self._signature = None
        self._filtered_text = None
        self.module.add(widgets.note(tr("Click the keys to record. Changes apply immediately. Esc cancels recording.")).view)
        field, self.search = widgets.field(mono=False)
        self.search.setPlaceholderString_(tr("Find a shortcut"))
        self.search.setAccessibilityLabel_(tr("Find a shortcut"))
        self.search_delegate = _SearchDelegate.alloc().init()
        self.search_delegate.owner = self
        self.search.setDelegate_(self.search_delegate)
        # The page's own search finds every shortcut and drives this filter, so the field is not shown.
        self.search_field = field
        self.reset_all = widgets.action_button(tr("Reset switching shortcuts"), self.reset_scope)
        self.module.add(self.reset_all.view)
        self.status = widgets.note()
        self.status.view.setHidden_(True)
        self.module.add(self.status.view)
        self.inventory = widgets.stack(spacing=16)
        self.module.add(self.inventory)
        self.empty = widgets.note(tr("No shortcuts match. Try another name or clear the search."))
        self.empty.view.setHidden_(True)
        self.module.add(self.empty.view)
        self.desktop_note = widgets.note(tr("Desktop system shortcuts are sent to the operating system. Recording them does not change system settings. Check desktop destinations in Desktop actions before enabling an action."))
        self.module.add(self.desktop_note.view)
        if scope == 'crossing':
            from grouped_settings import destination_link
            for title, page, section in ((N_('Beamer keyboard shortcuts in App'), 'app', 'keyboard-shortcuts'),
                (N_('Check desktop destinations in Crossing'), 'crossing', 'desktop-actions/check-destinations')):
                if section.startswith('desktop-actions') and not feature_flags.BEAM_ENABLED:
                    continue
                self.module.add(destination_link(window, title, page, section).view)
        if not defer_refresh:
            self.refresh()

    def snapshot(self):
        settings = copy.deepcopy(self.window.settings_store.current())
        config = self.window.controller.cfg
        settings.update(trigger_key=config.trigger_key, trigger_style=config.trigger_style,
                        shortcut="shortcut" in config.crossing["methods"],
                        virtual_desktops=config.virtual_desktops,
                        application_shortcuts=config.application_shortcuts)
        settings.setdefault("crossing", {})["home_chord"] = config.crossing.get("home_chord", "ctrl+alt+shift+h")
        settings["crossing"]["pause_chord"] = config.crossing.get("pause_chord", "")
        return shortcuts.snapshot(settings, "mac")

    def arming(self, recorder, armed):
        if armed:
            self.cancel(except_recorder=recorder)
        row = self.rows.get(recorder.entry.key)
        if row is not None and row.get("recorder") is recorder:
            row["escape"].view.setHidden_(not armed)
            entry = row["entry"]
            row["reset"].view.setHidden_(armed or entry.value == entry.default)
        self.window._jump_arming(any(row['recorder'] is not None and row['recorder'].monitor is not None
                                     for row in self.rows.values()))

    def cancel(self, except_recorder=None):
        for row in self.rows.values():
            if row.get("recorder") is not None and row["recorder"] is not except_recorder:
                row["recorder"].cancel()

    def reset_scope(self):
        for key, row in list(self.rows.items()):
            if row.get('recorder') is not None:
                self.edit(key, reset=True)

    def destination(self, key):
        if key == 'switch':
            return ('crossing', 'shortcut', {})
        if key == 'home':
            return ('crossing', 'back', {})
        if key.startswith('application:'):
            return ('app', 'keyboard-shortcuts', {'shortcut': key})
        if key.startswith(('desktop:', 'numbered:', 'action:')) and not feature_flags.BEAM_ENABLED:
            return None
        if key.startswith(('desktop:', 'numbered:')):
            return ('crossing', 'desktop-actions/check-destinations', {'shortcut': key})
        if key.startswith('action:'):
            return ('crossing', 'desktop-actions', {'action': key[7:]})
        return None

    def refresh(self):
        for _ in self.refresh_steps():
            pass

    def refresh_steps(self):
        state = self.snapshot()
        entries = shortcuts.entries(state, "mac")
        if self.scope == 'app':
            entries = [entry for entry in entries if entry.key.startswith('application:')]
        elif self.scope == 'crossing':
            entries = [entry for entry in entries if entry.key in ('switch', 'home', 'pause') or entry.key.startswith('peer:')]
        signature = tuple((entry.key, entry.title, entry.group) for entry in entries)
        changed = signature != self._signature
        self.desktop_note.view.setHidden_(not feature_flags.BEAM_ENABLED or not any(
            entry.key.startswith(("desktop:", "numbered:", "action:")) for entry in entries))
        if changed:
            self.cancel()
            for child in list(self.inventory.arrangedSubviews()):
                self.inventory.removeArrangedSubview_(child)
                child.removeFromSuperview()
            self.rows.clear()
            self.groups.clear()
            self._signature = signature
            titled = len({entry.group for entry in entries}) > 1
            for entry in entries:
                if entry.group not in self.groups:
                    group = widgets.stack(spacing=0)
                    if titled:
                        widgets.add(group, widgets.Label(entry.group, theme.TYPE["body"], weight=600, wrap=True).view)
                    widgets.add(self.inventory, group)
                    self.groups[entry.group] = group
                yield from self._row(entry, state)
        for entry in entries:
            row = self.rows[entry.key]
            row["entry"] = entry
            if row['recorder'] is None:
                tooltip = ' + '.join(shortcuts.keycaps(entry.value, 'mac'))
                if row['link'].view.toolTip() != tooltip:
                    row['link'].view.setToolTip_(tooltip)
                    changed = True
                continue
            row["recorder"].entry = entry
            if row["recorder"].monitor is None and row["recorder"].value != entry.value:
                row["recorder"].set_value(entry.value)
                changed = True
            hidden = entry.value == entry.default or row["recorder"].monitor is not None
            if row["reset"].view.isHidden() != hidden:
                row["reset"].view.setHidden_(hidden)
                changed = True
            row["reset"].set_name(tr("Reset {name} to {keys}").format(
                name=entry.title, keys=row["recorder"].keys_text(entry.default)))
            row["more"].set_name(tr("Options for {name}").format(name=entry.title))
            # Right-click or Control-click on the chip opens the same menu as the row's More button.
            row["recorder"].view.setMenu_(self.menu_for(entry.key))
        if hasattr(self, 'style'):
            style = state.get("trigger_style", "double_tap")
            if self.style.value != style:
                self.style.value = style
                changed = True
            recorder = self.rows["switch"]["recorder"]
            hint = tr("Hold to switch") if style == "hold" else tr("Double-tap to switch")
            if recorder.monitor is None and recorder.hint.text != hint:
                recorder._show_hint()
        # A caller may change the search text and then refresh, as an exact shortcut reveal does.
        if changed or str(self.search.stringValue()) != self._filtered_text:
            self.filter()

    def _row(self, entry, state):
        row = widgets.stack(spacing=0)
        rule = widgets.hairline()
        widgets.add(row, rule)
        line = widgets.stack(vertical=False, spacing=6)
        line.heightAnchor().constraintGreaterThanOrEqualToConstant_(ROW_HEIGHT).setActive_(True)
        title = widgets.Label(entry.title, theme.TYPE["body"], wrap=True)
        widgets.squeeze(title.view)
        title.view.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultLow - 1, AppKit.NSLayoutConstraintOrientationHorizontal)
        line.addArrangedSubview_(title.view)
        widgets.add(row, line)
        destination = self.destination(entry.key) if self.scope == 'crossing' else None
        if destination is not None:
            from grouped_settings import destination_link
            page, section, context = destination
            label = {
                'switch': N_('Change switching key'),
                'home': N_('Change emergency return shortcut'),
            }.get(entry.key, N_('Change in App') if page == 'app' else N_('Change in Crossing'))
            link = destination_link(self.window, label,
                                    page, section, **context)
            line.addArrangedSubview_(link.view)
            widgets.add(self.groups[entry.group], row)
            self.rows[entry.key] = dict(view=row, rule=rule, recorder=None, link=link, entry=entry)
            yield
            return
        recorder = Recorder(self, entry, lambda value, key=entry.key: self.edit(key, value))
        escape = widgets.Label(tr("Esc cancels"), theme.TYPE["small"], ink="ink_3")
        escape.view.setHidden_(True)
        reset = IconButton("reset", lambda key=entry.key: self.edit(key, reset=True))
        reset.view.setHidden_(True)
        more = IconButton("more", lambda key=entry.key: self.show_menu(key))
        for view in (escape.view, reset.view, recorder.view, more.view):
            line.addArrangedSubview_(view)
        yield
        if entry.key == "switch":
            self.style = widgets.Segmented([("double_tap", tr("Double-tap")), ("hold", tr("Hold"))],
                on_change=lambda *_: self.edit("switch", style=self.style.value))
            self.style.value = state.get("trigger_style", "double_tap")
            self.style.view.setAccessibilityLabel_(tr("How you press the switching key"))
            widgets.add(row, self.style.view)
        note = widgets.note()
        note.view.setHidden_(True)
        widgets.add(row, note.view)
        widgets.add(self.groups[entry.group], row)
        self.rows[entry.key] = dict(view=row, rule=rule, recorder=recorder, reset=reset, more=more,
                                    escape=escape, note=note, entry=entry)
        yield

    def menu_for(self, key):
        """The row's menu: record, reset to the default, or turn the shortcut off."""
        row = self.rows[key]
        entry = row["entry"]
        menu = AppKit.NSMenu.alloc().initWithTitle_(entry.title)
        menu.setAutoenablesItems_(False)
        targets = []
        for title, callback, enabled in (
                (tr("Record new keys"), lambda: row["recorder"]._clicked(), True),
                (tr("Reset"), lambda: self.edit(key, reset=True), entry.value != entry.default),
                (tr("Disable"), lambda: self.edit(key, ""), entry.enabled)):
            target = widgets.callback_target(callback)
            item = menu.addItemWithTitle_action_keyEquivalent_(title, "fire:", "")
            item.setTarget_(target)
            item.setEnabled_(enabled)
            targets.append(target)
        # Menu items hold their targets weakly.
        row["menu_targets"] = targets
        return menu

    def show_menu(self, key):
        row = self.rows.get(key)
        if row is None or row.get("recorder") is None:
            return
        self.cancel()
        anchor = row["more"].view
        y = anchor.bounds().size.height + 4 if anchor.isFlipped() else -4
        self.menu_for(key).popUpMenuPositioningItem_atLocation_inView_(None, (0, y), anchor)

    def filter(self):
        self._filtered_text = str(self.search.stringValue())
        query = self._filtered_text.casefold().strip()
        visible_groups = set()
        for row in self.rows.values():
            entry = row["entry"]
            visible = not query or query in (entry.title + " " + entry.group + " " + " ".join(
                shortcuts.keycaps(entry.value, "mac"))).casefold()
            row["view"].setHidden_(not visible)
            if visible:
                visible_groups.add(entry.group)
            else:
                if row['recorder'] is not None:
                    row["recorder"].cancel()
        for name, group in self.groups.items():
            group.setHidden_(name not in visible_groups)
            first = True
            for row in self.rows.values():
                if row["entry"].group == name and not row["view"].isHidden():
                    row["rule"].setHidden_(first)
                    first = False
        self.empty.view.setHidden_(bool(visible_groups))
        if self.on_rows_changed is not None:
            self.on_rows_changed()

    def edit(self, key, value="", reset=False, style=None):
        self.cancel()
        if self.window._save_pending:
            self.window._apply_serial += 1
            self.window._apply_settings()
        state = self.snapshot()
        try:
            updated = dict(state, trigger_style=style) if style is not None else (
                shortcuts.reset(state, key, "mac") if reset else shortcuts.change(state, key, value, "mac"))
            candidate = next((row for row in shortcuts.entries(updated, "mac") if row.key == key), None)
            warning = shortcuts.conflict(updated, key, candidate.value, "mac") if candidate is not None else ""
            if warning:
                raise ValueError(warning)
            store = self.window.settings_store
            with store.lock:
                current = store.current()
                document = shortcuts.apply_document(current, updated, "mac")
                shared = document.get("same_set_at", 0) > current.get("same_set_at", 0)
                store.save_settings(document)
                config = store.load()
            self.window.controller.apply_settings(config)
            raw = config_to_raw(config)
            self.window._load_shared(raw)
            self.window.local_actions_editor.load(config.virtual_desktops)
            self.window._show_machines()
            # Main-menu key equivalents are the active application's shortcut dispatcher.
            from kvm_bridge_app import install_main_menu
            install_main_menu(self.window)
            if shared:
                self.window._send_same()
            self.refresh()
            self.message(key, tr("Saved."))
        except (ValueError, OSError, SettingsError) as exc:
            self.refresh()
            self.message(key, str(exc), error=True)

    def message(self, key, message, error=False):
        note = self.rows[key]["note"] if key in self.rows else self.status
        note.set(message, ink="amber" if error else "ink_2")
        note.view.setAccessibilityLabel_(message)
        # A saved shortcut shows itself: the chip holds the new keys and Reset appears. Only a
        # refusal needs words under its row.
        note.view.setHidden_(not error and note is not self.status)
