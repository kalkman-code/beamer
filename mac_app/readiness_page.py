"""Reference Grouped page. Runtime and settings actions retain their original controls."""

import AppKit

import widgets
import tokens
from core.i18n import tr, N_
from core import first_setup, settings_sync
import pages
from grouped_settings import SectionPanel, OptionRow, ChildWell, DisclosureRow, StatusPill, destination_link, register_disclosures
from row_controls import detach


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
        action = widgets.stack(False, spacing=8)
        pill = StatusPill(status)
        # Keep the pill fitted to its text when hiding Grant changes the action group's width.
        widgets.hug(status.view, AppKit.NSLayoutPriorityDefaultHigh)
        action.addArrangedSubview_(pill.view)
        detach(button.view)
        action.addArrangedSubview_(button.view)
        row = permissions.add(OptionRow(name, action, description))
        row.status_pill = pill
        if key == "system_audio":
            control.system_audio_already_on_button = widgets.action_button(
                tr("Already on in System Settings"),
                lambda: control.markSystemAudioAlreadyOn_(None),
                style="quiet",
            )
            control.system_audio_already_on_button.view.setHidden_(True)
            row.add(control.system_audio_already_on_button.view)
        permission_rows[key] = (row, button, status)
    control.readiness_permission_rows = permission_rows
    yield
    capture_actions = widgets.stack(vertical=False, spacing=8)
    detach(control.relaunch_button.view)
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
    from setup_card import STALE_SYSTEM_AUDIO_DESCRIPTION, permission_title
    setup = control.setup_card.current
    setup_key = setup.key if setup is not None else None
    audio_available = control._audio_permissions_available()
    already_on = getattr(control, "system_audio_already_on_button", None)
    for key, (row, button, status) in control.readiness_permission_rows.items():
        stale = False
        if key in ("system_audio", "microphone"):
            if not audio_available:
                button.view.setHidden_(True)
                row.view.setHidden_(True)
                if key == "system_audio" and already_on is not None:
                    already_on.view.setHidden_(True)
                continue
            state = control._audio_permission_state(key)
            denied = state == "denied"
            if key == "system_audio":
                if state == "ready":
                    control.setup_flow.record.mark_granted("system_audio")
                stale = control.setup_flow.record.is_stale("system_audio", granted=(state == "ready"))
                row.description.set(
                    tr(STALE_SYSTEM_AUDIO_DESCRIPTION) if stale
                    else tr("Lets Beamer share this Mac's sound with a paired computer.")
                )
                if already_on is not None:
                    already_on.view.setHidden_(setup_key == key or state == "ready" or stale)
        else:
            denied = False
        button.set_title(permission_title(control.setup_flow.record, key, denied=denied, stale=stale))
        button.view.setHidden_(setup_key == key or status.text == tr("Granted"))
        row.view.setHidden_(setup_key == key)
    control.setup_again_button.view.setHidden_(setup_key is not None)
    control.readiness_setup_again_row.view.setHidden_(setup_key is not None)
