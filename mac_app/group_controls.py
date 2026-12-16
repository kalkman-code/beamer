"""Group enrolment controls within the existing Machines module."""

import math

import AppKit
import objc

import widgets
import theme
from core import display_identity
from core.i18n import N_, tr, trn


class _ActionBarView(AppKit.NSView):
    owner = None

    def setFrameSize_(self, size):
        changed = size.width != self.bounds().size.width
        objc.super(_ActionBarView, self).setFrameSize_(size)
        if changed:
            self.setNeedsLayout_(True)

    def layout(self):
        if self.owner is not None and not self.isHiddenOrHasHiddenAncestor():
            self.owner.arrange(self.bounds().size.width)
        objc.super(_ActionBarView, self).layout()


class _ActionBar:
    """Keep action labels intact; move whole buttons to the next line when necessary."""

    def __init__(self, buttons, trailing_last=False):
        self.buttons = buttons
        self.trailing_last = trailing_last
        self.view = widgets.box(cls=_ActionBarView)
        self.view.owner = self
        self.constraints = []
        self._rows = None
        for button in buttons:
            self.view.addSubview_(button.view)
        self.arrange(640)

    def arrange(self, width):
        if width <= 0:
            return
        rows, row, occupied = [], [], 0
        for button in self.buttons:
            needed = min(240, max(64, math.ceil(button.view.attributedTitle().size().width) + 24))
            if row and occupied + 8 + needed > width:
                rows.append(row)
                row, occupied = [], 0
            row.append((button, needed))
            occupied += needed + (8 if len(row) > 1 else 0)
        if row:
            rows.append(row)
        signature = tuple(tuple(needed for _, needed in row) for row in rows)
        if signature == self._rows:
            return
        self._rows = signature
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.constraints)
        constraints, above = [], None
        for row in rows:
            previous = None
            for button, needed in row:
                view = button.view
                constraints.extend([
                    view.topAnchor().constraintEqualToAnchor_constant_(
                        above.bottomAnchor() if above is not None else self.view.topAnchor(),
                        8 if above is not None else 0),
                    view.widthAnchor().constraintEqualToConstant_(needed),
                    view.trailingAnchor().constraintLessThanOrEqualToAnchor_(self.view.trailingAnchor()),
                ])
                leading = previous.trailingAnchor() if previous is not None else self.view.leadingAnchor()
                gap = 8 if previous is not None else 0
                if self.trailing_last and button is self.buttons[-1]:
                    constraints.extend([
                        view.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(leading, gap),
                        view.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
                    ])
                else:
                    constraints.append(view.leadingAnchor().constraintEqualToAnchor_constant_(leading, gap))
                if previous is not None:
                    constraints.append(view.heightAnchor().constraintEqualToAnchor_(row[0][0].view.heightAnchor()))
                previous = view
            above = row[0][0].view
        if above is not None:
            constraints.append(self.view.bottomAnchor().constraintEqualToAnchor_(above.bottomAnchor()))
        # The previous wide row must not set the container's minimum before it can wrap.
        for constraint in constraints:
            if (constraint.secondItem() == self.view
                    and constraint.firstAttribute() == AppKit.NSLayoutAttributeTrailing):
                constraint.setPriority_(489)
        self.constraints = constraints
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


def _choice_row(caption, choice):
    row = widgets.stack(vertical=False, spacing=12)
    words = widgets.Label(tr(caption), theme.TYPE["note"], ink="ink_2", wrap=True)
    widgets.hug(words.view, AppKit.NSLayoutPriorityDefaultLow)
    widgets.squeeze(words.view, AppKit.NSLayoutPriorityDefaultLow)
    row.addArrangedSubview_(words.view)
    row.addArrangedSubview_(choice.view)
    choice.view.widthAnchor().constraintEqualToConstant_(196).setActive_(True)
    row.heightAnchor().constraintGreaterThanOrEqualToConstant_(36).setActive_(True)
    return row


class GroupControls:
    def __init__(self, runtime, hide_addresses=lambda: False, own_name=lambda: ""):
        for _ in self._build(runtime, hide_addresses, own_name):
            pass

    @classmethod
    def prepare(cls, runtime, hide_addresses, own_name):
        controls = cls.__new__(cls)
        yield from controls._build(runtime, hide_addresses, own_name)
        return controls

    def _build(self, runtime, hide_addresses, own_name):
        self.runtime = runtime
        self.hide_addresses = hide_addresses
        self.own_name = own_name
        self.view = widgets.stack(spacing=8)
        self.note = widgets.note(tr("Pair once, then join the group. Each new pair needs approval on both devices. Clipboard and files stay off."))
        widgets.add(self.view, self.note.view)
        self.disclosure = None
        self.form = widgets.stack(spacing=8)
        self.form.setDetachesHiddenViews_(True)
        widgets.add(self.view, self.form)
        name_box, self.name = widgets.field(mono=False)
        self.name.setPlaceholderString_(tr("Group name"))
        self.name.setAccessibilityLabel_(tr("New group name"))
        self.create = widgets.action_button(tr("Create group"), self._create, scale="small", single_line=True)
        self.new_group_row = widgets.stack(vertical=False, spacing=8)
        self.new_group_row.addArrangedSubview_(name_box)
        self.new_group_row.addArrangedSubview_(self.create.view)
        widgets.hug(name_box, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(name_box, AppKit.NSLayoutPriorityDefaultLow)
        widgets.add(self.form, self.new_group_row)
        yield
        self.group = widgets.MenuChoice([("", tr("Choose a group"))], on_change=lambda _: self.refresh(force=True))
        self.member = widgets.MenuChoice([("", tr("Choose a computer"))])
        self.target = widgets.MenuChoice([("", tr("Choose a desktop"))])
        for caption, choice in ((N_("Group to manage"), self.group), (N_("Member computer"), self.member), (N_("Introduce to"), self.target)):
            choice.popup.setAccessibilityLabel_(tr(caption))
            widgets.add(self.form, _choice_row(caption, choice))
            yield
        self.forward = widgets.Switch(tr("Let the member computer control the other computer"))
        self.reverse = widgets.Switch(tr("Let the other computer control the member computer"))
        self.forward.value = True
        self.reverse.value = False
        widgets.add(self.form, self.forward.view)
        widgets.add(self.form, self.reverse.view)
        self.join_note = widgets.note(tr("These directions apply to all group computers when adding a member, or to the chosen computer when introducing one."))
        widgets.add(self.form, self.join_note.view)
        yield
        self.actions = []
        for title, action, style in ((N_("Add member to group"), self._offer, "live"),
                                     (N_("Introduce to one computer"), self._introduce, "plain"),
                                     (N_("Restore group links"), self._restore, "quiet"),
                                     (N_("Remove member"), self._remove, "destructive")):
            button = widgets.action_button(tr(title), action, style=style, scale="small", single_line=True)
            self.actions.append(button)
            if action == self._restore:
                self.restore = button
            yield
        self.restore_note = widgets.note(tr("Pair again with one trusted computer. Group links return with their previous input permissions. Missing permission records stay off. Clipboard, files and crossing positions are not restored."))
        widgets.add(self.form, self.restore_note.view)
        self.confirm = widgets.action_button(tr("Confirm removal from group"), self._confirm_remove)
        widgets.add(self.form, self.confirm.view, full_width=False)
        self.confirm.view.setHidden_(True)
        self._removal = None
        self.summary = widgets.note("")
        widgets.add(self.form, self.summary.view)
        self.pending = widgets.stack(spacing=8)
        widgets.add(self.form, self.pending)
        self.action_bar = _ActionBar(self.actions, trailing_last=True)
        widgets.add(self.form, self.action_bar.view)
        self.feedback = widgets.note("")
        self.view.addArrangedSubview_(self.feedback.view)
        self._key = None
        self._pending_buttons = []
        self._pending_bars = []
        yield
        self.refresh()

    def _call(self, method, *arguments, **choices):
        try:
            self.runtime.call(method, *arguments, **choices)
            self.feedback.set(tr("Request saved. Offline computers remain pending."))
        except Exception:
            self.feedback.set(tr("Request could not be completed. Check the selected computers and try again."), ink="fault")
        self.refresh(force=True)

    def _create(self):
        name = self.name.stringValue().strip()
        if not name or len(name) > 48:
            self.feedback.set(tr("Enter a group name of 1 to 48 characters."), ink="fault")
            return
        self._call("create_group", name)

    def _offer(self):
        if not self._available(self.member.value):
            return
        self._call("join_group", self.group.value, self.member.value,
                   forward=self.forward.value, reverse=self.reverse.value)

    def _available(self, peer):
        choices = self.runtime.view().get("peers", []) if self.runtime is not None else []
        if not any(item["id"] == peer and item.get("available") is True for item in choices):
            self.feedback.set(tr("Group enrolment is unavailable on this connection. Connect the computer and update Beamer on both computers."), ink="fault")
            return False
        return True

    def _introduce(self):
        self._call("introduce", self.group.value, self.member.value, self.target.value,
                   forward=self.forward.value, reverse=self.reverse.value)

    def _restore(self):
        if self._available(self.member.value):
            self._call("restore_member", self.group.value, self.member.value)

    def _remove(self):
        if not self.group.value or not self.member.value:
            self.feedback.set(tr("Choose a group and member first."), ink="fault")
            return
        self._removal = (self.group.value, self.member.value)
        self._refresh_confirmation()
        self.confirm.view.setHidden_(False)
        self.feedback.set(tr("Offline desktops remain pending until they acknowledge the removal."))

    def _refresh_confirmation(self):
        if self._removal is None:
            return
        group, member = self._removal
        self.confirm.set_title(tr("Confirm removal of {name} from {group}").format(
            name=dict(self.member.choices).get(member, tr("Another computer")),
            group=dict(self.group.choices).get(group, tr("Group"))))

    def _confirm_remove(self):
        if self._removal is not None:
            self._call("remove", *self._removal)
        self._removal = None
        self.confirm.view.setHidden_(True)

    def refresh(self, force=False):
        view = self.runtime.view() if self.runtime is not None else {"enabled": False, "reason": tr("Groups unavailable.")}
        hide = self.hide_addresses()
        own_name = self.own_name() if hide else ""
        key = (repr(view), hide, own_name)
        if key == self._key and not force:
            return
        self._key = key
        enabled = view.get("enabled", False)
        self.form.setHidden_(not enabled)
        if self.disclosure is not None:
            self.disclosure.view.setHidden_(not enabled)
        if not enabled:
            self.note.set(tr(view.get("reason") or N_("Groups unavailable.")))
            for child in list(self.pending.arrangedSubviews()):
                self.pending.removeArrangedSubview_(child)
                child.removeFromSuperview()
            self._pending_buttons = []
            self._pending_bars = []
            widgets.add(self.pending, widgets.note(tr("No pending requests. Computer groups are shown.")).view)
            return
        self.note.set(tr("Pair once, then join the group. Each new pair needs approval on both devices. Clipboard and files stay off."))
        groups = view.get("groups", [])
        self.group.set_choices([("", tr("Choose a group"))] + [(group["id"], group["name"]) for group in groups])
        group = next((item for item in groups if item["id"] == self.group.value), {})
        members = [item for item in group.get("members", []) if item['id'] != view.get('self_id')]
        known = {item["id"]: item for item in members + view.get("peers", [])}
        labels = {ident: display_identity.present(item["name"], "", hide=hide,
                  neutral=tr("Computer {number}").format(number=index))[0]
                  for index, (ident, item) in enumerate(known.items(), 1)}
        self.member.set_choices([("", tr("Choose a computer"))] + [(ident, labels[ident] +
            (tr(" — update or unavailable") if item.get("available") is False else "")) for ident, item in known.items()])
        self.target.set_choices([("", tr("Choose a desktop"))] + [(item["id"], labels[item["id"]]) for item in members
            if item.get("platform") not in ("ios", "android")])
        self._refresh_confirmation()
        self.summary.set("\n".join(tr("{name}: {members}; {pending}").format(
            name=item["name"],
            members=trn("{count} member", "{count} members", len(item.get("members", []))).format(
                count=len(item.get("members", []))),
            pending=trn("{count} removal pending", "{count} removals pending", item.get("pending_removals", 0)).format(
                count=item.get("pending_removals", 0))) +
            (tr("; {count} group links need a paired route").format(count=item['pending_reconnections'])
             if item.get('pending_reconnections') else "") for item in groups))
        for child in list(self.pending.arrangedSubviews()):
            self.pending.removeArrangedSubview_(child)
            child.removeFromSuperview()
        self._pending_buttons = []
        self._pending_bars = []
        pending_items = view.get("pending", [])
        if not pending_items:
            widgets.add(self.pending, widgets.note(tr("No pending requests. Computer groups are shown.")).view)
        for request in pending_items:
            name, _ = display_identity.present(request.get("name", ""), "", hide=hide, neutral=tr("Another computer"))
            names = (own_name, request.get("name"), *(item["name"] for item in known.values()))
            detail = display_identity.redact(request.get("detail", ""), hide, names)
            widgets.add(self.pending, widgets.note(tr("{group} — {name}: {detail}").format(
                group=request.get("group", ""), name=name, detail=detail)).view)
            actions = ((N_("Retry this request"), "retry"), (N_("Cancel pending request"), "reject")) if request.get("kind") == "progress" else (
                (N_("Approve this request"), "approve"), (N_("Refuse this request"), "reject"))
            buttons = []
            for title, method in actions:
                button = widgets.action_button(tr(title), lambda method=method, ident=request["id"]: self._call(method, ident),
                                               scale="small", single_line=True)
                self._pending_buttons.append(button)
                buttons.append(button)
            bar = _ActionBar(buttons)
            self._pending_bars.append(bar)
            widgets.add(self.pending, bar.view)
