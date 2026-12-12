# Beamer phone layout contract

Version 1 of the shared phone layout contract. The base contract was frozen for desktop exchange on 17-10-2026. The optional `phone_layout_macros_v1` extension adds logical `primary` chords and macro tiles without changing the profile schema version. This document is normative for both native phone editors and the desktop input resolver. JSON objects may contain no fields beyond those specified here unless a field is explicitly described as extensible.

## Screen profile

The top-level object is:

```json
{
  "version": 1,
  "screen": "trackpad",
  "name": "Mac Keynote",
  "desktop_id": "a-base64-machine-id-or-null",
  "density": "full",
  "zones": {
    "strip_a": "editing",
    "surface": "trackpad",
    "base": "navigation"
  },
  "modules": {
    "editing": ["undo", "redo", "cut", "copy", "paste", "select_all"]
  },
  "edge_scrolling": true,
  "presenter_flavour": null,
  "pointer_style": null,
  "pages": []
}
```

`version` is the integer `1`. `screen` is exactly `trackpad`, `pointer` or `drawer`. `name` is a non-empty string of at most 48 Unicode code points. `desktop_id` is a pinned desktop machine id or JSON `null` for an unpinned profile. `density` is screen-specific. `zones` maps every configured zone to exactly one module id. The module value must be allowed for that zone. A zone omitted by the selected density may remain configured; visibility is decided by density and available size, not by mutating the profile. `modules` maps module ids to ordered arrays of logical action ids; arrays preserve user order and may contain only actions listed below and valid for that module. The same module id has one key list wherever used. `edge_scrolling` is trackpad-only. `presenter_flavour` is `keynote`, `powerpoint`, `google_slides`, `pdf_viewer`, or null, and is required for a Presenter mode. `pointer_style` is pointer-only and otherwise null. `pages` is drawer-only and otherwise empty.

Unknown profile fields, duplicate action ids in one list, or actions not supported by a module make the profile invalid. A logically valid action whose desktop lacks a required capability remains stored.

## Zones, modules and densities

Sizes are integer key units, the shared layout accounting unit. Densities list zones in display order. The screen's surface is structural and cannot be dropped for insufficient space.

| Screen | Zone id | Allowed module ids | Size (key units) | Drop priority (first dropped first) |
|---|---|---|---:|---:|
| trackpad | strip_a | media_volume, editing, window, browser, function_f1_f6, function_f7_f12, custom | 6 | 3 |
| trackpad | strip_b | same as strip_a | 6 | 1 |
| trackpad | surface | trackpad | 0 | never |
| trackpad | base | keyboard, modifiers_arrows, navigation, off | 6 | 2 |
| trackpad | preview | desktop_preview | 0 | 4 |
| trackpad | type_top | pointer_pad, shortcut_strip, drawer_row, presenter_pair, off | 6 | 1 |
| pointer | mode_bar | presenter, media, mouse | 0 | never |
| pointer | pad | aim_pad | 0 | never |
| pointer | keys | presenter_keys, media_keys, mouse_keys | 6 | 2 |
| pointer | dock | pointer_style, timer, off | 3 | 1 |
| drawer | grid | drawer_grid | 0 | never |

The optional trackpad `preview` zone is enabled separately in Settings; when enabled it is included in the selected density's ordered zone list. `type_top` is an optional trackpad profile zone used by Type mode, outside the standard density zone lists. Its module may be `pointer_pad`, `shortcut_strip`, `drawer_row`, `presenter_pair` or `off`; `shortcut_strip` uses the existing editing actions. Trackpad densities are `full = [strip_a, surface, base]`, `focus = [strip_a, surface]`, `pure = [surface]`, `wide = [strip_a, strip_b, surface, base]`. Pointer densities are `full = [mode_bar, pad, keys, dock]`, `focus = [mode_bar, pad, keys]`, `pure = [mode_bar, pad]`. Drawer density is `grid = [grid]`.

At a given density, first remove zones absent from that density. If their total positive key-unit size exceeds available size, hide zones in ascending drop priority until the total fits. Ties use the density's display order, later zones first. Zero-size zones do not consume the key-unit budget. The screen's required surface (`surface`, `pad` or `grid`) always remains visible.

## Logical action ids and module membership

Profiles store these logical ids, never platform-specific chords. `primary` resolves to `cmd` on macOS and `ctrl` on Windows and Linux. In custom chords (including macro chord steps), `primary` is accepted only when the paired desktop advertises `phone_layout_macros_v1`; profiles containing it are not syncable with peers lacking that capability. The `wire` column is the ordered chord: modifiers first, then the key. A single key has no modifier. `choice` means the resolver selects the app-flavour-specific key shown in the note.

| Logical action id | Valid module(s) | mac wire chord | windows wire chord | linux wire chord | Notes |
|---|---|---|---|---|---|
| previous_track | media_volume, media_keys | media_prev | media_prev | media_prev | Requires `media_keys`. |
| play_pause | media_volume, media_keys | media_play_pause | media_play_pause | media_play_pause | Requires `media_keys`. |
| next_track | media_volume, media_keys | media_next | media_next | media_next | Requires `media_keys`. |
| mute | media_volume, media_keys | volume_mute | volume_mute | volume_mute | Requires `media_keys`. |
| volume_down | media_volume, media_keys | volume_down | volume_down | volume_down | Requires `media_keys`. |
| volume_up | media_volume, media_keys | volume_up | volume_up | volume_up | Requires `media_keys`. |
| undo | editing | primary+z | primary+z | primary+z | |
| redo | editing | primary+shift+z | primary+shift+z | primary+shift+z | |
| cut | editing | primary+x | primary+x | primary+x | |
| copy | editing | primary+c | primary+c | primary+c | |
| paste | editing | primary+v | primary+v | primary+v | |
| select_all | editing | primary+a | primary+a | primary+a | |
| app_switch | window | cmd+tab | alt+tab | alt+tab | |
| close_window | window | primary+w | primary+w | primary+w | |
| minimise | window | primary+m | primary+m | primary+m | |
| show_desktop | window | ctrl+cmd+h | cmd+d | ctrl+alt+d | |
| screenshot | window | cmd+shift+3 | print_screen | print_screen | |
| lock | window | ctrl+cmd+q | cmd+l | cmd+l | `cmd` is the Windows/Super key on non-Mac platforms. |
| browser_back | browser | alt+left | alt+left | alt+left | |
| browser_forward | browser | alt+right | alt+right | alt+right | |
| browser_reload | browser | primary+r | primary+r | primary+r | |
| browser_new_tab | browser | primary+t | primary+t | primary+t | |
| browser_close_tab | browser | primary+w | primary+w | primary+w | |
| browser_address_bar | browser | primary+l | primary+l | primary+l | |
| f1 | function_f1_f6 | f1 | f1 | f1 | |
| f2 | function_f1_f6 | f2 | f2 | f2 | |
| f3 | function_f1_f6 | f3 | f3 | f3 | |
| f4 | function_f1_f6 | f4 | f4 | f4 | |
| f5 | function_f1_f6 | f5 | f5 | f5 | |
| f6 | function_f1_f6 | f6 | f6 | f6 | |
| f7 | function_f7_f12 | f7 | f7 | f7 | |
| f8 | function_f7_f12 | f8 | f8 | f8 | |
| f9 | function_f7_f12 | f9 | f9 | f9 | |
| f10 | function_f7_f12 | f10 | f10 | f10 | |
| f11 | function_f7_f12 | f11 | f11 | f11 | |
| f12 | function_f7_f12 | f12 | f12 | f12 | |
| text_input | keyboard | text message | text message | text message | Text entry; no key message. |
| modifier_shift | keyboard, modifiers_arrows | shift | shift | shift | |
| modifier_primary | keyboard, modifiers_arrows | cmd | ctrl | ctrl | |
| modifier_alt | keyboard, modifiers_arrows | alt | alt | alt | |
| esc | navigation | esc | esc | esc | |
| tab | navigation | tab | tab | tab | |
| enter | navigation | enter | enter | enter | |
| left | navigation, modifiers_arrows | left | left | left | |
| right | navigation, modifiers_arrows | right | right | right | |
| up | navigation, modifiers_arrows | up | up | up | |
| down | navigation, modifiers_arrows | down | down | down | |
| delete | navigation | delete | delete | delete | |
| custom_shortcut | custom | profile-defined chord | profile-defined chord | profile-defined chord | Chord data belongs to the custom action record. |
| presenter_next | presenter_keys | right (Google Slides: choice) | right (PowerPoint: choice) | right (Google Slides: choice) | Next is Right or Space according to the target app. |
| presenter_previous | presenter_keys | left | left | left | |
| presenter_start | presenter_keys | cmd+enter (Keynote) | f5 (PowerPoint) | ctrl+f5 (Google Slides) | PDF viewer uses configured presentation command, default f5. |
| presenter_end | presenter_keys | esc | esc | esc | |
| presenter_blank | presenter_keys | b | b | b | |
| presenter_laser | presenter_keys | l | l | l | |
| timer_start_reset | presenter_keys | none | none | none | Local phone timer action; no wire input. |
| seek_back | media_keys | left | left | left | |
| seek_forward | media_keys | right | right | right | |
| fullscreen | media_keys | f | f | f | |
| left_click | mouse_keys | left mouse button | left mouse button | left mouse button | Mouse button message, not a key name. |
| right_click | mouse_keys | right mouse button | right mouse button | right mouse button | Mouse button message, not a key name. |
| scroll_up | mouse_keys | wheel up | wheel up | wheel up | Scroll message. |
| scroll_down | mouse_keys | wheel down | wheel down | wheel down | Scroll message. |
| mouse_back | mouse_keys | browser_back | browser_back | browser_back | |
| mouse_forward | mouse_keys | browser_forward | browser_forward | browser_forward | |
| start_show | presenter_keys | cmd+enter | f5 | ctrl+f5 | Alias for presenter_start in the named presenter sets. |
| next_slide | presenter_keys | right | right | right | Google Slides accepts Space as an equivalent choice. |
| previous_slide | presenter_keys | left | left | left | |
| blank_screen | presenter_keys | b | b | b | |
| laser_on_off | presenter_keys | l | l | l | |

All six-key trackpad sets are exactly: media and volume (`previous_track`, `play_pause`, `next_track`, `mute`, `volume_down`, `volume_up`); Editing (`undo`, `redo`, `cut`, `copy`, `paste`, `select_all`); Window (`app_switch`, `close_window`, `minimise`, `show_desktop`, `screenshot`, `lock`); Browser (`browser_back`, `browser_forward`, `browser_reload`, `browser_new_tab`, `browser_close_tab`, `browser_address_bar`); Function F1-F6; Function F7-F12; and Custom, initially six empty slots. Base modules expose text input/modifiers, modifiers and arrows, Navigation (`esc`, `tab`, `enter`, arrows, `delete`), or Off. The pointer preset key sets are exactly the Presenter, Media and Mouse logical actions represented above.

`media_keys` actions require the target desktop's `media_keys` capability in its `welcome.caps`. Other key actions do not require a capability. If capability is absent, show the profile key disabled in the editor and hide it during use; do not delete or rewrite it. `welcome.accepts` is a separate boolean: when false, the phone may not send any input and all profile controls are disabled/hidden for use.

## Pointer style

```json
{"style":"red_dot","size":"medium","colour":"red","visibility":"while_held","fade_seconds":2}
```

`style` is `red_dot`, `ring`, `spotlight`, `highlighter_trail` or `crosshair`. `size` is `small`, `medium` or `large`. `colour` is `red`, `yellow`, `green`, `blue` or `white`. `visibility` is `while_held` or `always`. `fade_seconds` is a number from 0 through 30 inclusive. Unsupported `pointer_style` capability hides the controls and sends no style message; the profile value remains saved. The pointer style overlay uses the wire capability named `pointer_style`.

## Drawer pages and tiles

`pages` is an ordered array of pages, each `{"tiles":[...]}` with 1 to 8 entries. A tile is one of:

```json
{"kind":"app","name":"Browser","colour":"blue","icon":"browser","application":"Browser"}
{"kind":"shortcut","name":"Copy","colour":"blue","icon":"copy","action":"copy"}
{"kind":"text","name":"Address","colour":"green","icon":"text","text":"https://example.test"}
{"kind":"macro","name":"Paste and search","colour":"green","icon":"keyboard","steps":[{"kind":"chord","chord":{"modifiers":["primary"],"key":"v"}},{"kind":"delay","milliseconds":100},{"kind":"text","text":"Beamer"}]}
{"kind":"folder","name":"Work","colour":"yellow","icon":"folder","tiles":[...]}
```

Every tile has non-empty `name` and `colour` strings and a built-in `icon` id. App tiles have `application`, shortcut tiles have one supported logical `action`, text tiles have `text` of at most 4096 UTF-8 bytes, and macro tiles have 1–16 ordered steps. A step is exactly one of `{"kind":"chord","chord":{"modifiers":[...],"key":"..."}}`, `{"kind":"text","text":"..."}` or `{"kind":"delay","milliseconds":100}`. Macro chord modifiers use the chord rules above; each key is at most 32 UTF-8 bytes. Each delay is 0–5000 ms, total delay is at most 10000 ms, and combined macro text is at most 4096 UTF-8 bytes. A macro tile requires `phone_layout_macros_v1`; a macro profile is read-only/unsyncable when the peer lacks it. Folder tiles contain 1 to 8 non-folder tiles; nesting is invalid. The current wire protocol types app launch as this ordered sequence, with application name sent through `text` between the launcher key and Return:

| Platform | Launcher sequence |
|---|---|
| macOS | `spotlight`, application name as `text`, `enter` |
| Windows | `cmd`, application name as `text`, `enter` |
| Linux | configured launcher key, application name as `text`, `enter` |

The Linux launcher key is a desktop-local setting and is not guessed by the profile.

## Validation and layout algorithm

Reject malformed profiles and disallowed zone/module choices. Determine the density's ordered zone list, apply the optional preview setting, and calculate visible positive-size zones. Hide in ascending priority until the key-unit budget fits; preserve the structural surface. Resolve each action using the target platform and profile flavour only when generating input. Capability filtering and `welcome.accepts` affect availability, never persisted profile data. Profile editing is transactional: Done commits the draft, Cancel discards it. Changing profile, screen, density or desktop releases all held keys and buttons before the change.

## Frozen v1 details

Required profile fields are `version`, `screen`, `name`, `density`, `zones` and `modules`. Missing `desktop_id`, `edge_scrolling`, `presenter_flavour`, `pointer_style`, `custom_shortcut` and `pages` retain their documented null/empty meaning. Trackpad requires a boolean `edge_scrolling`; other screens permit absent, null or false, with false retained for the original desktop proposal's drawer example. Trackpad requires `strip_a`, `surface` and `base`; `strip_b` and `preview` are optional. Pointer requires `mode_bar`, `pad`, `keys` and `dock`; Drawer requires `grid`. Every configured key module requires its module action array, including an empty array. Non-key modules may have an empty array, never unknown actions. Presenter mode requires a named flavour. Pointer style may be configured only on Pointer, and must be present when the dock uses `pointer_style`.

The native models define optional profile `custom_shortcut` and optional Shortcut tile `chord`. Both use exactly `{"modifiers":["cmd","shift"],"key":"k"}`. `modifiers` is an ordered array containing distinct values from `primary`, `cmd`, `ctrl`, `alt`, `shift`; `key` is a non-empty string of at most 32 UTF-8 bytes. `primary` is available only with `phone_layout_macros_v1`. A tile chord is permitted only when `action` is `custom_shortcut`. An absent/null chord is an unassigned custom slot, remains stored and produces no input. The profile chord is used by its Custom module. It does not change any other logical action. Custom means one chord, not shell execution or an extensible action object. `text_input` belongs to Keyboard. Presenter aliases `start_show`, `next_slide`, `previous_slide`, `blank_screen`, `laser_on_off` belong to `presenter_keys`. Redo resolves to primary+Shift+Z on every platform; `start_show` resolves identically to `presenter_start` using the explicit flavour (Keynote: Cmd+Enter, PowerPoint: F5, Google Slides: Ctrl+F5, PDF viewer: F5).

Persisted tile colour/icon ids retain the original non-empty string rule; unknown ids are preserved. The desktop picker offers built-in colours `blue`, `green`, `yellow`, `red`, `violet`, `cyan`, `white` and icons `app`, `browser`, `copy`, `paste`, `cut`, `undo`, `redo`, `keyboard`, `text`, `folder`, `media`, `window`, `arrow`, `star`, `code`, `terminal`. No arbitrary icon URL is fetched. Profile names count Unicode code points, not bytes or UTF-16 units. A `desktop_id` is null or the canonical unpadded URL-safe Base64 encoding of a non-zero 16-byte machine id; when authorising a mutation, it must also identify an existing phone pairing. An unavailable existing pin is retained read-only until reassigned explicitly.

## Sync envelope and collection

The optional wire-v6 capability is `phone_layout_v1`; full message definitions are in `WIRE.md`. `phone_layout_macros_v1` is an optional companion capability. It is required when a profile contains a macro tile or a custom/macro chord using logical `primary`; otherwise such profiles are retained but not editable/syncable with that peer. Profiles are wrapped as `{"profile_id":"lowercase-uuid","revision":1,"schema":1,"profile":{...}}`. Profile ids, request ids and operation ids are lowercase canonical UUIDs. Revisions and collection revisions are integers in 1 through 9007199254740991; booleans are not integers. `base_revision:0` creates a profile only. No envelope fields appear inside a profile.

The `defaults` array contains exactly `{screen,desktop_id,profile_id}` records, unique per `(screen,desktop_id)` scope. Every reference must identify a profile with that same screen and pin. Manual session selection wins until desktop change; then choose its pinned default, then its unpinned default, then the first matching profile in manifest order. Deletion of a final screen profile is forbidden. A deleted default requires a replacement of the same scope. New/duplicate profile ids are newly generated UUIDs. Defaults and profile writes are one transaction only when `make_default:{screen,desktop_id}` and `base_collection_revision` accompany the put.

The synced limits are 64 profiles, 16 ordered pages per Drawer, eight tiles per page, eight non-folder children per folder, 48 KiB of UTF-8 compact JSON per profile, and 64 KiB for the complete message including its wrapper. Text is limited to 4096 UTF-8 bytes. Empty pages/folders are allowed in an authoring draft, but fail Apply with a structured path. Existing larger phone data is preserved with `syncable:false`; limits do not migrate or truncate it. Manifest pages contain at most 64 summaries and use an opaque cursor of at most 128 characters bound to the collection revision. A changed snapshot discards the incomplete manifest.

Each desktop profile state has separate confirmed, draft, queued and pending values. Apply freezes the entire payload and operation id. An unsent queued write may be coalesced or cancelled; a sent pending write is immutable and retried with the identical id and payload. Five seconds without a receipt means Delivery unconfirmed. A receipt clears only its matching pending operation and cannot clear a newer draft. Conflict retains the submitted payload and newer draft, and requires a fetch before review/replacement. An earlier/out-of-order collection notice never rolls back the cache. Permission revocation or unpairing removes queue/pending delivery and marks cached resources unavailable. Persist local changes atomically before sending. Phone receipts are persisted atomically with changes, retained for the last 256 operations per authorised desktop for seven days; an identical id with a different payload is `invalid_operation`.

`tools/phone_layout_vectors.json` contains language-neutral cases. `rule:profile_valid` accepts the whole `input` profile and returns a boolean. `rule:resolve_key` returns `{modifiers,key}` or null. `tools/phone_layout_sync_vectors.json` contains wire validation cases and durable-state scenarios for idempotence, concurrency, revocation and expiry. The structural JSON schema is `tools/phone_layout_schema.json`; the rules above additionally require semantic validation. Unknown schema/actions are retained as whole read-only resources; never filter them into a writable partial profile. Safe error paths and reasons must not contain text-tile bodies.
