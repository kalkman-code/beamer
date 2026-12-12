"""Verified proposal row inventory and descriptions for native choice buttons."""

REPLACEMENTS = [
    ["Navigation · hidden","Settings page","Mac + Windows","mac_app/kvm_bridge_app.py:1492; win_app/kvm_bridge_win.py:1292","Design","The source keeps this picker hidden; retain the visible sidebar.","Use sidebar buttons",["Crossing","Features","Design"]],
    ["Readiness · Groups","Group","Mac + Windows","mac_app/group_controls.py:23; win_app/group_controls.py:31","Choose a group","Choose the group to manage from Readiness.","Choose group"],
    ["Readiness · Groups","New or existing member","Mac + Windows","mac_app/group_controls.py:24; win_app/group_controls.py:31","Choose a machine","Choose a computer to enrol or remove from this group.","Choose member"],
    ["Readiness · Groups","Receiving desktop","Mac + Windows","mac_app/group_controls.py:25; win_app/group_controls.py:31","Choose a desktop","Choose which desktop this member may drive.","Choose desktop"],
    ["Crossing","Wrap-round display","Mac + Windows","mac_app/kvm_bridge_app.py:2882; win_app/kvm_bridge_win.py:4809","Built-in display","Wrap the pointer around this physical display.","Wrap on display",["Display 1","Display 2"]],
    ["Crossing · virtual machines","Host display","Mac + Windows","mac_app/display_peer_ui.py:52; win_app/display_peer_controls.py:46","Choose host display","Use this physical display for the virtual machine.","Choose host display",["Display 1","Display 2"]],
    ["Crossing · virtual machines","Virtual machine","Mac + Windows","mac_app/display_peer_ui.py:53; win_app/display_peer_controls.py:46","Choose virtual machine","Choose the paired virtual machine receiving input.","Choose virtual machine"],
    ["Crossing · virtual machines","Guest display","Mac + Windows","mac_app/display_peer_ui.py:54; win_app/display_peer_controls.py:46","Choose guest display","Show this display from the selected virtual machine.","Choose guest display",["Guest 1","Guest 2"]],
    ["Crossing","Layout","Mac + Windows","mac_app/kvm_bridge_app.py:6107; win_app/kvm_bridge_win.py:5536","Desk","Switch the whole desk layout; keep named layouts visible.","Choose layout",["Desk","Travel","Choose layout"]],
    ["Design","Applies to","Mac + Windows","mac_app/kvm_bridge_app.py:4734; win_app/kvm_bridge_win.py:1831","For all crossings","Set the default design or choose a specific crossing.","Apply this design to",["All crossings","Choose crossing"]],
    ["Design","Match design with","Mac + Windows","mac_app/kvm_bridge_app.py:5106; win_app/kvm_bridge_win.py:7759","Own design","Use this computer’s design, or follow another computer.","Match design with",["Own design","Choose computer"]],
    ["Features · Keyboard","Keyboard source","Mac + Windows","mac_app/kvm_bridge_app.py:5256; win_app/kvm_bridge_win.py:7228","Automatic","Receive keyboard input from here or another computer.","Keyboard comes from",["Automatic","Here","Choose computer"]],
    ["Features · Keyboard","Mouse source","Mac + Windows","mac_app/kvm_bridge_app.py:5256; win_app/kvm_bridge_win.py:7228","Automatic","Receive mouse input from here or another computer.","Mouse comes from",["Automatic","Here","Choose computer"]],
    ["Features · Keyboard","Media keys go to","Mac + Windows","mac_app/kvm_bridge_app.py:5288; win_app/kvm_bridge_win.py:7283","Follow keyboard","Send media keys to a fixed computer or follow the keyboard.","Media keys go to",["Follow keyboard","Choose computer"]],
    ["Features · Keyboard","Advanced key","Mac + Windows","mac_app/kvm_bridge_app.py:5290; win_app/kvm_bridge_win.py:7284","Play / pause","Choose the key to route separately from other keys.","Choose key"],
    ["Features · Keyboard","Send this key to","Mac + Windows","mac_app/kvm_bridge_app.py:5293; win_app/kvm_bridge_win.py:7285","Follow keyboard","Send the selected key to a fixed computer or follow the keyboard.","Send selected key to",["Follow keyboard","Choose computer"]],
    ["Features · Keyboard","From machine","Mac + Windows","mac_app/kvm_bridge_app.py:5312; win_app/kvm_bridge_win.py:7313","Choose a paired machine","Allow routed keys from this paired computer.","Choose source computer"],
    ["Features · Keyboard","Advanced key to allow","Mac + Windows","mac_app/kvm_bridge_app.py:5319; win_app/kvm_bridge_win.py:7323","Play / pause","Choose which incoming key this computer may receive.","Choose allowed key"],
    ["Transfers","Destination machine","Mac + Windows","mac_app/kvm_bridge_app.py:5475; win_app/files_view.py:173","Choose a destination","Send a copy to a paired computer or available phone.","Choose destination"],
    ["Transfers · pinned portal","Destination","Mac + Windows","mac_app/pinned_portal_settings.py:29; win_app/pinned_portal_settings.py:30","Choose a destination","Files dropped on this portal go to the selected computer.","Choose destination"],
    ["Transfers · pinned portal","Display","Mac + Windows","mac_app/pinned_portal_settings.py:30; win_app/pinned_portal_settings.py:31","Primary display","Place the file portal on this physical display.","Place portal on",["Display 1","Display 2"]],
    ["Transfers · pinned portal","Position","Mac + Windows","mac_app/pinned_portal_settings.py:31; win_app/pinned_portal_settings.py:32","Bottom right","Choose a side or corner for the file portal.","Choose screen position"],
    ["Features · Audio","App to share","Mac + Windows","mac_app/audio_page.py:46; win_app/audio_page.py:29","Choose an app","Share audio from this app after granting permission.","Choose audio app"],
    ["Features · Audio","Send audio to","Mac + Windows","mac_app/audio_page.py:49; win_app/audio_page.py:33","Off","Play the selected app’s audio on another computer.","Send audio to",["Off","Choose computer"]],
    ["Features · Audio","Headphones on this computer","Mac + Windows","mac_app/audio_page.py:50; win_app/audio_page.py:34","Default output","Play incoming audio through this local audio output.","Choose audio output"],
    ["Mobile · feature gated","Phone zone screen","Mac + Windows","mac_app/mobile_page.py:364; win_app/mobile_page.py:179","Primary display","Show the phone drop zone on this display; Mobile is gated off.","Place phone zone on",["Display 1","Display 2"]],
    ["Mobile · feature gated","Phone zone position","Mac + Windows","mac_app/mobile_page.py:366; win_app/mobile_page.py:180","Bottom right","Drop files at this side or corner of the screen.","Choose drop position"],
    ["Mobile · feature gated","Phone zone size","Mac + Windows","mac_app/mobile_page.py:368; win_app/mobile_page.py:181","Standard","Set how large the phone’s file drop target appears.","Drop target size",["Small","Standard","Large","Extra large"]],
    ["Design · saved designs","Saved design","Mac + Windows","mac_app/design_library.py:68; win_app/design_library.py:33","Saved design name","Choose a saved look from named previews on the same page.","Choose saved design"],
    ["Design · export","Sharing licence","Mac + Windows","mac_app/design_library.py:206; win_app/design_library.py:141","Choose a licence…","Explain the four licences; retain existing terms instead of offering a change.","Choose sharing terms"],
    ["Crossing · desktop actions","Saved desktop action","Mac + Windows","mac_app/local_actions_ui.py:89; win_app/virtual_desktop_controls.py:71","New action","Choose a saved desktop action or start a new one.","Choose action",["New action","Choose saved action"]],
    ["Crossing · desktop actions","Display","Mac + Windows","mac_app/local_actions_ui.py:91; win_app/virtual_desktop_controls.py:72","No display available","Run this desktop action on the selected display.","Action runs on",["Display 1","Display 2"]],
    ["Crossing · desktop actions","Action","Mac + Windows","mac_app/local_actions_ui.py:93; win_app/virtual_desktop_controls.py:73","Do nothing","Choose no action, desktop navigation, wrap or fullscreen escape.","Choose desktop action"],
    ["Crossing · desktop actions","Target machine","Mac + Windows","mac_app/local_actions_ui.py:116; win_app/virtual_desktop_controls.py:82","This Mac / PC","Change desktops here or on a paired computer.","Action happens on",["Here","Choose computer"]],
    ["Crossing · desktop actions","Side","Mac + Windows","mac_app/local_actions_ui.py:121; win_app/virtual_desktop_controls.py:83","Right","Activate the desktop action from this edge.","Choose screen edge",["Left","Right","Top","Bottom"]],
    ["Crossing · desktop actions","After verified last desktop","Mac + Windows","mac_app/local_actions_ui.py:118; win_app/virtual_desktop_controls.py:86","Stay on this computer","Stay here or continue to another computer; retain unavailable reasons.","At the last desktop",["Stay here","Choose continuation"]],
    ["Crossing · desktop actions","Trigger zone","Mac + Windows","mac_app/local_actions_ui.py:104; win_app/virtual_desktop_controls.py:88","Edge or part of an edge","Choose where this desktop action can start.","Activate with",["Edge","Corner","Rectangle","Shortcut"]],
    ["Crossing · desktop actions","Corner","Mac + Windows","mac_app/local_actions_ui.py:124; win_app/virtual_desktop_controls.py:92","Top right","Activate the desktop action from this corner.","Choose screen corner",["Top left","Top right","Bottom left","Bottom right"]],
    ["Crossing · desktop actions","Escape target","Mac + Windows","mac_app/local_actions_ui.py:137; win_app/virtual_desktop_controls.py:97","Normal desktop","Choose where input goes after leaving fullscreen.","Leave fullscreen for",["Normal","Previous","Next"]],
    ["Crossing · zone painter","New zone job","Mac","mac_app/kvm_bridge_app.py:2308","Hold","Paint a zone that blocks, wraps, changes desktop or crosses computers.","Choose zone action"],
    ["Crossing · zone painter","Notch display","Mac","mac_app/kvm_bridge_app.py:2315","Choose display","Set the notch action for this physical display.","Choose notch display",["Display 1","Display 2"]],
    ["Crossing · zone painter","Notch job","Mac","mac_app/kvm_bridge_app.py:2316","Off","Choose what happens when the pointer reaches the notch.","Notch action",["Off","Block","Choose computer"]],
    ["Crossing · desktop actions","Desktop number","Mac","mac_app/local_actions_ui.py:113","Desktop 1","Switch to a numbered desktop from one to sixteen.","Choose desktop number"],
    ["Crossing · desktop actions","Switch to Desktop shortcut","Mac","mac_app/local_actions_ui.py:179","Desktop 1","Choose the desktop, then record its operating system shortcut.","Choose desktop & record"],
    ["Design · custom colour","Number of colour stops","Mac","mac_app/custom_colour_editor.py:67","2","Add or remove evenly spaced colours, keeping two to eight stops.","Edit gradient stops",["Add stop","Remove stop"]],
    ["Design","Shake animation","Mac","mac_app/kvm_bridge_app.py:6338","Standard","Show this finish when a shake brings input home.","Shake finish",["Standard","Cloud dust","Firefly flick"]],
    ["App","Language","Mac","mac_app/kvm_bridge_app.py:7370","Automatic","Read Beamer in the system language or choose a language by its native name.","Choose language",["Automatic","Choose language"]],
    ["Crossing · zone painter","Display to paint","Windows","win_app/zone_painter.py:240","Choose display","Paint zones on this physical display.","Choose display",["Display 1","Display 2"]],
    ["Crossing · zone painter","New zone job","Windows","win_app/zone_painter.py:244","Hold","Choose blocking, crossing, wrap or a desktop action before painting.","Choose zone action"],
    ["Crossing · zone painter","Computer to cross to","Windows","win_app/zone_painter.py:247","Choose computer","Cross into this paired computer from the new zone.","Choose destination computer"],
    ["Crossing · zone painter","Notch crossing state","Windows","win_app/zone_painter.py:276","Off","Choose what happens at the notch of the selected display.","Notch action",["Off","Block","Choose computer"]],
    ["Crossing · zone painter","Each existing zone job","Windows","win_app/zone_painter.py:503","Current zone action","Change this painted zone’s action; repeat for each existing zone.","Change this zone’s action"],
    ["Crossing · fullscreen visits","Paired Mac","Windows","win_app/kvm_bridge_win.py:5365","Choose Mac","Visit this paired Mac in a fullscreen view.","Choose Mac to visit"],
    ["Crossing · fullscreen visits","Viewer output","Windows","win_app/kvm_bridge_win.py:5366","Primary display","Show the visiting Mac on this PC display.","Show visit on",["Display 1","Display 2"]],
    ["Crossing · fullscreen visits","Departure edge","Windows","win_app/kvm_bridge_win.py:5367","Right","Start the fullscreen visit from this edge.","Start visit from",["Left","Right","Top","Bottom"]],
    ["Crossing · fullscreen visits","Video mode","Windows","win_app/kvm_bridge_win.py:5368","HEVC · 60 fps","Choose smoother HEVC or wider H.264 compatibility.","Video mode",["HEVC · 60 fps","H.264 · 30 fps"]],
    ["Features · Beam","Dedicated trigger","Mac + Windows","mac_app/beam_ui.py:90; win_app/beam_page.py:333","F13","Hold F13–F24 or a supported mouse button while drawing.","Choose Beam trigger"],
    ["Features · Beam","Action set","Mac + Windows","mac_app/beam_ui.py:55; win_app/beam_page.py:370","Choose a set","Choose the destination-owned action collection to edit.","Choose action set"],
    ["Features · Beam","Gesture shape","Mac + Windows","mac_app/beam_ui.py:115; win_app/beam_page.py:448","Circle","Assign one of ten gestures to this action.","Choose gesture"],
    ["Features · Beam import","Gesture","Mac + Windows","mac_app/beam_ui.py:622; win_app/beam_page.py:1159","Circle","Assign a gesture to this imported draft; keep it disabled until reviewed.","Choose draft gesture"],
    ["Features · Beam binding","Computer","Mac + Windows","mac_app/beam_ui.py:543; win_app/beam_page.py:859","This computer","Bind this reusable slot to a specific permitted computer.","Choose bound computer"],
    ["Features · Beam binding","Display","Mac + Windows","mac_app/beam_ui.py:555; win_app/beam_page.py:879","Choose display","Bind this reusable slot to a physical display; identify it first.","Identify & choose display"],
    ["Features · Beam draft","Actions and drafts","Mac","mac_app/beam_ui.py:60","New action","Choose an existing action or a disabled draft.","Choose action or draft",["New action","Choose action"]],
    ["Features · Beam draft","Selected step","Mac","mac_app/beam_ui.py:118","Main sequence","Select the step directly in the visible flow outline.","Select step in outline"],
    ["Features · Beam draft","Add step to","Mac","mac_app/beam_ui.py:122","Main sequence","Add the next step at this position in the outline.","Add step here"],
    ["Features · Beam draft","New step type","Mac","mac_app/beam_ui.py:123","Press key","Choose one of twelve described step types; keep unavailable actions marked.","Choose step type"],
    ["Features · Beam draft","Slot kind","Mac","mac_app/beam_ui.py:133","App","Create a reusable target for an app, computer, file or display.","New target kind",["App","Computer","File","Display"]],
    ["Features · Beam draft","Required local slot","Mac","mac_app/beam_ui.py:137","No required slots","Bind each required target using a button beside its name.","Bind selected target"],
    ["Features · Beam If","Condition","Mac","mac_app/beam_ui.py:414","Computer","Choose which condition controls this branch.","Continue when",["Computer","App","Local time","Previous result"]],
    ["Features · Beam If","Previous step result","Mac","mac_app/beam_ui.py:421","Success","Run this branch after the previous step succeeds or fails.","Previous result",["Success","Failure"]],
    ["Features · Beam If","From local time","Mac","mac_app/beam_ui.py:425","09:00","Start this time window; use a time field instead of 1,440 choices.","Set start time"],
    ["Features · Beam If","Until local time","Mac","mac_app/beam_ui.py:425","17:00","End this time window; state when it crosses midnight.","Set end time"],
    ["Features · Beam Wait","Wait mode","Mac","mac_app/beam_ui.py:431","For a duration","Pause for a set duration or until a condition is met.","Pause for",["A duration","Until a condition"]],
    ["Features · Beam Wait","Condition","Mac","mac_app/beam_ui.py:435","Computer","Resume when a computer, app or local time condition is met.","Resume when",["Computer","App","Local time"]],
    ["Features · Beam Wait","From local time","Mac","mac_app/beam_ui.py:439","09:00","Resume inside a time window that starts at this local time.","Set window start"],
    ["Features · Beam Wait","Until local time","Mac","mac_app/beam_ui.py:439","17:00","Resume before this local time; retain the separate timeout.","Set window end"],
    ["Features · Beam If","Computer slot","Mac","mac_app/beam_ui.py:418","Computer binding","Compare against this locally bound computer; keep unbound targets visible.","Choose computer slot"],
    ["Features · Beam If","App slot","Mac","mac_app/beam_ui.py:418","App binding","Compare against this locally bound app.","Choose app slot"],
    ["Features · Beam Wait","Computer slot","Mac","mac_app/beam_ui.py:441","Computer binding","Wait for the selected computer condition; show an unbound warning.","Choose computer slot"],
    ["Features · Beam Wait","App slot","Mac","mac_app/beam_ui.py:441","App binding","Wait for the selected app condition.","Choose app slot"],
    ["Features · Beam key or chord","Expected app slot","Mac","mac_app/beam_ui.py:447","No app precondition","Send this key only when the expected app is active, or allow any app.","Expected app",["Any app","Choose app slot"]],
    ["Features · Beam click","Click position","Mac","mac_app/beam_ui.py:449","Saved pointer anchor","Use the saved pointer position or exact display coordinates.","Click at",["Saved position","Coordinates"]],
    ["Features · Beam step","App binding slot","Mac","mac_app/beam_ui.py:452","App slot","Use this local app binding; preserve unbound targets until repaired.","Choose app slot"],
    ["Features · Beam step","File binding slot","Mac","mac_app/beam_ui.py:452","File slot","Open this locally bound file.","Choose file slot"],
    ["Features · Beam step","Display binding slot","Mac","mac_app/beam_ui.py:452","Display slot","Move or click on this locally bound display.","Choose display slot"],
    ["Features · Beam step","Computer binding slot","Mac","mac_app/beam_ui.py:452","Computer slot","Switch to this bound computer; retain the unavailable status.","Choose computer slot"],
    ["Features · Beam click","Mouse button","Mac","mac_app/beam_ui.py:458","Left","Choose which mouse button performs the click.","Click with",["Left","Right","Middle"]],
    ["Features · Beam step","Beamer action","Mac","mac_app/beam_ui.py:460","Return home","Choose a built-in Beamer command.","Choose Beamer action"],
    ["Features · Beam chord","Modifiers","Mac","mac_app/beam_ui.py:465","Primary","Keep multi-key combinations; Primary follows the destination platform.","Choose modifier keys"],
    ["Features · Beam condition editor","Check","Windows","win_app/beam_page.py:43","Computer slot","Choose which condition to check.","Continue when",["Computer","App","Local time","Previous result"]],
    ["Features · Beam condition editor","Result","Windows","win_app/beam_page.py:55","Success","Continue after the previous step succeeds or fails.","Previous result",["Success","Failure"]],
    ["Features · Beam step editor","Wait","Windows","win_app/beam_page.py:166","For a duration","Pause for a duration or until a condition is met.","Pause for",["A duration","Until a condition"]],
    ["Features · Beam click editor","Button","Windows","win_app/beam_page.py:188","Left","Choose which mouse button performs the click.","Click with",["Left","Right","Middle"]],
    ["Features · Beam step editor","Action","Windows","win_app/beam_page.py:204","Return home","Choose a built-in Beamer command.","Choose Beamer action"],
    ["Features · Beam Add condition","Condition type","Windows","win_app/beam_page.py:948","Computer slot","Choose which condition controls the new branch.","Run branch when",["Computer","App","Local time","Previous result"]],
    ["Features · Beam peer grants","Paired computer","Windows","win_app/beam_page.py:1301","Choose a paired computer","Edit this computer’s permission to access the action set.","Choose computer to review"],
]


def mac_rows():
    return tuple(row for row in REPLACEMENTS if "Mac" in row[2])


def presentation(label):
    aliases = {
        "From (local time)": "From local time", "Until (local time)": "Until local time",
        "New zone job": "New zone job", "Notch job": "Notch job",
        "Colour stops": "Number of colour stops", "Choose a group": "Group",
        "Choose a machine": "New or existing member", "Choose a desktop": "Receiving desktop",
        "Expected app slot (optional)": "Expected app slot",
        "Gesture shape for imported draft": "Gesture",
    }
    label = aliases.get(label, label)
    row = next((row for row in mac_rows() if row[1].casefold() == label.casefold()), None)
    if row is not None:
        return row[5], row[6]
    return ("Choose the value for " + label.lower() + "." if label else "Choose the value to use."), (
        "Choose " + label.lower() if label else "Choose")


def parse_time(text):
    parts = text.strip().split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError("Use HH:MM, from 00:00 to 23:59.")
    hours, minutes = map(int, parts)
    if not 0 <= hours < 24 or not 0 <= minutes < 60:
        raise ValueError("Use HH:MM, from 00:00 to 23:59.")
    return hours * 60 + minutes


def is_time_choices(choices):
    return len(choices) == 1440 and choices[0][1] == "00:00" and choices[-1][1] == "23:59"
