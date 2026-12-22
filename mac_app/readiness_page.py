"""Reference Grouped page. Runtime and settings actions retain their original controls."""

import math

import AppKit

import mac_permissions
import macos_compat
import theme
import widgets
import tokens
from core.i18n import tr, N_
from core import first_setup, settings_sync
import pages
from grouped_settings import SectionPanel, OptionRow, ChildWell, DisclosureRow, StatusPill, destination_link, register_disclosures
from row_controls import detach


PERMISSION_BADGE_MIN_WIDTH = 78
PERMISSION_BUTTON_MIN_WIDTH = 96
PERMISSION_COL_GAP = 10
PERMISSION_OPEN_SETTINGS_GAP = 2
PERMISSION_RESET_PROMPT = N_("macOS has an old entry for Beamer. Reset it and ask again?")
PERMISSION_RELAUNCH_NOTE = N_("Relaunch Beamer to finish")


def _permission_column_widths():
    sample = widgets.Label(
        tr("Required"), theme.TYPE["small"], ink="ink",
        tracking=theme.STATE_TRACKING, upper=True,
    )
    badge_text = 0
    for word in (tr("Required"), tr("Optional"), tr("Granted")):
        sample.set(word)
        badge_text = max(badge_text, math.ceil(sample.view.intrinsicContentSize().width))
    badge_width = max(PERMISSION_BADGE_MIN_WIDTH, badge_text + 12)
    button_text = max(
        math.ceil(widgets.text_width(label, theme.TYPE["small"], 600))
        for label in (tr("Allow…"), tr("Relaunch"))
    )
    button_width = max(PERMISSION_BUTTON_MIN_WIDTH, button_text + 24)
    return badge_width, button_width


def _effective_permission_key(control, key):
    if key == "accessibility" and macos_compat.post_event_shares_accessibility_pane():
        return getattr(control, "_accessibility_merged_key", "accessibility")
    return key


def _set_open_settings_label(button, key):
    from setup_card import permission_pane_name
    pane_label = permission_pane_name(key)
    label = tr("Open {page} settings").format(page=pane_label)
    button.view.setAccessibilityLabel_(label)
    button.view.setAccessibilityIdentifier_(f"open-settings:{key}")


def _configure_uniform_button(button, width, title):
    button.full_width = False
    button.single_line = True
    button.cap = width
    button.view.button_cap = width
    button.set_min_width(width)
    button.set_title(title)


def build(control, body):
    control.grouped_pages.add("readiness")
    header = body.arrangedSubviews()[0]
    header.setSpacing_(tokens.GROUPED["subtitle_gap"])
    body.setCustomSpacing_afterView_(tokens.GROUPED["section_gap"], header)
    access = control._access_module()
    yield
    control._readiness_legacy = [access, control._status_module()]
    yield
    control.readiness_panels = {}
    control.readiness_disclosures = []
    from setup_card import SetupCard
    control.setup_card = SetupCard(control, control.setup_flow)
    widgets.add(body, control.setup_card.view)
    body.setCustomSpacing_afterView_(tokens.GROUPED["section_gap"], control.setup_card.view)

    def section(key, title, scope):
        result = SectionPanel(tr(title), tr(scope), inset_heading=False)
        widgets.add(body, result.view)
        body.setCustomSpacing_afterView_(tokens.GROUPED["section_gap"], result.view)
        control.readiness_panels[key] = result
        return result

    from setup_card import accessibility_pane_name, post_event_description
    permissions = section("access", tr("Permissions"), tr("This Mac"))
    badge_width, button_width = _permission_column_widths()
    action_width = badge_width + PERMISSION_COL_GAP + button_width
    control.readiness_permission_grid = (badge_width, button_width, action_width)
    permission_rows = {}
    for key, name, description, status, button in (
        ("accessibility", accessibility_pane_name(),
         tr("Lets Beamer move this Mac's pointer and type on it when another computer drives."),
         control.access_status, control.access_button),
        ("post_event", tr("Control this Mac"),
         post_event_description(),
         control.post_event_status, control.post_event_button),
        ("input_monitoring", tr("Input Monitoring"),
         tr("Lets Beamer read this keyboard and trackpad, to send them to another computer."),
         control.input_status, control.input_button),
        ("system_audio", tr("System Audio Recording"),
         tr("Lets Beamer share this Mac's sound with a paired computer."),
         control.system_audio_status, control.system_audio_button),
        ("microphone", tr("Microphone"),
         tr("Lets Beamer share your microphone when you turn on Share microphone."),
         control.microphone_status, control.microphone_button),
    ):
        action = widgets.stack(False, spacing=PERMISSION_COL_GAP)
        action.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        pill = StatusPill(status, fixed_width=badge_width)
        widgets.hug(status.view, AppKit.NSLayoutPriorityDefaultHigh)
        action.addArrangedSubview_(pill.view)

        detach(button.view)
        _configure_uniform_button(button, button_width, tr("Allow…"))
        button.view.setAccessibilityLabel_(tr("Allow {name}").format(name=name))
        button_slot = widgets.box()
        widgets.size(button_slot, button_width, widgets.Button.HEIGHTS["regular"])
        button_slot.addSubview_(button.view)
        widgets.pin(button.view, button_slot)
        action.addArrangedSubview_(button_slot)
        action_width_constraint = action.widthAnchor().constraintEqualToConstant_(action_width)
        action_width_constraint.setPriority_(AppKit.NSLayoutPriorityRequired - 1)
        action_width_constraint.setActive_(True)

        row = permissions.add(OptionRow(name, action, description))
        row.view.setAccessibilityElement_(True)
        row.view.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        row.view.setAccessibilityLabel_(name)
        row.status_pill = pill
        if key == "system_audio":
            control.system_audio_already_on_button = widgets.action_button(
                tr("Already on in System Settings"),
                lambda: control.markSystemAudioAlreadyOn_(None),
                style="quiet",
            )
            control.system_audio_already_on_button.view.setHidden_(True)
            row.add(control.system_audio_already_on_button.view)
        row.permission_key = key
        row.permission_name = name
        row.default_description = description
        row.badge_slot = pill.view
        row.button_slot = button_slot

        open_link = widgets.action_button(
            tr("Open settings"),
            lambda key=key: control._open_permission_settings(key),
            style="link",
            scale="small",
            single_line=True,
            text_alignment=AppKit.NSTextAlignmentLeft,
            cap=180,
        )
        _set_open_settings_label(open_link, key)
        row.reading.setCustomSpacing_afterView_(PERMISSION_OPEN_SETTINGS_GAP, row.description.view)
        row.reading.addArrangedSubview_(open_link.view)
        row.open_settings_button = open_link

        confirm_box = widgets.box("well", "rule", radius=tokens.RADIUS["button"])
        confirm_stack = widgets.stack(spacing=8)
        confirm_label = widgets.Label(tr(PERMISSION_RESET_PROMPT), tokens.TYPE["small"], ink="ink", wrap=True)
        widgets.add(confirm_stack, confirm_label.view)
        confirm_buttons = widgets.stack(vertical=False, spacing=8)
        confirm_reset = widgets.action_button(
            tr("Reset & ask"),
            lambda key=key: control._confirm_reset_permission(_effective_permission_key(control, key)),
            style="primary",
            scale="small",
            single_line=True,
        )
        confirm_reset.view.setAccessibilityLabel_(
            tr("Reset {name} permission and ask again").format(name=name)
        )
        confirm_cancel = widgets.action_button(
            tr("Cancel"),
            lambda key=key: control._cancel_reset_permission(_effective_permission_key(control, key)),
            style="quiet",
            scale="small",
            single_line=True,
        )
        confirm_cancel.view.setAccessibilityLabel_(
            tr("Cancel resetting {name} permission").format(name=name)
        )
        confirm_buttons.addArrangedSubview_(confirm_reset.view)
        confirm_buttons.addArrangedSubview_(confirm_cancel.view)
        confirm_buttons.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        widgets.add(confirm_stack, confirm_buttons)
        confirm_box.addSubview_(confirm_stack)
        widgets.pin(confirm_stack, confirm_box, (8, 12, 8, 12))
        confirm_box.setHidden_(True)
        row.add(confirm_box)
        row.confirm_box = confirm_box
        row.confirm_label = confirm_label
        row.confirm_reset_button = confirm_reset
        row.confirm_cancel_button = confirm_cancel

        permission_rows[key] = (row, button, status)
    control.readiness_permission_rows = permission_rows
    yield
    capture_actions = widgets.stack(vertical=False, spacing=8)
    detach(control.relaunch_button.view)
    _configure_uniform_button(control.relaunch_button, button_width, tr("Relaunch"))
    control.relaunch_button.view.setAccessibilityLabel_(tr("Relaunch Beamer"))
    capture_actions.addArrangedSubview_(control.relaunch_button.view)
    capture_row = permissions.add(OptionRow(tr("Input capture"), capture_actions))
    capture_row.reading.addArrangedSubview_(control.capture_status.view)
    startup_link = destination_link(control, N_('Change startup in App'), 'app', 'startup',
                                    text_alignment=AppKit.NSTextAlignmentRight)
    permissions.add(OptionRow(tr("Startup"), startup_link.view))
    control.setup_again_note = widgets.note(tr(first_setup.NOTHING_LEFT))
    control.setup_again_note.view.setHidden_(True)

    def run_again():
        open_again = control.setup_card.run_again()
        control.setup_again_note.view.setHidden_(open_again)
        if open_again:
            control.setup_card.view.scrollRectToVisible_(control.setup_card.view.bounds())

    control.setup_again_button = widgets.action_button(tr(first_setup.RUN_AGAIN), run_again)
    again = permissions.add(OptionRow(tr(first_setup.TITLE), control.setup_again_button.view))
    again.add(control.setup_again_note.view)
    control.readiness_setup_again_row = again
    yield

    connection = section("link", tr("Setup checks"), tr("This Mac"))
    control.state_word.set(size=tokens.TYPE["option"], weight=600, ink="ink")
    status_line = widgets.stack(False, spacing=8)
    for view in (control.link_led.view, control.state_word.view):
        detach(view)
        status_line.addArrangedSubview_(view)
    status_row = connection.add(OptionRow(content=status_line))
    status_row.add(control.state_detail.view)
    status_row.add(control.wifi_hint.view)
    check_link = destination_link(control, N_('Check connection in Computers'), 'computers', 'connection',
                                 text_alignment=AppKit.NSTextAlignmentLeft)
    check_row = widgets.stack(False, spacing=0)
    check_row.addArrangedSubview_(check_link.view)
    check = connection.add(OptionRow(content=check_row))
    check.set_inset(16)
    review_link = destination_link(control, N_('Review pending requests in Computers'),
                                   'computers', 'groups/pending',
                                   text_alignment=AppKit.NSTextAlignmentLeft)
    review_row = widgets.stack(False, spacing=0)
    review_row.addArrangedSubview_(review_link.view)
    review = connection.add(OptionRow(content=review_row))
    review.set_inset(16)
    control.readiness_modules = {key: panel.panel for key, panel in control.readiness_panels.items()}
    control.page_sections["readiness"] = []
    control.page_titles["readiness"].set(size=tokens.TYPE["page_title"])
    control.setup_card.refresh()


def computer_sections(control, body):
    """Move the existing shared-desk editors; their settings paths stay unchanged."""
    panels = {}
    def section(key, title, scope):
        panel = SectionPanel(tr(title), tr(scope), inset_heading=False)
        widgets.add(body, panel.view)
        panels[key] = panel
        return panel

    groups = section("groups", tr("Groups"), tr("Shared desk"))
    group_controls = control.panel.groups
    groups.add(OptionRow(content=group_controls.view))
    detach(group_controls.form)
    control.groups_more = groups.add(DisclosureRow(tr("More"), group_controls.form))
    group_controls.disclosure = control.groups_more
    control.groups_more.view.setHidden_(group_controls.form.isHidden())
    control.groups_more.button.view.setAccessibilityLabel_(tr("More group settings"))
    groups.add(OptionRow(content=group_controls.summary.view))
    pending = groups.add(DisclosureRow(tr("Pending group requests"), group_controls.pending))
    control.computer_pending_disclosure = pending
    register_disclosures(control, 'computers', pending)
    group_controls.actions[0].set_style("neutral-primary")
    yield

    sharing = section("settings-sharing", tr("Settings sharing"), tr("Shared desk"))
    control.same_master_switch.words.view.setHidden_(True)
    master = sharing.add(OptionRow(control.same_master_switch.words.text, control.same_master_switch.view))
    master.add(control.same_count.view)
    master.add(control.same_warning)
    well = ChildWell()
    control.sharing_more = sharing.add(DisclosureRow(tr("More"), well))
    control.sharing_more.button.view.setAccessibilityLabel_(tr("More sharing settings"))
    register_disclosures(control, 'computers', control.groups_more, control.sharing_more)
    control.same_table = well.view
    control.same_well = well
    control.same_group_rows = {}
    for key in settings_sync.MASTER_GROUPS:
        dot, state = control.same_table_states[key]
        state.set(size=tokens.TYPE['child'])
        # The row fixes its control at the width it has when built, and this word is empty then:
        # "Off" broke into "O" over "ff". Its own width outranks that one (480).
        widgets.squeeze(state.view, AppKit.NSLayoutPriorityDefaultHigh)
        state_cell = widgets.stack(False, spacing=5)
        detach(dot)
        detach(state.view)
        state_cell.addArrangedSubview_(dot)
        state_cell.addArrangedSubview_(state.view)
        row = well.add(OptionRow(tr(settings_sync.MASTER_LABELS[key]), state_cell,
                                 tr(settings_sync.MASTER_DETAILS[key]), child=True))
        homes = {'crossing': ('crossing', 'back'), 'shortcut': ('crossing', 'shortcut'),
                 'design': ('design', 'sharing'), 'names': ('computers', 'name'),
                 'ways': ('crossing', 'map/sharing')}
        page_name = next(name for page, name, _icon, _purpose in pages.PAGES if page == homes[key][0])
        link = destination_link(control, tr('Change in {page}').format(page=tr(page_name)), *homes[key])
        row.add(link.view)
        row.home_link = link
        control.same_group_rows[key] = row
        yield
    for view in (control.same_old_note.view, control.same_revert.view, control.same_note.view):
        sharing.add(OptionRow(content=view))
    return panels


def refresh(control):
    control.setup_card.refresh()
    for panel in control.readiness_panels.values():
        panel.refresh()


def refresh_computers(control):
    summary = control.panel.groups.summary.text
    control.panel.groups.summary.view.setHidden_(control.panel.groups.form.isHidden() or not summary)
    for disclosure in (getattr(control, 'computer_pending_disclosure', None),):
        if disclosure is None:
            continue
        disclosure.button.set_title(tr("Pending group requests"))
        pending = control.panel.groups.pending
        available = (not control.panel.groups.form.isHidden()
                     and any(not view.isHidden() for view in pending.arrangedSubviews()))
        disclosure.view.setHidden_(not available)
    for panel in getattr(control, 'computer_settings_panels', {}).values():
        panel.refresh()


def refresh_actions(control):
    from setup_card import STALE_SYSTEM_AUDIO_DESCRIPTION, accessibility_pane_name
    setup = control.setup_card.current
    setup_key = setup.key if setup is not None else None
    audio_available = control._audio_permissions_available()
    confirm_key = getattr(control, "_permission_confirm_key", None)
    already_on = getattr(control, "system_audio_already_on_button", None)
    merged_post_event = macos_compat.post_event_shares_accessibility_pane()
    if not merged_post_event:
        control._accessibility_merged_key = "accessibility"
    for key, (row, button, status) in control.readiness_permission_rows.items():
        if key == "post_event" and merged_post_event:
            post_state = control._permission_state("post_event")
            status.set(
                tr("Granted")
                if post_state in (mac_permissions.GRANTED, mac_permissions.GRANTED_NEEDS_RELAUNCH)
                else tr("Required"),
                ink="ink",
            )
            button.view.setHidden_(True)
            row.confirm_box.setHidden_(True)
            row.view.setHidden_(True)
            continue
        if key in ("system_audio", "microphone") and not audio_available:
            button.view.setHidden_(True)
            row.confirm_box.setHidden_(True)
            row.view.setHidden_(True)
            if key == "system_audio" and already_on is not None:
                already_on.view.setHidden_(True)
            continue
        if key == "accessibility":
            pane_name = accessibility_pane_name()
            if row.permission_name != pane_name:
                row.permission_name = pane_name
                row.title.set(pane_name)
                row.view.setAccessibilityLabel_(pane_name)
                _set_open_settings_label(row.open_settings_button, "accessibility")
                row.confirm_reset_button.view.setAccessibilityLabel_(
                    tr("Reset {name} permission and ask again").format(name=pane_name)
                )
                row.confirm_cancel_button.view.setAccessibilityLabel_(
                    tr("Cancel resetting {name} permission").format(name=pane_name)
                )
        elif key == "post_event":
            from setup_card import post_event_description
            row.default_description = post_event_description()
            _set_open_settings_label(row.open_settings_button, "post_event")
        required = key in ("accessibility", "post_event", "input_monitoring")
        if key == "accessibility" and merged_post_event:
            active_key, state = mac_permissions.combined_accessibility_state(
                control._permission_state("accessibility"),
                control._permission_state("post_event"),
            )
            control._accessibility_merged_key = active_key
            hidden_by_setup = setup_key in ("accessibility", "post_event")
            confirm_matches = confirm_key in ("accessibility", "post_event")
        else:
            state = control._permission_state(key)
            hidden_by_setup = setup_key == key
            confirm_matches = confirm_key == key
        if state == mac_permissions.GRANTED:
            badge_text = tr("Granted")
            row.description.set(row.default_description, ink="ink_2")
            button.view.setHidden_(True)
        elif state == mac_permissions.GRANTED_NEEDS_RELAUNCH:
            badge_text = tr("Granted")
            row.description.set(tr(PERMISSION_RELAUNCH_NOTE), ink="amber")
            button.set_title(tr("Relaunch"))
            button.set_style("primary")
            button.view.setAccessibilityLabel_(
                tr("Relaunch Beamer to finish {name}").format(name=row.permission_name)
            )
            button.view.setHidden_(hidden_by_setup)
        else:
            badge_text = tr("Required") if required else tr("Optional")
            description = (tr(STALE_SYSTEM_AUDIO_DESCRIPTION)
                           if key == "system_audio" and state == mac_permissions.STALE
                           else row.default_description)
            row.description.set(description, ink="ink_2")
            button.set_title(tr("Allow…"))
            button.set_style("plain")
            button.view.setAccessibilityLabel_(tr("Allow {name}").format(name=row.permission_name))
            button.view.setHidden_(hidden_by_setup)
        status.set(badge_text, ink="ink")
        if key == "system_audio" and already_on is not None:
            already_on.view.setHidden_(hidden_by_setup or state != mac_permissions.NOT_DETERMINED)
        show_confirm = (
            confirm_matches
            and state in (mac_permissions.DENIED, mac_permissions.STALE)
            and not hidden_by_setup
        )
        if confirm_matches and state not in (mac_permissions.DENIED, mac_permissions.STALE):
            control._permission_confirm_key = None
        row.confirm_box.setHidden_(not show_confirm)
        row.view.setHidden_(hidden_by_setup)
    panel = getattr(control, "readiness_panels", {}).get("access")
    if panel is not None:
        panel.refresh()
    control.setup_again_button.view.setHidden_(setup_key is not None)
    control.readiness_setup_again_row.view.setHidden_(setup_key is not None)
