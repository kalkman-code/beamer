# The link, wire version 6

How machines running Beamer 1.5.0 and later know each other, open an encrypted link, and hand
input from one to another, exactly enough to write a second implementation. Pairing, the
exchange that gives two machines their shared token, is in [PAIRING.md](PAIRING.md); this file
says what changes in it for 1.5.0 and otherwise leans on it. What the link protects and what it
does not is in [SECURITY.md](SECURITY.md).

Version 6 replaces version 5 (1.4.1 to 1.4.3) outright. Version 5 had two machines and two roles,
a Mac and a PC; version 6 has any number of machines, each with its own identity, and a platform
is something a machine says about itself rather than what it is. There is no fallback: a
machine on version 6 refuses a version 5 peer and says which machine to update.

Beamer 1.5.0 is built to it. The last sections list where it departs from version 5 and from its
first design, what has been decided, and the questions still open.

## Terms

- **Machine.** One install of Beamer: a desktop app, or later a phone app. Each has an id.
- **Peer.** A machine this one has paired with. Each peer has its own token.
- **Link.** One TCP connection between two peers. The machine that opens it is the
  **initiator**; the one that accepts it is the **responder**. Input only ever travels from
  initiator to responder, so between two desktops that may each drive the other there are two
  links, one each way, as in version 5. A phone only ever initiates.
- **Owner.** The machine whose input a responder is injecting now. A responder has at most one
  owner at a time, or none. The owner is always the initiator of the link the input arrives on.
- **Route.** A number the owner raises each time it moves its input, so that a late request
  cannot move input that has already moved.
- **Zone.** A stretch of a machine's own screen (an edge, part of one, a corner or the notch)
  that leads to one peer.

## Encodings

- **Ids.** A machine id is 16 bytes from the operating system's secure random source, made once
  per install. Sixteen zero bytes is never an id. In JSON and in the settings file it is
  PAIRING.md's `b64` (URL-safe base64 without padding, 22 characters), with the same rule:
  decode, encode again, and refuse the text if it differs. A machine id never travels in the
  clear on a link: the preamble carries the pair's key id instead (section 2). Pairing sends
  both machines' ids in the clear, once (section 6).
- **Tokens.** A token made by pairing is the `b64` of 32 bytes: 43 characters that decode and
  encode again to themselves. That spelling proves nothing about where a token came from: 43 `A`s
  spell 32 zero bytes, and a user could have typed them. So what links is an entry made by
  pairing on 1.5.0 or later (`from_1_4` false) whose token has that spelling. A token migrated
  from 1.4.x never links, whatever its spelling, and neither does one of any other shape, a
  **typed token** (sections 1 and 2).
- **Messages** are UTF-8 JSON objects of the shape `{"type": <string>, "data": <object>}`, with
  no byte order mark. Unknown types are ignored, and so are unknown keys inside `data`.
- **Not a message.** A frame's plaintext that is not UTF-8, not JSON, or JSON whose top level is
  not an object (`[]`, `"x"`, `1`) is not a message at all. It ends the link once the handshake
  is done (section 2, frames); as the first frame it is answered `invalid_hello` (section 2,
  step 7). Nothing below applies to it.
- **Malformed messages.** A message is malformed when it has no string `type` or no object
  `data`, holds `NaN` or an infinity, or has a known field whose value is outside what this
  document allows; section 10's shared values are the one exception, each left out on its own.
  A field that does not belong to a message, or to that kind of the message, is ignored like an
  unknown one. A sender never repeats a key; a receiver may refuse a message that does, or keep
  the last value (Swift's decoders keep the last, Android's `org.json` refuses), and neither may
  matter to what a correct sender sends. A malformed message is ignored as a whole, with three
  exceptions: a malformed first frame and a malformed `ack` end the link, and a malformed `focus`
  naming the receiver is answered with `refuse` (section 5). A receiver whose JSON parser
  refuses outright a text that breaks one of the rules above the parser cannot see past (a byte
  order mark, `NaN`, a lone surrogate) may end the link instead of ignoring the message; a
  correct sender never sends one, and the vectors record what the desktops do, which is to
  ignore it.
- **Numbers.** "Integer" means a JSON number with no fraction or exponent (`1`, never `1.0` or
  `1e0`), and never `true` or `false`. A parser that turns JSON into a platform number type must
  check the text, not the value: Swift's `JSONSerialization` gives `true` and `1.0` as numbers
  that cast to `1`. "Number" means any finite JSON number.
- **Strings.** Lengths are in Unicode code points unless a limit says bytes, and a string is
  malformed if it is not valid Unicode (a lone surrogate).
- **Names** are 1 to 48 code points, cut and checked exactly as PAIRING.md says.
- **Platforms** are `"macos"`, `"windows"`, `"linux"`, `"ios"` and `"android"`. Any other
  string of 1 to 16 characters from `a-z`, `0-9` and `_` is accepted and treated as `"linux"` for
  the key table; anything else is malformed.
- **Hex in the vectors** is bytes in wire order.

## 1. Identity and the peers list

### What each machine keeps

Each app keeps its settings in one JSON file:

| App | File |
|---|---|
| Mac | `~/Library/Application Support/Beamer/settings.json` |
| Windows | `%LOCALAPPDATA%\Beamer\settings.json` |
| Linux | `$XDG_CONFIG_HOME/Beamer/settings.json`, else `~/.config/Beamer/settings.json` |

Beside the machine's other settings, which keep the names 1.4.x gave them, it holds:

| Field | Meaning |
|---|---|
| `schema` | `6` |
| `machine_id` | this machine's id, `b64` |
| `name` | this machine's name as shown to peers; the computer's name when empty |
| `port` | the TCP port this machine accepts links on, 24820 unless the user chose another |
| `shortcut` | whether the switch shortcut is one of this machine's ways across |
| `peers` | a list of peer entries, below, at most 32 |
| `zones` | this machine's zones, section 8 |
| `layout` | this machine's remembered tiles, keyed by machine id; each tile has integer `x`, `y`, `w` and `h` canvas units |
| `layout_set_at`, `layout_by` | the last shared tile picture's independent stamp |
| `migrated_token_sha256` | lower-case hex SHA-256 of the UTF-8 of the last 1.4.x `auth_token` migrated, or `""` |

A peer entry:

| Field | Type | Meaning |
|---|---|---|
| `id` | `b64` or `""` | the peer's machine id; `""` only for the entry migrated from 1.4.x |
| `name` | string | the peer's name, from pairing, then from every `hello` or `welcome` |
| `label` | string, optional | this machine's local display name for the peer; trimmed, at most 64 code points; empty clears it |
| `platform` | string | the peer's platform, from pairing, then from every `hello` or `welcome` |
| `token` | string | the shared token from pairing, never reused for another peer |
| `host` | string | the IPv4 address to open a link to the peer at; `""` for a phone |
| `host_pinned` | boolean, optional | absent or true preserves the chosen host; false for an address pairing or an incoming link learnt, which may follow discovery |
| `port` | integer | the peer's own link port; 0 for a phone, which is never dialled |
| `hw` | string | the peer's hardware address for wake-on-LAN, `00:00:5e:00:53:01`, or `""` |
| `send` | boolean | this machine's input may go to the peer |
| `allow_drive` | boolean | the peer may drive this machine |
| `side` | string | which edge of this machine faces the peer (`left`, `right`, `top`, `bottom`), or `""` |
| `side_set_at` | integer | unix seconds of the last change to `side` at either end, 0 when never changed |
| `side_by` | `b64` or `""` | the machine that made that change; `""` only with `side_set_at` 0 |
| `paired_with` | list of `b64` | the ids the peer last said it is paired with (the `paired` message) |
| `paired_at` | integer | unix seconds of the pairing, 0 for a migrated entry |
| `linked` | boolean | a version 6 link with this peer has authenticated at least once |
| `from_1_4` | boolean | this entry was migrated from a 1.4.x pairing, and never links |
| `way_back` | boolean, optional | what the peer last said in `arrangement`'s `way_back` (section 8): whether one of its zones leads here; absent until it says |
| `way_back_by` | `b64`, optional | what the peer last said in `arrangement`'s `way_back_by` (section 8): the machine whose zone holds the side it has for this one; absent when it named none |
| `shortcut_cycle` | boolean, local only | whether this machine is included when `shortcut_goes_to` is `ticked`; absent means ticked |
| `left_out` | boolean, local | whether this peer is left out of this machine's layout; never sent |
| `left_out_ways` | list of strings, local | the zone kinds to restore when this peer is put back; never sent |
| `dormant` | boolean, optional, local | whether conclusive link evidence says this peer no longer has the pairing; absent means false; never sent |
| `dormant_reason` | string, optional, local | `wrong_id` or `forgotten`, the evidence that set `dormant`; absent when `dormant` is false; never sent |

Rules:

- **Two entries never share an id**, and no entry has this machine's own id. Pairing refuses
  both (section 6), and a link that would make either true is refused (section 2).
- **Two entries never share a key id** (section 2: 16 bytes computed from the token, never
  stored). Pairing refuses a token whose key id is already an entry's (section 6), and the
  re-migration below skips one. With tokens from pairing a clash means the same token twice.
- **At most one entry has `id: ""`**, and it is the one with `from_1_4: true`. Zones for it
  name it by `""`.
- **An entry migrated from 1.4.x, or with a typed token,** is kept and shown, but never linked:
  it is not dialled, the responder never computes or matches its key id, and Overview asks the
  user to pair that machine again: "*name* was paired on Beamer 1.4. Pair the two again to link
  them on 1.5.0." A new pairing with that machine replaces it (section 6).
- **Removing a peer** resets a local Match design with selection to None, then deletes its entry
  and token, closes its links, and ends its ownership if it holds it (section 4). Its next link's
  key id is unknown here, so it is closed with nothing sent, and the peer says this machine closed
  the connection (section 2).
- **Turning `allow_drive` off** ends that peer's ownership at once. Turning `send` off lets go of
  that peer if this machine's input is on it, and closes the link this machine opened to it.
- **Writes are atomic**: a new file beside the old, then a rename over it.
- The machine id never changes for the life of the settings file. A new file (the user deleted
  it, or a fresh install) is a new machine, which every peer must pair with again. A file copied
  to a second computer (a restored backup, a migration assistant) makes two machines with one
  id and the same tokens: their peers see one machine whose links keep replacing each other.
  Deleting `settings.json` on the copy makes it a new machine.

### The migration from 1.4.x

1.4.x keeps its settings in `config.json` in the same folder, shaped differently on each app.
Each app migrates its own when it starts and finds no `settings.json`:

1. Read `config.json`. If it is missing or does not parse, start with defaults and no peers.
2. Make the machine id.
3. Copy every field 1.5.0 still uses under the same name, then move the pairing fields into one
   peer entry as the tables below say. When `auth_token` is empty, there is no peer entry.
4. Set `migrated_token_sha256` from `auth_token` (`""` when it is empty).
5. Write `settings.json` atomically. Never write `config.json` again.

On the Mac:

| 1.4.x field | Becomes |
|---|---|
| `host` | `peers[0].host` |
| `port` | `port`, and `peers[0].port` |
| `auth_token` | `peers[0].token` |
| `pc_name` | `peers[0].name` |
| `mac_address` (the PC's, for wake-on-LAN) | `peers[0].hw` |
| `send_to_windows` | `peers[0].send` |
| `allow_windows_to_drive` | `peers[0].allow_drive` |
| `crossing.edge` | `peers[0].side` |
| `crossing.arrangement_set_at` | `peers[0].side_set_at` |
| `crossing.methods`, `crossing.edge_parts`, `crossing.corner` | `zones`, and `shortcut` (section 8) |
| `key_map` | kept as it is: a style name, or a map (section 7) |
| — | `peers[0]`: `platform` `"windows"`, `id` `""`, `from_1_4` true, `linked` false, `paired_at` 0 |

On Windows:

| 1.4.x field | Becomes |
|---|---|
| `mac_host` | `peers[0].host` |
| `port` | `port`, and `peers[0].port` |
| `auth_token` | `peers[0].token` |
| `paired_with` | `peers[0].name` |
| `mac_hardware_address` | `peers[0].hw` |
| `send_to_mac` | `peers[0].send` |
| `allow_mac_to_drive` | `peers[0].allow_drive` |
| `mac_return_edge` | `peers[0].side` |
| `arrangement_set_at` | `peers[0].side_set_at` |
| `crossing_methods`, `crossing_edge_parts`, `crossing_corner` | `zones`, and `shortcut` (section 8) |
| `modifier_style` | kept as it is (section 7) |
| `host` (this PC's own address, as shown) | dropped: the pairing sheet shows the live address |
| `mac_resistance_px` | dropped: the owner sends its resistance with every `focus` |
| — | `peers[0]`: `platform` `"macos"`, `id` `""`, `from_1_4` true, `linked` false, `paired_at` 0 |

On both, `peers[0].side_by` is this machine's own id when `side_set_at` is above 0, else `""`:
two migrated ends that disagree at the same second then settle by the larger id (section 8).

Every other field (the shortcut key and style, the Design page, pointer and scroll speed, the
keys that stay, appearance, update checks, Hide addresses, Same on both machines) keeps its
1.4.x name and value. A field 1.4.x did not have takes its default.

**Idempotent.** Once `settings.json` exists, starting again changes nothing in it (unless `config.json`'s
token has changed, below), and
`config.json` is byte for byte what 1.4.x left. A start that fails before step 5 leaves no
`settings.json`; the next start migrates again with a new machine id, which no peer has learnt.

**Downgrade.** Because `config.json` is never written, installing 1.4.x again finds its own
settings as they were at the upgrade. Changes made under 1.5.0 do not go back with it. Both
machines have to go back, because a 1.4.x machine speaks version 5, which 1.5.0 refuses.

**Pairing again under 1.4.x, then upgrading again.** On every start that finds `settings.json`,
if `config.json` holds a non-empty `auth_token` whose SHA-256 differs from
`migrated_token_sha256`, that one pair is migrated again: the `from_1_4` entry is replaced (or
added, if the user had removed it, in which case it gets zones from `config.json`'s methods as the first
migration made them, and is not added at all when the list already holds 32), with `id` `""`, `linked` false and `paired_with` empty; zones
that named the replaced entry name `""`; and `migrated_token_sha256` is updated. A token that
has not changed is never migrated twice, so a peer the user removed stays removed. A token whose
key id is another entry's already is not migrated, and `migrated_token_sha256` is still updated.
A typed token is never refused by that check. Either way the migrated entry never links.

**Why a migrated pairing never links.** 1.4.x kept one `auth_token` and nothing about where it
came from: pairing wrote it, and so did the token field on the Mac's Connection page and the
PC's settings, and the name pairing saved beside it stayed when a user typed a new token. A
typed token can be weak, and its key id (section 2), seen on any link, lets someone test guesses
against it offline. The spelling cannot tell the two apart, so the migration keeps the entry to
show the user which machine it was, and the user pairs the two again. The entry keeps `id: ""`,
since 1.4.x never had ids. 1.5.0's first two betas let a migrated token of pairing's spelling
link and learn its peer's id; such an entry keeps that id and does not link either.

## 2. The link

### Who connects to whom

Every desktop listens on its `port` for links from its peers. It keeps one link open to each
peer with `send` true, a `host` and a non-zero `port`, reconnecting every two seconds while it is
down, as version 5 did for its one peer. A phone listens for nothing; it opens a link to each
desktop it is paired with while its app is open, at once when the app comes to the front and
every two seconds while a link is down.

Version 5's Mac could reach its PC through an SSH tunnel on 127.0.0.1:24822 when macOS 27's
local network rules blocked it. 1.5.0 keeps it for the one peer whose address the tunnel was set
up for; a link that arrives from a loopback address never changes a saved `host`.

### The preamble

Each side's first bytes are a preamble, in the clear:

| Offset | Bytes | Field |
|---|---|---|
| 0 | 5 | `BEAMY`, ASCII |
| 5 | 1 | the version, `0x06` |
| 6 | 8 | the nonce prefix: random, new for every link |
| 14 | 16 | the pair's key id (below) |
| 30 | 32 | the sender's ephemeral X25519 share: new for every link |

62 bytes in all, the same layout both ways. The key id is in the clear so the responder can
choose the one token to try before anything is decrypted; it belongs to the pair, not to either
machine, so the responder's preamble carries the same key id as the initiator's. Neither
machine's id is in the clear: each travels inside the first frame (`hello` and `welcome`) and is
checked there.

```
key_id = HKDF-SHA-256(ikm = the token as saved, as text, salt = b"beamer-link-v6",
                      info = b"beamer-key-id", length = 16)
```

That is the first 16 bytes of HKDF's first block. Every entry's key id is computed from its token
when it is needed and never stored. A key id is an offline test of its token, harmless for 256
random bits and fatal for a typed word, and a token's spelling cannot tell the two apart, so a
key id is only ever sent or matched for an entry this machine made by pairing on 1.5.0 or later
(section 1). Every other entry is never used for a link at all.

The ephemeral share is `X25519(secret, 9)` (RFC 7748's base point), from 32 bytes of fresh
randomness the side draws for this link alone and forgets once the link's keys are made.

### The handshake

The responder:

1. Holds at most four connections in their handshakes, and at most one from any one address
   (the source IPv4 address, whatever the port). A new connection from an address that already
   has one replaces it; a new one from another address when four are held replaces the oldest.
   An authenticated link never counts against the four. The preamble must arrive within **1 second**
   and the whole handshake within **5 seconds** of the connection being accepted. Beside the
   four slots, at most **32** connections are being dealt with before they authenticate,
   counting those in a slot, those being answered and drained (step 2) and those whose slot
   was taken by a newer one but are not yet closed; a connection past the 32 is closed at
   once, with nothing read or sent.
2. Reads 6 bytes.
   - Not `BEAMY`: a Beamer from before version 4, which opened with a cleartext frame. It
     answers with the version 5 legacy frame, a 4-byte big-endian length then the JSON
     `{"type":"welcome","data":{"version":6,"error":"version_mismatch"}}`, and closes.
   - Any version below 6: reads the 8 bytes left of a 14-byte version 4 or 5 preamble, answers
     with the **short reply** (`BEAMY`, `0x06`, 8 random bytes: 14 bytes, no id), and closes.
     A version 5 Beamer reads that as a newer peer and says so in its own words. This machine's
     status names the peer whose `host` is the connection's address, if one is.
   - A version above 6: answers with the short reply and closes.

   Wherever it answers and closes, it frees the connection's handshake slot, shuts its sending
   side, then reads and discards what the peer sends for up to one second, so the answer is
   not lost to a reset. At most **8** connections drain at once; past that one is closed as
   soon as its answer is sent, without draining. A draining connection still counts against
   the 32 of step 1.
3. Reads the other 56 bytes, and looks up the entry made by pairing (section 1) whose token has
   this key id. None: it closes, sending nothing. There is never a second try with another
   token, and no entry is looked up by anything else.
4. Draws its own ephemeral secret and share, and computes the shared secret from the
   initiator's share (below). When the result is 32 zero bytes, or the platform's X25519 refuses
   the share, it closes, sending nothing.
5. Draws its own nonce prefix, drawing again while it equals the initiator's, and sends its
   preamble, with the same key id.
6. Makes the two keys (below) and reads the first frame, whose length field must be at least
   21 and at most **4096**; a larger claim is refused before the frame is read. A frame that
   fails its tag, or whose counter is not 1, closes the link with nothing sent back.
7. Requires that frame to be a valid `hello` (below). Any first frame whose tag checks but which
   is not a valid `hello` (a plaintext that is not JSON or not an object, another `type`, a
   malformed field) is answered with `welcome` carrying only `version` 6 and
   `error: "invalid_hello"`, and the link is closed. This is the one place a plaintext that is
   not a JSON object is answered rather than ending the link at once. A paired peer with `in_use`
   set to `false` receives this same refusal after its authenticated `hello`.
8. Checks the `id` in `hello`. When it is this machine's own, or is not the entry's, it answers
   `welcome` carrying only `version` 6 and `error: "wrong_id"`, and closes. Only a holder of the
   token can read that answer, so it tells nobody else anything. Otherwise it sets `linked`, and
   saves what changed.
9. Sends `welcome`, then its announcements (section 3).
10. Closes any earlier link it accepted from the same peer id; a link this machine opened to that
    peer is a separate link and stays. If the closed link's peer was the owner, the ownership
    ends first (section 4).

The initiator:

1. Connects, with a one-second timeout. From the moment the connection is up, the whole
   handshake must finish within **5 seconds**. It dials only an entry made by pairing (section 1).
2. Draws its ephemeral secret and share and sends its preamble, with the entry's key id.
3. Reads 6 bytes.
   - Not `BEAMY`: says the peer did not answer as a Beamer, and closes.
   - A version below 6: reads the 8 bytes left, closes, and says the peer runs an older Beamer,
     naming it: "Update Beamer on *name*: it is older than this one."
   - A version above 6: closes and says this machine is the older one.
   - The connection closes or resets before a byte arrives. A responder that does not know the
     key id closes like this, and so does a version 5 responder, after reading 14 of the 62
     bytes; on Windows and Linux that close can destroy the version 5 preamble in flight. So:
     when the entry has never linked on version 6 (`linked` false), "Update Beamer on *name* to
     1.5.0; if it is up to date, pair the two again"; otherwise "*name* closed the connection: it
     may have removed this machine, or be too busy to answer". After such closes, and nothing else,
     for 60 seconds running on an entry that has linked (any other result starts the 60 seconds
     again), it says "*name* no longer has this pairing: remove *name* here
     and pair the two again", and dials that entry every 30 seconds rather than every 2 until a
     link is made or the entry changes.
   - A close after the responder's preamble does not count towards those 60 seconds: the preamble
     shows that it still has the pairing. A responder that cannot make a link just then, such as a
     Windows PC at its sign-in screen, sends its preamble and closes.
   - When every beacon heard from the saved address and port carries another name, 60 seconds of
     such closes mean that another computer has the address. The entry is not marked as removed.
   - Nothing within the handshake's 5 seconds (the initiator has no separate deadline for the
     preamble): says the peer is probably running a Beamer from before version 4.
4. Reads the other 56 bytes and checks them: the prefix must differ from its own, and the key id
   must be the one it sent. It computes the shared secret from the responder's share, which must
   not give 32 zero bytes or be refused by the platform's X25519. On any failure it closes
   without sending anything and says a different Beamer answered at that address.
5. Makes the two keys, sends `hello`, and reads the `welcome`, whose length field is also held
   to 21 to 4096. The key id matched, so the peer holds this token: a failed tag here means
   something on the path altered the link ("*name* could not be authenticated"), and a closed
   connection says what a close in step 3 says, by `linked`. That close came after the peer's
   preamble, which only a machine that has the key id sends, so it is another result for step 3's
   60 seconds. A machine that cannot take input now, such as a Windows PC on its lock screen or a
   permission prompt, answers a known key id with its preamble and closes.
6. Requires a valid `welcome`. One with `error: "invalid_hello"` means this app sent something
   the peer could not read; it says so and closes. An entry already `linked` takes it as a closed
   connection instead, because a peer with `in_use` false sends the same answer. One with `error: "wrong_id"` means the peer
   holds this pair's token under another machine's id: it closes, stops dialling that entry until
   its settings change or the app starts again, and says "*name* has this pairing under another
   machine: remove it on both and pair again." Any other `error` is a `welcome` that is not
   valid.
7. Checks the `id` in `welcome`: not this machine's own, and the entry's. On a failure it
   closes, sending nothing more, and says a different Beamer answered at that address. Otherwise
   it sets `linked`.
8. Sends its announcements.

The initiator sends `hello`, and its own id in it, before it has seen the responder's id. Both
are sealed under keys only a holder of the token can make, so only the paired machine, or one
that has its token, ever reads either id.

### The keys

```
shared         = X25519(this side's ephemeral secret, the other side's ephemeral share)
key(direction) = HKDF-SHA-256(ikm  = the token as saved, as text || shared,
                              salt = b"beamer-link-v6",
                              info = b"beamer-frames" || 0x06 || key_id || prefix_I || prefix_R
                                     || share_I || share_R || direction,
                              length = 32)
direction = 0x01 for frames the initiator seals, 0x02 for frames the responder seals
```

- `prefix_I` and `share_I` are the initiator's, `prefix_R` and `share_R` the responder's: the
  order is fixed by role, not by who is computing. `info` is always 111 bytes: 13 of label, the
  version byte, 16 of key id, 8 and 8 of prefix, 32 and 32 of share, and the direction byte.
- `ikm` is 75 bytes for a token made by pairing: the token's 43 ASCII characters of `b64`, never
  the 32 bytes they spell, then the 32 bytes of `shared`.
- HKDF is RFC 5869, and X25519 RFC 7748 (the scalar clamped, bit 255 of the incoming share
  ignored). A `shared` of 32 zero bytes ends the handshake, and so does a platform's X25519
  that throws on a low-order share (CryptoKit, Node), exactly as PAIRING.md treats `K`. The
  check is on the output: every low-order share gives zeros, and nothing else does.
- What the keys bind: the token, the version, both prefixes and both shares in role order, and
  the direction. So a recorded link cannot be played into a new one (fresh prefixes and shares
  change the keys), frames cannot be reflected back at their sender (the direction byte), and a
  link cannot be moved to another pair (the key id and the token). The machine ids are not in
  the keys: `hello` and `welcome` carry them sealed, and a frame cannot be altered without its tag
  failing.
- **Forward secrecy.** The shared secret never leaves either side, and both ephemeral secrets are
  forgotten once the keys are made, so a token that leaks later does not open a recording of a
  link made before. It still lets its holder open new links as either machine, until the pair
  is removed.

### Frames

As version 5:

```
frame  = length (4 bytes, big-endian) || counter (4 bytes, big-endian) || ciphertext || tag (16 bytes)
length = 4 + len(plaintext) + 16, at least 21 (the ciphertext is as long as the plaintext)
nonce  = the sealing side's prefix (8 bytes) || counter (the frame's 4 counter bytes, big-endian, as sent)
AEAD   = ChaCha20-Poly1305 (RFC 8439), no associated data
```

- Each side counts its own frames from 1. A receiver refuses any counter that is not one more
  than the last it accepted. The last frame a side may send carries 2^32 - 1; a sender that needs
  another closes the link and reconnects.
- The plaintext is one message. A frame may claim at most 16 MiB, except the first each way.
- **A frame begins** when its first length byte arrives, by a monotonic clock, and must arrive
  whole within **30 seconds** of that byte, whatever its size; one still arriving after that
  ends the link. Between its bytes the link's liveness still holds (section 3).
- Only a `clipboard` (or a `file` chunk when both ends advertise `files_v2`, up to 256 KiB on the
  wire; section 11) is ever larger than 64 KiB of plaintext, and a receiver parses a large
  `clipboard` frame only where it would take that clipboard: a responder from its owner, an
  initiator from a peer it let go of no more than 10 seconds before the frame began (section 5, the
  clipboard). Any other plaintext over 64 KiB is authenticated, so its counter is spent, and dropped
  unparsed; the link stays up.
- Anything that fails (the tag, the counter, a length out of range, a frame past its 30 seconds,
  a plaintext that is not a message: Encodings) ends the link.

### `hello` and `welcome`

`hello`, the initiator's first frame:

| Field | |
|---|---|
| `version` | the integer `6` |
| `id` | the initiator's machine id, `b64` |
| `name` | the initiator's name |
| `platform` | the initiator's platform |
| `app` | its app version, such as `"1.5.0"`: 1 to 32 printable ASCII characters (0x20 to 0x7E); shown, never compared |
| `caps` | capabilities, below: a list of at most 16 strings of 1 to 32 printable ASCII characters; one this machine does not know is ignored, and a repeat means the same as one |
| `caps_extra` | optional list of at most 48 further capabilities with the same string rules; an empty list also signals extension support; upgraded readers combine it with `caps`, deduplicating in order |
| `port` | integer 0 to 65535: the port the initiator accepts links on, 0 when it accepts none |
| `hw` | optional: its hardware address on the interface this link leaves from, six two-digit lower-case hex groups joined by colons |
| `ping_rtt` | optional boolean: `true` explicitly supports response-time probes independently of the capped feature list; absent or `false` uses legacy mutual-capability negotiation |
| `idle_quiet_v1` | optional boolean, desktops only: `true` offers quiet idle links (section 9). Readers before 1.6.0-beta.22 ignore it |

`welcome`, the responder's first frame, has `version`, `id` (the responder's machine id),
`name`, `platform`, `app`, `caps`, optionally `caps_extra`, `hw`, `ping_rtt` and
`idle_quiet_v1` (sent only when the `hello` had it and both ends are desktops), and:

| Field | |
|---|---|
| `accepts` | `true` when this initiator may drive the responder (`allow_drive`), else `false` |
| `error` | only in the `invalid_hello` and `wrong_id` answers, which have no other field but `version` |

Each end updates the peer entry from what the other sent: `name` and `platform` always, and `hw`
when it is present (an absent `hw` keeps the saved one). The responder also takes `port` from
`hello`, and `host` from the address the link came from when `port` is not 0 and that address
is neither loopback nor link-local, but only when the saved host is empty or `host_pinned` is
false. Learning into an empty host sets `host_pinned` false. Pairing writes it false, so an address pairing learnt still follows discovery; legacy entries
without this field are preserved; editing the destination sets it true. A change is saved.

Capabilities say what a machine does with a message it receives:

| Capability | Means |
|---|---|
| `clipboard` | it takes clipboard text |
| `clipboard_image` | it takes clipboard images |
| `clipboard_v2` | bounded rich-format clipboard bundles, with progress and local privacy policy |
| `gestures` | it acts on `gesture` |
| `media_keys` | it acts on the media key names (section 7) |
| `text` | it types `text` |
| `settings` | it receives Same on all machines (`settings`) |
| `design_sync` | with `settings`, it sends and receives direct Design states (`settings.data.design_sync`) and can be followed |
| `layout` | with `settings`, it sends and receives the shared tile picture (`settings.data.layout`) |
| `displays` | with `layout`, it sends and receives each machine's logical display rectangles and display-targeted edges |
| `desk_zone_registers_v1` | with `profiles`, it sends and receives independently stamped painted zones and notch jobs (section 10) |
| `ping_rtt` | it sends and answers response-time probes on `ping` in both directions |
| `files_v1` | it understands the acceptance-gated file-transfer messages in section 11; receiving remains a separate local opt-in |
| `files_v2` | with `files_v1`, it sends and accepts sliding-window file chunks (up to 128 KiB raw chunk, 256 KiB wire frame cap, 256 KiB in-flight window, cumulative `ack`s; section 11) |
| `file_drag_v1` | with `files_v1`, it bridges native desktop file drags using the controls in section 11A |
| `desktop_context_v1` | it supports the read-only desktop-to-phone context snapshots in section 13; the desktop's per-peer sharing grant remains a separate local opt-in |
| `pointer_style` | it renders the phone pointer-style overlay (`pointer_style`, and the presenter laser shortcut `l`) while the phone owns the pointer |
| `caps_case` | (`caps_extra`) it types a letter in the case it arrives in whatever its own Caps Lock, and the letters it sends follow the Caps Lock presses it sends (section 7) |
| `input_language` | (`caps_extra`) it sends and receives opt-in OS keyboard input-source language codes (`input_language` messages and optional `input_language` fields on `focus`/`keydown`/`keyup`) |
| `clipboard_file_paste` | (`caps_extra`) it supports staged cross-computer file copy-paste (`files_v1` + native clipboard file population) |
| `sound_needs_windows_11` | (`caps_extra`) its Windows is older than Windows 11 and cannot send sound; it still plays sound |
| `shared_pointer_v1` | (`caps_extra`) it supports opt-in desk-wide collaborative shared-pointer mode (`shared_focus`, `focus.data.shared_pointer`, and `origin` loop-prevention IDs; section 4) |

The `caps` prefix retains the established legacy offer. Old readers ignore `caps_extra`.
When a peer omits `caps_extra`, the upgraded side uses only its own 16-entry prefix for mutual
negotiation and records any unavailable overflow in its log. With extension support on both
sides, all relevant offers survive without evicting input, file or enabled optional capabilities.
The combined logical offer is bounded at 64 entries; an oversized local offer fails explicitly.

A sender does not send a message its peer's capabilities do not cover. A receiver that gets one
anyway drops it, and still acknowledges it when it carries a `seq`.

### What it does not do

- **The key id is in the clear.** It is the same on every link of one pair, so anyone on the
  path can recognise that pair's links on another network, and anyone who can reach a
  responder can learn whether a key id it has seen is one of its pairs, because it answers that
  key id and not others. Nothing in the clear links one machine's different pairings, and the
  machine ids are never in the clear. The key id is a test of its token for anyone who sees it,
  which is why only tokens made by pairing (256 random bits) are used.
- **Handshakes can be crowded out.** Anyone who can reach the port can keep the four slots
  busy, and one who has seen a pair's key id holds a slot for the whole 5 seconds and costs an
  X25519 each time. Replacing the oldest means a real peer's next try still gets in unless the
  flood comes from several addresses at once; something on the LAN that can do that can deny
  service in simpler ways. Two peers behind one address (a NAT) take turns, and the one
  replaced retries two seconds later.
- **A token holder is trusted.** Forward secrecy protects recordings from a token that leaks
  later; it does not stop the holder of a leaked token opening a new link as either machine, or
  sitting between the two on the path and reading what passes.
- **The address is not authenticated.** A peer's `host` comes from pairing, a beacon, a QR, or
  the source of an authenticated link. Something on the path can point a machine at the wrong
  address; it cannot read or forge a link, whose keys come from the token.

## 3. Messages

Initiator to responder:

| `type` | `data` | Carries `seq` |
|---|---|---|
| `hello` | section 2 | no |
| `ping` | `{}`, or `probe` or `echo` (one positive integer identifier, at most 2^31 - 1) | no |
| `focus` | section 5 | no |
| `keydown`, `keyup` | `key`, optional `us` (section 7), optional `input_language` (`input_language`), optional `origin` (`shared_pointer_v1`) | yes |
| `input_language` | `language` (ISO 639-1 lowercase code, `input_language` capability) | yes |
| `shared_focus` | `target`, `origin`, `seq` (`shared_pointer_v1` capability; either direction) | no |
| `mousemove` | `dx`, `dy` | yes |
| `mousedown`, `mouseup` | `button`: `left`, `right`, `middle`, `back` or `forward` | yes |
| `scroll` | `dy`, `dx`, `mode` | yes |
| `gesture` | `name`: `swipe_up`, `swipe_down`, `swipe_left`, `swipe_right`, `spread` or `pinch` | yes |
| `text` | `text` (section 10) | yes |

Responder to initiator:

| `type` | `data` |
|---|---|
| `welcome` | section 2 |
| `ack` | `seq`, `held_us`, optional `locked` (section 9) |
| `accept` | `route` (section 5) |
| `refuse` | `route`, `why` (section 5) |
| `accepts` | `accepts` (section 4) |
| `switch` | section 5 |

Either way:

| `type` | `data` |
|---|---|
| `clipboard` | optional `text`; optional `image` (standard base64 with padding, of a PNG) with `image_format: "png"` |
| `arrangement` | `edge`, `set_at`, `by` (section 8) |
| `settings` | section 10 |
| `paired` | `ids`: list of `b64`, at most 32 |

- **`seq`** is in `data`: an integer from 1 to 2^53 - 1 that each initiator counts from 1 on
  every new link (and from 1 again on a reconnect) and raises by one per input message. The responder acknowledges the
  highest `seq` it has dealt with, whether it injected the message, used it at an edge, or
  dropped it (section 4). No other message carries a `seq`.
- **`mousemove`**: `dx` and `dy` are integers from -65535 to 65535, relative motion in the
  sender's logical pixels (points on a Mac) after its own acceleration; positive `dy` is down.
  The sender keeps the fractions and sends whole pixels. A phone sends its own points after its
  acceleration curve. To a peer with the `motion_path` capability, moves merged while the link is
  behind carry `samples`, at most 64 `[dx, dy]` pairs summing to `dx` and `dy`; past 64 the path
  collapses to the latest position, one pair. A receiver replays at most four samples near a wall
  or along a bent drag, and every sample while local actions or a display peer's zone is on, as long
  as the replay fits in 40 ms. It moves a longer path in as few steps as it can, starting a new one
  where the path reaches a wall, turns away from one or enters a display of another density. While
  acknowledgements come more than 40 ms later than the link's best, a sender leaves at least 33 ms
  between moves with nothing queued behind them; to a receiver before 1.6.5 it then sends the total
  without the path. A peer without `motion_path` gets waiting moves as a total.
- **`scroll`**: `dy` and `dx` are numbers from -65535 to 65535; `mode` is `"pixel"` for a
  trackpad's continuous delta in points, or `"line"` for whole wheel notches. Both are in the Mac's
  convention, as version 5 sends them: `dy` and `dx` are Core Graphics' scroll axes 1 and 2 as a
  Mac reports them, the user's scrolling direction already applied, and a Mac receiver posts them
  as they stand. Positive `dy` moves the view up and positive `dx` moves it left, measured on
  macOS 27. A Windows receiver takes positive `dy` as its wheel's positive and positive `dx` as
  its horizontal wheel's negative, since that wheel's positive moves the view right; X11 and libei
  turn `dx` round the same way, and a Windows or Linux sender turns its horizontal wheel round
  before sending. Any other sender, a phone included, sends what a Mac would for the same
  movement. A sender always sends all three; a receiver takes a
  missing `dx` as 0 and a missing `mode` as `"line"`, as version 5 did.
  With mutually negotiated `scroll_phases_v1`, pixel scrolls may also carry integer `phase`
  (0 none, 1 began, 2 changed, 4 ended, 8 cancelled, 128 may begin) and `momentum`
  (0 none, 1 began, 2 continuing, 3 ended). They cannot both be nonzero. Zero-motion boundaries
  are delivered; a backlog may merge only matching changed or continuing frames, never boundaries.
  Legacy peers keep unphased messages. Mac native events supply these fields; Windows wheel
  messages do not identify touchpad contact or inertia and do not manufacture them.
- **Clipboard limits**: text at most 256 KiB as UTF-8. An image at most 8 MiB before base64,
  and a PNG a receiver can decode without the file deciding how much memory that takes, checked
  from its bytes before anything decodes it:
  - the PNG signature, then an `IHDR` chunk of 13 bytes, whose width and height are each 1 to
    16384 and whose product is at most 2^25 (33,554,432 pixels: an 8K screen is 33,177,600);
  - every chunk (4-byte big-endian length, type, data, CRC) inside the file, up to `IEND`; bytes
    after `IEND` are ignored, and CRCs are not checked;
  - a still with one header: no second `IHDR`, and none of APNG's `acTL`, `fcTL` or `fdAT`;
  - what a decoder inflates besides the pixels, the zlib streams of `iCCP`, `zTXt` and an `iTXt`
    whose compression flag is 1, at most 4 MiB inflated in all. Each stream must be one whole
    zlib stream ending where its chunk ends: one that is not zlib, is cut short or has bytes after
    its end counts as over, and so does an `iTXt` whose compression flag is neither 0 nor 1, or
    any of the three without the null bytes that end its keyword (and, in `iTXt`, its language
    and translated keyword, when it is compressed).

  A few megabytes of PNG can otherwise claim gigabytes once decoded. A sender never sends an
  image outside these limits, and a receiver drops one, without decoding it. Over any limit,
  that part is dropped and the rest of the message stands.
- **Liveness.** An initiator sends `ping` when it has sent nothing for a second; a responder's
  `ack` heartbeat does the same the other way (section 9). A side that receives no byte at all for
  2.5 seconds (a responder) or 2 seconds (an initiator) ends the link. On a quiet idle link
  (section 9) these become 3 seconds, 5 seconds and 4 seconds. Any byte counts, so a large
  clipboard frame arriving slowly keeps the link alive while it comes. An initiator also ends a
  link when its oldest unacknowledged input is older than 1.5 seconds, even if heartbeat `ack`s
  continue to arrive; phone ports must keep this input-acknowledgement rule in parity.
- **Response time.** Each updated transport announces the optional boolean `ping_rtt: true` in
  its authenticated `hello` or `welcome`, outside the sixteen-entry feature list. A transport
  enables probes when the peer explicitly announces this support, or when both identities retain
  the legacy `ping_rtt` capability. Old first-frame readers ignore the optional field; peers
  offering neither form of support keep empty pings and receive no probes. Each enabled end sends a `ping` with a
  fresh `probe` about once a second, including during input, and answers a `probe` with one `ping`
  carrying its `echo`. A ping has at most one of these fields; an echo is never echoed. Empty pings
  remain valid and compatible with older peers. The sender starts its local monotonic timer when
  the writer begins sending the probe and accepts only the matching echo on that link. The most
  recent round trip is available for three seconds; no peer clock is used. This measurement does
  not change the input `ack` samples or watchdog. An enabled sender may also include `rtt_ms`, its
  latest local round-trip sample as an integer from 0 to 3000 milliseconds. The receiver stores it
  separately as the peer's reported round trip and expires it three seconds after receipt. Invalid
  type or range makes the ping invalid. This report does not change input acknowledgement.
- **Stall timing metadata.** Updated desktops can add `link_clock` to an existing ping: a probe
  carries `[t1]`, its matching echo carries `[t1,t2,t3]`. Values are monotonic nanoseconds below
  2^63: probe preparation, peer receipt and peer echo preparation. The initiator records receipt
  as `t4`, estimates peer-minus-local offset as `((t2-t1)+(t3-t4))/2`, and records uncertainty
  `((t4-t1)-(t3-t2))/2` plus sample age. A probe carries this field at most once per 30 seconds;
  it adds no packet or wake-up. Old readers ignore it; invalid diagnostic metadata is ignored
  without invalidating an otherwise valid ping. No offset or fault notice changes input ACKs,
  safety deadlines or quiet-mode classification.
  After a `no_answer` or `link_lost` return, an unexpected outbound transport loss (deadline,
  socket error or EOF) even while input is home, or a local `tap_unresponsive` safety return,
  an existing probe or echo may carry
  `link_fault: [id,reason]`: a 16-character lowercase hexadecimal incident id and one of those
  three reasons. Transport failures use `link_lost`. Empty legacy pings stay empty.
  The peer dumps its bounded local recorder once for the incident, including recent
  closed connections after reconnect. Notices expire after 120 seconds and do not echo. Dumps
  contain frame counters and message types, never input contents. Receive syscall completion
  is userspace evidence; missing kernel TCP arrival time is explicitly unavailable. Clock
  uncertainty, sample age and ring overflow must be checked before comparing endpoints.
  If no connection ring remains, an explicit unavailable record retains the incident id.
- **`paired`** lists the ids of every desktop peer the sender has in use and not dormant, less the
  receiver's. A machine sends it only to peers it may send input to (`send` true), since those are
  the ones whose Crossing page needs it: after the handshake and again whenever its list changes.
  The receiver stores it in `paired_with` (section 5, the Crossing page).
- **Announcements.** After the handshake each end sends `paired` when the rule above allows,
  `arrangement` when this pair has a side, and `settings` when the other's capabilities list
  `settings`, except for a zero-port phone: phones never take part in shared settings or Match design.
- **Which link.** Between two desktops with a link each way, `arrangement`, `settings` and
  `paired` go on the link this machine opened when it is up, else on the other. When neither
  machine may send to the other there is no link, and nothing passes until one exists.

## 4. Input ownership

A responder has one owner or none. Only the owner's input is injected.

**Taking input.** An initiator asks for input with a `focus` whose `target` is the
responder's own id. The responder decides under one lock, in this order:

1. The `route` is not higher than the last this link had accepted: ignored, no answer. The
   owner has already moved on.
2. Fields other than `route` and `target` malformed: `refuse {why: "malformed"}`.
3. `allow_drive` false for this initiator: `refuse {why: "not_allowed"}`.
4. This machine's own input is on another machine: `refuse {why: "busy"}`. A machine never
   drives and is driven at once.
5. This machine sent this initiator home, or ended its ownership by force, less than 5 seconds
   ago: `refuse {why: "sent_home"}`. A Windows responder gives the same answer, with or without an
   `edge`, while a window that Windows will not let it control has the foreground.
   Any responder whose sign-in session is not the one in front on its computer gives it too, then
   closes its links and its port until its session is in front again.
6. Another peer is the owner and has sent input within the last 3 seconds, or this is a
   `stay`: `refuse {why: "owned"}`.
7. A `stay` from an initiator that is not the owner: `refuse {why: "malformed"}`.
8. Otherwise it accepts, and the initiator is the owner. When it already was, the `focus` moves
   the pointer or re-arms the zones in place.

The answer, `accept {route}` or `refuse {route, why}`, is sent the moment the decision is made,
before the pointer is placed, an arrival plays or a lock screen is dealt with. A `focus` naming
this machine whose `route` or `target` is itself malformed cannot be answered with its route and
is ignored; the owner's wait for an answer (section 5) covers it.

An idle owner can be taken over by a new take at or after 3 seconds without valid input
received from that owner. The responder measures this with its own monotonic clock, starting
when ownership begins. Re-arms, clipboard messages and heartbeats do not renew activity.
It sends the old owner `switch {route, next: old owner, taken_over_by: new owner}`, ends the
old ownership and releases held input before accepting the new owner. Late input and let-go
messages from the old owner cannot affect the new ownership. The old owner is refused
`sent_home` for 5 seconds, as with an ordinary send-home.

**What a non-owner's messages do:**

| Message | From the owner | From anyone else |
|---|---|---|
| input (`seq` messages) | injected | dropped, acknowledged |
| `clipboard` | set on this machine | dropped |
| `focus` naming this machine | as above | as above |
| `focus` naming another machine | the owner lets go | ignored |
| `ping`, `arrangement`, `paired` | handled | handled |
| `settings` | handled if its caps list `settings` | the same |

**Ownership ends** when the owner sends a `focus` naming another target; when its link ends for
any reason or is replaced by another from the same peer; when the user removes the peer or turns
its `allow_drive` off; and by force, when this machine sent the owner home and it has not let go
within 1 second; or when another peer takes over the idle owner. Every time it ends, the responder:

1. releases every key and button it injected for that owner, before injecting anything else;
2. drops its armed zones;
3. on a let-go `focus` only, sends the owner its own clipboard when something other than a
   `clipboard` message changed it while that owner drove (section 5, the clipboard);
4. when it ended in any way but a let-go `focus` or an idle takeover and the link is still up, sends
   `refuse {route, why}` on it (`not_allowed` when `allow_drive` was turned off, `sent_home` when
   it was ended by force), and from then on drops that link's input, still acknowledging it,
   until a `focus` of its is accepted again.

The owner, for its part, sends `keyup` and `mouseup` for everything it pressed and has not
released on that link before the `focus` that lets go, and swallows the physical releases that
follow. The other way round, a key or button pressed on the owner while its input was at home is
released at home: its release, and nothing else of it, stays there when it comes after the input
has left. The responder's release is the backstop for a link that dies or an owner that misbehaves.

**Per link.** Each responder link keeps its own `seq` count, its own ACK timer, its own last
accepted `route`, and its own record of keys and buttons held. Each initiator link keeps its own
`seq` count, its own unacknowledged sends and round-trip samples, and its own record of keys held
down on that peer. A machine's route counter is one.

**`accepts`**, responder to initiator, `{accepts: bool}`: sent whenever `allow_drive` for that
initiator changes, so an owner or a phone knows at once rather than at its next link.

**A machine that is driven does not drive.** When a desktop that is owned is asked to send its
own input elsewhere (its shortcut, its edge, a menu), it sends its owner home (section 5) and
waits up to 1 second for the owner to let go, ending the ownership by force if it does not; then
the move it was asked for goes ahead. A desktop whose own input is on another machine refuses to
be taken (`busy`), counting from the moment it sends a taking `focus` until that take is refused,
times out or is let go. Two desktops that try to take each other at the same moment are both refused
and both stay at home, and the next try works.

**`input_blocked`**, a Windows responder to an initiator with `input_blocked_v1`. `{kind: "system"
or "admin", app, admin_setting}` says why input came back. `{kind: "clear"}` says the blocking
window has gone: the initiator stops holding back a crossing refused as `sent_home`.

**Collaborative exception (`shared_pointer_v1`).** When both desktops negotiate `shared_pointer_v1`
in `caps_extra` and enable shared-pointer mode, a taking `focus` with `shared_pointer: true` and
`origin` lifts the `busy`/`owned` exclusivity so multiple desk machines can collaboratively drive
whichever machine holds the shared pointer. Every forwarded input message carries its originating
machine's `origin` id, and receivers drop any input whose `origin` matches their own id so
multi-machine forwarding cannot loop. Desk-wide target transitions propagate via `shared_focus`
(`target`, `origin`, Lamport `seq`) with deterministic `(seq, origin)` ordering and `(origin, seq)`
deduplication.

## 5. Routing

### `focus`, `accept`, `refuse` and `switch`

`focus`, owner to responder:

| Field | |
|---|---|
| `route` | integer, 1 to 2^53 - 1 |
| `target` | `b64`: where input is going. The responder's own id means here; any other id means the responder is being let go |
| `edge`, `offset` | where to land the pointer: `left`, `right`, `top` or `bottom`, and how far along that edge of the responder, any number, which the receiver clamps to 0.0 to 1.0 (never malformed for its range) |
| `display`, `side` | optional pair naming the responder's display key and the side to land on; an unknown display falls back to `edge` and `offset` |
| `resistance_px` | integer 0 to 2000: how far the owner's hand must push through a zone on the responder |
| `resume` | optional `true` (only with `edge` omitted and `stay` false): re-takes ownership after a desktop switch or transient network reconnect without moving the cursor |
| `input_language` | optional ISO 639-1 lowercase language code (`input_language` capability): requests a non-blocking OS input-source switch on arrival |
| `shared_pointer` | optional `true` (`shared_pointer_v1` capability): joins the responder collaboratively under shared-pointer mode without displacing other `shared_pointer_v1` drivers |
| `origin` | optional `b64` machine id (`shared_pointer_v1` capability): identifies the physical originating machine for echo and loop prevention |
| `reach` | list of `b64`, at most 32, no repeats: the peers the owner can send input to now, less the owner and the responder |
| `stay` | `true`: re-arm in place; land nothing, play nothing |
| `inputs` | optional `keyboard` or `mouse`: take only that device category; absent means both |
| `notch_return` | optional `[start, end]` notch-width fractions, 0 to 1 with start less than end; only on a bottom-edge mouse/both take after a notch crossing. Arms a visit-only stretch centred on the actual landing, alongside the layout-facing return |

Which fields each kind of `focus` has:

| Kind | `edge`, `offset` | `resistance_px` | `reach` | `stay` |
|---|---|---|---|---|
| take, by a zone | both | yes | yes | absent |
| take, by the shortcut or a menu | neither | yes | yes | absent |
| re-arm in place | neither | yes | yes | `true` |
| let go (`target` another machine) | neither | absent | absent | absent |

A take without `resistance_px` uses 120, and a phone, which has no hand at an edge, may leave it
out. A take or re-arm without `reach` has an empty one. A `reach` that names the owner or the
responder has those ignored. `edge` without `offset`, `offset` without `edge`, or `stay` with
anything but `true`, is malformed; on a re-arm `edge` and `offset` do not belong and are ignored.
`display` and `side` must appear together; `display` is 1 to 64 ASCII letters, digits, `_`, `.`, `:`
or `-`, and `side` is one of the four edge names. Older peers ignore both optional members.

`notch_return` does not belong on a shortcut, re-arm, keyboard-only or display-peer take. Older
peers ignore it. A return through that visit's stretch carries `notch_return: true` on its `switch`,
with `edge: top`; the owner honours the marker only if that visit began with a notch-return span.
Other return routes omit the marker and use their normal landing.

`accept`, responder to the initiator whose taking `focus` it accepted: `route`.

A split take or re-arm carries `inputs`; its `accept` echoes the same value. The initiator
lets go and returns home if a split take's answer omits or changes it, including when talking
to an older peer. Default takes and answers remain unchanged. The category cannot change
within an ownership: let go first. Split owners advertise empty `reach`; keyboard-only owners
omit pointer landing fields, and receivers neither land nor arm the pointer for those takes.
Local pointer crossing cannot take over a split session. Explicit return still ends the session.
Receivers default to one remote owner alongside local hardware. With the receiver's local
independent-sources setting enabled, keyboard and mouse have separate ownership slots, so two
remote peers can own different categories concurrently. The receiver may restrict either slot
to local hardware or a chosen paired peer; an incompatible take is refused as `not_allowed`.
A combined take requires both slots. Each focus still owns a whole link lease: changing either
category of a combined lease ends that whole lease, releasing its presses before replacement.
Pointer crossing affects the pointer lease only. A source leaving releases only its own held
input; overlapping keyboard and pointer-gesture modifiers remain down until their last source
lets go. Disabling independent sources ends all leases before ordinary handover resumes.

Mouse-only trackpad gestures expanded into key chords carry `pointer_gesture: true` in their
generated `keydown` and `keyup` data. Any other value is malformed. Receivers classify those
generated keys as mouse input; ordinary keys remain keyboard input. The field is absent from
ordinary key events and from default-mode gesture chords. Held generated keys use the same
disconnect and ownership-end release handling as other injected keys.

`refuse`, responder to an initiator whose taking `focus` it did not accept: `route`, and `why`,
one of `"owned"`, `"not_allowed"`, `"busy"`, `"sent_home"` and `"malformed"`. A valid `route` is
all a `refuse` needs: one whose `why` is missing, not a string, or another string is not
malformed, and the initiator acts on it at once as a refusal it cannot name.

With `not_allowed`, an optional `input_permission` of `accessibility` (macOS),
`remote_desktop` (Linux) or `input_sources` (keyboard or mouse selection) tells the
sender which setting to check on the receiver.
Ignore other values and ignore this field on any other refusal.

A `refuse` may also carry **`other`**, a machine id: with `owned`, the owner that holds the
responder; with `busy`, the machine the responder's own input is on. The responder includes it
whenever it knows that machine's id, and never with any other `why`. It is there so the initiator
can say which machine is in the way ("Can't cross to Bee: it is being driven from Sea"); the
initiator names it by its own peer entry for that id, and as another machine when it has none, or
when `other` is not a valid id or is the initiator's own, in which case it is ignored and the
refusal still stands. A version 6 machine from before 1.5.0-beta.5 ignores it, as it ignores any
unknown key (Encodings).

`switch`, responder to its owner only:

| Field | |
|---|---|
| `route` | the last `route` the responder accepted from this owner |
| `next` | `b64`: where input should go. The owner's own id means home |
| `edge`, `offset` | where to arrive on `next`, both or neither, as in `focus` (`offset` clamped, never malformed for its range) |
| `display`, `side` | optional pair naming `next`'s display key and the side to arrive at; an unknown display falls back to `edge` and `offset` |
| `taken_over_by` | optional machine id on a switch home: the new driver that took over the responder after the old driver became idle |

Older peers ignore `taken_over_by` and obey the switch home as usual. New peers use a valid
id only on a switch home to say "<machine> took over <driven machine>" through their usual
notice; an unknown machine is named "Another machine". An invalid optional id is ignored.

### The route

The owner keeps one route number for all its links, 0 when it starts. It raises it by one every
time it moves its input or re-arms in place, and every `focus` of that move carries the new
number: the `focus` letting go of the machine it leaves and the `focus` taking the machine it
goes to carry the same route. The owner remembers which machine its input is on (none, when at
home), the current route, and the `reach` it last sent there.

The owner acts on a `switch` only when it comes from the machine its input is on and carries the
current route. Anything else is ignored: it was sent before a move that has already happened, so
acting on it would move input a second time. One exception: a `switch` whose `next` is the owner,
from the machine its input is on, is honoured when its route is at least that of the take that
began the current visit, so a machine that sends its owner home while a re-arm is crossing it is
not left holding the input, and a send-home left over from an earlier visit still is not obeyed.
What the owner does with a `next` it cannot follow is below.

The responder ignores a `focus` whose `route` is not higher than the last it accepted on that
link (section 4). Routes on different links are not compared.

### Input comes home

One procedure, used everywhere below: the owner raises the route, sends the machine its input
was on `focus {route, target: owner}` if that link is still up, leaves its own pointer where it
was captured unless an `edge` and `offset` say where to land it, and swallows the releases of
keys it had sent there. A phone simply stops driving. It is used when:

- a `switch` names the owner;
- the owner's own shortcut, menu or edge brings it home;
- a `refuse` arrives for the current route from the machine its input is on, or a take from home
  has had no answer for 1 second;
- the link to that machine ends for any reason, a send that fails included, or its watchdog
  fires (no byte for 2 seconds).

Each says why, naming the machine: "*name* is being driven from another machine", "*name* does
not accept input from this one", "*name* is driving another machine", "*name* sent the input
back", "Lost the link to *name*".

### Moving input

**From the owner's own screen, from home, or by its own shortcut or menu.** A desktop's pointer
pushes through one of its zones (section 8) to peer P, or the shortcut or a menu picks P, whether
the input is at home or on another machine B. The owner raises the route. When the input is on
B, it first lets go of B: B's releases, then `focus {route, target: P}` to B. Then it sends P the
taking `focus`, then its clipboard, then input, without waiting: a refusal sends the input home,
not back to B, and whatever reached P in the meantime was dropped there. No answer within 1
second also sends it home. A phone picking a machine does the same.

**Onward from the machine being driven.** While owned, a responder watches its own pointer, as
version 5's return edge did. It arms each of its own zones whose peer is the owner or is in the
owner's latest `reach`, at the owner's `resistance_px`, and nothing else. When the pointer pushes
through a zone to peer N, it sends the owner `switch {route, next: N, edge, offset}`, with `edge`
and `offset` where that zone lands the pointer on N. It then disarms its zones and waits; input
that arrives in the meantime is injected. The zones cannot tell the owner's motion from the
machine's own mouse, so a local push through a zone sends the owner onward too, as in version 5.

**What the owner does with that `switch`**, input being on B:

- `next` is the owner: input comes home, landing at `edge` and `offset`.
- `next` is a peer N that was in the `reach` last sent to B, and the owner still has a live link
  to N and may send to it: the owner raises the route and sends N the taking `focus`. It holds
  its input, sending it nowhere, until N answers. B is not let go yet, so it keeps the input if
  N does not take it.
  - On `accept`, it sends B `focus {route, target: N}`, then N its clipboard and the held input.
  - On `refuse`, or no answer within 1 second, it raises the route again, sends B
    `focus {route, target: B, stay: true, resistance_px, reach}` with a fresh `reach` that leaves
    N out for the next 3 seconds, sends B the held input, and says N could not be reached.
  - Anything else that moves the input while it waits (a send-home from B, a lost link to B, the
    owner's own shortcut or menu) ends the wait and cancels its timer.
  - **A take given up closes N's link.** When the wait ends with no answer from N, by its 1
    second or by anything above, the owner closes the link it opened to N before it sends
    anything else, then goes on as that event says. N may have accepted already with its
    `accept` held up on the path; the close ends that ownership (section 4), so N is never left
    owned by an owner that drives elsewhere. N is out of `reach` until its link is up again, and
    the owner acts on nothing more that arrives on the closed link, an `accept` it had already
    read included. The one exception is the owner's own shortcut or menu picking N itself: that
    take follows the first on the same link, and its answer is the one awaited.
  - It ignores an `accept` whose route is not that of a take it sent. An `accept` for a take
    from home or by the shortcut that comes after its wait ended is answered with a let-go
    `focus` carrying the owner's current route and naming wherever its input is now (its own id
    when home); that take's own let-go has gone on the same link already, so this one changes
    nothing.
- `next` is anything else (outside that `reach`, or a link that has dropped since): the same as a
  refusal from N, without asking N.

**Keeping `reach` true.** When the set of peers the owner can send to changes while its input is
on a machine (a link comes up or drops, an `accepts` arrives, or a peer left out after a hand-over
that failed has had its 3 seconds), it raises the route and sends that machine a `stay` with the
new `reach`. While it waits on a hand-over it sends none; the `stay` or the take that ends the
wait carries the reach as it is then, and one more `stay` follows an `accept` if the reach for
the new machine changed during the wait.

**Sent home from the driven machine.** A responder's own user can always send the owner home:
its shortcut, a menu, a direction switch turned off, or Windows locking (as version 5). It
disarms its zones and sends `switch {route, next: the owner}` without `edge` or `offset`, and the
owner's input comes home. If the owner has not let go within 1 second, the ownership ends by
force (section 4).

### Chains need a direct link from the input to every machine

A to B to C works like this, with the keyboard on A: A drives B; B's pointer reaches B's zone for
C; B sends `switch {next: C}` to A; A takes C and lets go of B. A needs its own link to C. B never
relays A's input: it would sit in the path of every keystroke meant for C and would need a second
layer of encryption. So a chain is a full mesh of pairings from wherever the input is: three
desktops take three pairings, and a phone that drives all three takes three more.

Because each machine configures only its own zones, and each zone names only the peer beyond it,
no machine needs the whole layout. The owner follows `switch` and needs no model of the screens,
which is what lets a phone drive a chain.

### What the Crossing page may offer

A machine M can offer a zone to peer P when M is paired with P. It can check the rest from the
`paired` lists it holds: for each machine that may hold input while M is driven (M itself, and
every peer with `allow_drive` true), whether it is paired with P. The first design let M offer
a zone only when every one of them is. That is open question 3, built as its recommendation in
1.5.0: `reach` already stops a zone firing for an owner that could not follow it, so the zone is
offered, and the page names each machine that may drive M, has linked, and is not paired with P.
A zone never leads to a phone.

The proposed Android receiver extension is specified separately in
[`docs/reverse-input-v1.md`](docs/reverse-input-v1.md). It uses distinct,
capability-gated reverse messages. Until its authenticated adapter and map
eligibility land, the rule above remains in force; existing input/focus packets
do not authorise control of a phone.

### Which machine the shortcut picks

The shortcut, a Send button and a menu's own item with no machine named send input to the machine
it was last on, while that one can take it (its link is up and it accepts input); else to the
first in the list of peers that can; else to the first this machine sends to at all, so the
refusal or the wake names it. Never to a phone, or to an entry with no id yet. A menu item that
names a machine sends input there, from home or straight from the machine it is on.

### The clipboard follows the input

#### Rich clipboard extension (`clipboard_v2`)

Both ends must advertise `clipboard_v2` before sending a message of that type. The link version
stays 6. A 1.5.x peer receives only the existing `clipboard` message: UTF-8 text up to 256 KiB and
PNG up to 8 MiB, within the existing PNG dimension and metadata limits. Native image conversion
supplies a PNG fallback where supported; rich-only content is omitted for an old peer.

Every rich message has `data.kind` and a random 32-character lowercase hexadecimal `data.id`.
The kinds are `offer`, `ack`, `chunk`, `finish` and `cancel`; each frame is at most 48 KiB of JSON.
An offer contains `formats`, a list of unique `{mime, size, sha256}` records. Supported MIME types
are `text/plain` and `text/html` (UTF-8), `text/rtf`, `image/png`, `image/jpeg`, `image/tiff`,
`image/bmp` and `image/webp`. Each representation is at most 32 MiB, their total at most 64 MiB.
Representations are concatenated in manifest order. The receiver acknowledges offset 0; each
`chunk` contains its byte `offset` and up to 16 KiB in padded standard-base64 `bytes`. Only one
chunk is outstanding. Each `ack.offset` is the exact next offset, so input and control frames
can run between chunks. After the last data acknowledgement, `finish` verifies all SHA-256
digests and applies the representations together. Its final acknowledgement confirms acceptance.
`cancel` discards partial state. Disconnection, policy changes, ownership changes, newer local
copies or 60 seconds without progress invalidate a transfer; reconnecting never resumes a
stale clipboard. No partial representation is published and no clipboard data is saved to disk.

A receiver may include a `reason` in `cancel`. Only `receive_off`, `apply`, `format` and
`size` on a matching outgoing transfer explain a failure to its sender. A superseded copy
(`changed`) stays quiet. Never display arbitrary peer text.

The responder accepts an offer only from the actual current owner connection and visit. The
initiator accepts a return only when its offer began in that peer's existing 10-second let-go
window; subsequent chunks retain that original authorisation. Both check the local clipboard
generation before applying, so a newer copy wins. Only one pending inbound and outbound bundle
is retained per channel. Relaying to the next machine negotiates that machine's capability again.

Send and receive switches and app exclusions are local settings, never settings-sync fields.
Password managers are excluded by default and cannot be enabled by a peer. Native concealed,
transient, generated-content and password hints are checked before payload reads; Windows
monitor/history/cloud opt-outs are honoured. Windows uses the clipboard owner's process, X11
uses the selection owner where available, and macOS uses source markers plus a conservative
frontmost-app fallback. Wayland's portal exposes no source app identity: its privacy markers
are enforced, but app-name exclusions cannot be promised for unmarked Wayland content.

Native file URLs/CF_HDROP are local file references, never rich representations or remote paths.
On a crossing they create a W4 `files_v1` offer, subject to its separate capability, receive
setting, size limits and explicit acceptance. Files retains its transfer progress and Copy for
paste action; incoming files never replace the clipboard automatically. The clipboard controls
show direction, blocked state and progress without displaying clipboard contents.


- When an owner takes a machine, it sends its own clipboard after the taking `focus` (in a
  chain, after the `accept`) and before any input, unless that machine is known to hold it
  already: the clipboard went there or came from there, and has not changed here or come from
  another peer since. So something copied on B and brought home reaches C when C is taken next,
  and is never sent back to B.
- When a machine is let go by a `focus`, it sends its clipboard to the owner only when something
  other than a `clipboard` message changed it while that owner drove, so what the owner brought
  is never echoed back. It never sends one otherwise, so a paired device cannot
  collect a clipboard by taking and letting go of an idle machine.
- An initiator takes a clipboard only from a machine it has let go of, once per let-go, when its
  frame begins (its first length byte arrives, section 2) within 10 seconds of that let-go; any
  other is dropped. Like any frame it then has 30 seconds to arrive whole. A later move (a refusal
  from the next machine, say) does not cost the machine let go its one clipboard. It sets it on
  itself (a desktop) or keeps it (a phone), and sends it on to the machine its input is on now, if
  any. That is how something copied on B reaches C in a chain, through A, and it leaves it on A's
  clipboard, as it would if the input had come home.
- In a chain, B's clipboard reaches C a round trip after C was taken, so a paste in that moment
  gets C's older clipboard. Holding the input for it would add that round trip to every crossing
  in a chain; version 6 does not.
- Version 5 sent the clipboard before `focus`. Version 6 sends it after, because a responder takes
  a clipboard only from its owner; the input that follows it on the same link is still behind it.

### A phone

- A phone is an initiator only. A desktop's entry for a phone has `port` 0, `host` `""` and
  `send` false, and is never dialled; its `allow_drive` is the switch that lets the phone drive.
- A phone has no side, zones, jump key or wake-on-LAN address. Desktops ignore its `arrangement`
  and `settings` messages, even if it advertises `settings` or `design_sync`.
- A phone's entries for desktops have `send` true and `allow_drive` false. It learns from each
  `welcome`'s `accepts` which desktops it may drive, and leaves the others out of `reach`.
- A `switch` whose `next` is the phone means stop: the phone lets go with
  `focus {target: phone}` and drives nothing until the user picks a machine. `edge` is ignored.
- A phone may leave `resistance_px` out; the desktop's zones then push at 120.
- A phone that cannot hear beacons finds a desktop whose address changed by scanning its QR
  again (section 6).

Explicit attached-keyboard/mouse mode uses these same v6 messages. Its additional local
authority, actual-capture, interruption and non-replay rules are specified in
[D1 mobile source](docs/spec-d1-mobile-source-20-10-2026.md). It adds no capability,
listening phone port or receiving phone zone. Ordinary bounded phone input keeps its existing
switch/chain behaviour; attached mode advertises an empty `reach` and stops on a matching
`switch`, requiring a fresh deliberate activation before another destination is controlled.

## 6. Pairing in 1.5.0 (pairing version 3)

The exchange is PAIRING.md's, CPace with the code as the password, with these changes:

1. **Version and labels.** Beacons say `pairing: 3`, `pair_start` says `v: 3`, CI is
   `b"beamer-pair-v3"`, and the token's HKDF info is `b"beamer-pair-token-v3"`. The rest of the
   computation, the four messages, rules 1 to 10 and the encodings are PAIRING.md's.
2. **Identities.** Each side's identity is its 16-byte machine id: `requester_id` in ADa and
   `host_id` in ADb. A `pair_start` or `pair_answer` whose `id` is not exactly 16 bytes, or is
   all zero, is refused.
3. **What the exchange proves.** `pair_start` and `pair_answer` each gain `platform` and `port`
   (the sender's link port, 0 for a phone), and both go into the associated data:

   ```
   ADa = lv_cat(b"requester", requester_id, requester_name as UTF-8, requester_platform as ASCII, requester_port as 2 bytes big-endian)
   ADb = lv_cat(b"host",      host_id,      host_name as UTF-8,      host_platform as ASCII,      host_port as 2 bytes big-endian)
   ```

   So everything pairing saves about the other machine is proved, except its address.
4. **Checking the identity received**, as the CPace draft's section 10.1.1 requires:
   - The requester, once `Tb` checks out, refuses when the host's id is its own or belongs to any
     of its peers, except as the replacement below allows. It sends `pair_confirm` with `tag: ""` and `error: "known"`,
     once, stores nothing, and says the machine is already paired, naming the entry and when it
     was paired.
   - The host, once `Ta` checks out, refuses the same way: `pair_done` with `ok: false` and
     `error: "known"`, and the code is dropped. A `pair_confirm` carrying `error: "known"` is
     unauthenticated, so it cannot be told from a wrong code ended the same way; the host's window
     says "That machine may already be paired here, or the code was wrong."
   - An entry that has never linked (`linked` false), was made by pairing less than 10 minutes
     before, and has the same name and platform as the new pairing proves, is replaced by it
     rather than refused, so a pairing whose `pair_done` was lost can be done again at once.
     Any other match is `known`.
   - The entry migrated from 1.4.x (`from_1_4` true), which never links (section 1), is replaced
     by a pairing that proves its id, when an earlier beta linked it and so learnt one; and, when
     it has `id: ""`, by a pairing that completes with the machine at its saved `host` (the
     address `pair_start` came from, for the host; the address it reached, for the requester),
     or that proves its `name` and `platform`. It is replaced, never counted, under the rule in
     item 5. A pairing with the machine at its saved `host` that proves the entry's `platform`
     takes over its `side`, `side_set_at`, `side_by` and zones: every 1.4.x upgrader pairs again,
     since no 1.4.x token migrates, and is at the screen pairing that machine on purpose, so the
     arrangement should not have to be set twice. A match by name alone takes nothing, and the
     entry's zones go with it: pairing proves the code, not which machine that entry was, and
     anyone who saw the code can claim a name, which is safe only because the entry never links
     and nothing of it carries over.
   - To pair two linked machines afresh, the user removes each from the other's list first.
     Re-pairing never replaces a linked peer's token.
   - An id proves only that it arrived unaltered, not that the machine sending it owns it.
     Someone who sees a code can pair under another machine's id and name, which that machine's
     own pairing will then find `known`. The window naming the entry and its date is how the user
     tells.
5. **Storing.** The host writes the new peer entry before it sends `pair_done`, and sends
   `ok: false` with `error: "refused"` if the write fails, so `Td` now proves the host saved the
   token. The requester writes its entry after `Td` checks out. Each side first computes the new
   token's key id (section 2): when it is already one of its entries' key ids, the host sends
   `ok: false` with `error: "refused"` and the requester stores nothing and says pairing failed.
   With a fresh 256-bit token that never happens; the check keeps key ids unique whatever the
   entries hold. A clash the requester finds after `Td` leaves the host holding an entry that
   never links, which is the lost-`pair_done` case above: pairing again within 10 minutes
   replaces it.
6. **Beacons.** A beacon carries `platform`, and carries `id` (`b64`) only while a code is up, so
   a machine does not broadcast a stable id on every network it joins.
7. **The QR's secret.** With every code it shows, the host draws 16 random bytes, the code's
   **QR secret**, shown only inside the QR (below) and dropped with the code. A requester that
   read the code from a QR sends `qr: 1` in `pair_start`, and a requester that was typed the code
   sends no `qr`. The host takes the password from `pair_start` alone:

   | `pair_start` | PRS |
   |---|---|
   | no `qr` | the code, six ASCII digits (6 bytes, as PAIRING.md) |
   | `qr: 1` | the code's six ASCII digits followed by the QR secret's 16 raw bytes (22 bytes) |

   `qr` with any value but the integer `1` makes `pair_start` malformed. Nothing else changes: the
   generator's zero padding follows PRS's length by PAIRING.md's formula (`z` is 95 for the
   22-byte form), and `qr` is not in ADa, since a `qr` stripped or added on the path makes the
   two passwords differ and the exchange fail at `Ta` or `Tb`, which costs the code (rule 1) and
   nothing else.

   What it buys: an exchange that uses the QR secret gives someone on the path no useful guess,
   where the code alone gives one in a million a side. It does not close the typed path: while
   a code is up, anyone who guesses it may still try one `pair_start` without `qr`, with the same
   one in a million as before, and rule 1 then drops the code.

New errors:

| `error` | In | When |
|---|---|---|
| `known` | `pair_done`, `pair_confirm` | the other side's id is already one of this machine's peers' (bar the replacement in item 4), or this machine's own |
| `full` | `pair_answer` | the host reached 32 peers while this code was up; the code is dropped |

A host with 32 peers shows no code, and a requester with 32 does not start. That holds when one
of the 32 is an entry a new pairing would replace (a lost `pair_done`, or the one migrated from
1.4.x): the user removes a peer first. A known limit, left as it is. Pairing versions 2
and 3 never pair: a 1.5.0 requester shown a `pairing: 2` beacon says the other machine runs an
older Beamer before sending anything; a 1.5.0 host answers a `v: 2` `pair_start` with `version`
and drops its code; a 1.4.3 requester shown a `pairing: 3` beacon says the versions differ. This
protects a 1.4.3 machine from having its one pairing overwritten by a 1.5.0 requester that could
not then use it.

After pairing, each side's peer entry holds the other's `id`, `name`, `platform` and `port` as
the exchange proved them, the token, `paired_at`, `linked` false, `send` and `allow_drive` true
(for a phone, as section 5 says), `side` empty, and `host`: the requester saves the address it
reached the host at, and the host the address `pair_start` came from, unless the requester's
`port` is 0.

### Either end

Every desktop both announces and discovers. Each sends a beacon every 2 seconds to UDP 24821
while it runs, with `pair` and `id` only while a code is up, and each keeps the list of machines
it hears. Any desktop can show a code (and be the host) or enter one (and be the requester).

**Finding a peer whose address changed.** Only entries with `host_pinned` false follow beacons.
A chosen address, including a legacy saved address whose provenance is unknown, is never
replaced automatically. If it changes, edit the destination or pair again.
When the link to an eligible peer with `send` true has been down
for 10 seconds, a desktop tries a link at the source address of a beacon carrying that peer's
exact name, at the peer's saved `port`, and saves the address only once that link authenticates.
It never tries a beacon with another name, nor one whose `id` is not the peer's; one at another
paired machine's saved address it tries after the rest, since two machines may have swapped
addresses. With several such beacons it tries them in turn. It tries at most one address per peer every 30 seconds,
and shows nothing when a try fails. A forged beacon can therefore cost one failed connection attempt every 30 seconds, never
a saved address and never a message that prompts the user to pair again.

### Pairing over TCP, from a code

Broadcast does not cross subnets or VPNs, and an iPhone needs an entitlement Apple grants on
application to send or receive it. So a host also accepts the exchange over TCP, on port 24821,
while a code is up and only then.

- **Framing.** Each message is a 4-byte big-endian length, 1 to 1024, then the same JSON object a
  datagram would carry, `beamy: 1` included. The desktops write it compact, with every character
  outside ASCII escaped as `\uXXXX`; a receiver accepts any spelling of the same JSON, since the
  exchange binds the decoded name and id, never these bytes.
- **Order.** The requester connects. The host sends its `beacon` at once (with `pair` and `id`);
  the requester checks it says `pairing: 3` and sends `pair_start` with that `pair`; the host
  answers `pair_answer`; the requester sends `pair_confirm`; the host sends `pair_done` and
  closes. A side that refuses sends its refusal first (`pair_answer` or `pair_done` with
  `ok: false`, or `pair_confirm` with `tag: ""`), then closes. Anything out of order, or a second
  `pair_start`, closes the connection with nothing sent.
- **Limits.** A connection has 10 seconds from being accepted to finish. The host holds at most
  four such connections at once and one per address, on the same terms as the link's handshakes.
  The requester's connect times out after 3 seconds.
- **One exchange per code, across both transports.** The UDP and TCP paths share the one pairing
  host, so rule 1 holds whichever way the first `pair_start` came. Rules 2 to 10 hold unchanged;
  the requester's memory of failed codes (rule 3) covers codes it sent either way.
- **The exchange under way is left alone.** Once a `pair_start` has bound the code, the host
  takes `pair_confirm` only from the address that `pair_start` came from (over TCP, only on its
  connection), and ignores any other without an answer; and the connection that bound the code
  is never the one a new connection replaces.
- **Checking and storing are one step.** A machine may host one pairing and request another at
  once. Each side makes its `known`, key id and 32-peer checks and writes its entry under one
  lock shared by both roles, so two pairings finishing together cannot pass 32 peers or leave two
  entries with one id. The host answers a count reached since `pair_start` with `pair_done`,
  `ok: false`, `refused`.
- **The fixed answer time** of 50 milliseconds applies as it does over UDP.

**The code on the screen.** While a code is up, each desktop's pairing sheet shows it as six
digits with this machine's address, and as a QR code of this text:

```
beamer://pair?host=<address>&port=<port>&code=<code>&k=<secret>
```

- `host` is a dotted IPv4 address, since the link is IPv4 only: the machine's address in a private
  range (10/8, 172.16/12, 192.168/16) when it has one, preferring the interface of its default
  route, and otherwise the default route's.
- `port` is 24821 in decimal. It is carried so a later version can move it. A number has one
  spelling, decimal digits with no sign and no leading zero, and so has each octet of `host`.
- `code` is the six digits.
- `k` is the code's QR secret as `b64`: exactly 22 characters, one spelling (Encodings).
- The four keys come in that order, lower case, each once, with nothing else. A reader refuses
  any other text, a QR without `k` included. The text is read as it is, with no percent-decoding.
  The pairing sheet never shows `k` as text.

A desktop can pair the same way by typing an address and a code: "Pair by address". That path
has no QR secret and sends no `qr`.

A phone that scans the QR of a desktop it is already paired with (the `id` in the host's TCP
beacon is a peer's) does not pair: it closes the pairing connection, tries its link at that
address, and saves the address once the link authenticates. That needs someone at the desktop to
show a code; finding a moved desktop without that (Bonjour, say) is left to the phone apps.

## 7. Keys

### Names

A key travels as `key`, a name, in `keydown` and `keyup`:

- **A character key** sends the character its layout types, as a string of exactly one code
  point, with Shift applied: `"A"` with Shift down, `"a"` without. While Command, Control or Alt
  (not Shift) is held, it sends the key's own unshifted character from its layout instead, so
  Option-V on a Mac is `"v"` and not `"√"`, and a German keyboard's Command-Z is `"z"`. Numpad
  keys use the separate keypad names below. Windows commits dead-key compositions through
  `text`, without a physical base key. A held base key repeats its own character and the hook
  swallows its release. For peers without `text`, a single printable character travels as
  `keydown` and `keyup` without `us`.
- **`us`** is sent beside a character: the unshifted, lower-case character the same key position
  types on a US layout, for a receiver whose layout cannot type `key`. A key with no US
  character (on a JIS keyboard, say) sends none.
- **Any other key** sends one of these names:

  | Group | Names |
  |---|---|
  | Modifiers | `shift`, `shift_r`, `ctrl`, `ctrl_r`, `alt`, `alt_r`, `cmd`, `cmd_r`, `caps_lock` |
  | Input method | `hangul`, `hanja` |
  | Editing and movement | `backspace`, `tab`, `enter`, `esc`, `space`, `delete`, `insert`, `home`, `end`, `page_up`, `page_down`, `left`, `right`, `up`, `down` |
  | Function | `f1` to `f24` |
  | Windows keys | `menu`, `print_screen`, `pause`, `num_lock`, `scroll_lock`, `browser_back`, `browser_forward`, `browser_refresh`, `browser_stop`, `browser_search`, `browser_favourites`, `browser_home`, `mail`, `media_select`, `launch_app1`, `launch_app2` |
  | Media (`media_keys`) | `volume_mute`, `volume_down`, `volume_up`, `media_next`, `media_prev`, `media_stop`, `media_play_pause`, `brightness_up`, `brightness_down`, `mic_mute` |
  | System actions | `search`, `spotlight`, `dictation` |

  Keypad keys use `numpad_0` through `numpad_9`, `numpad_decimal`, `numpad_add`,
  `numpad_subtract`, `numpad_multiply`, `numpad_divide`, `numpad_enter`, `numpad_equal`
  and `numpad_separator`. These preserve physical identity, including with Num Lock off;
  the receiving machine's lock state determines the key's action. Both peers need the keypad
  fix; older receivers drop these unknown names. Main Return remains `enter`.
  `hangul` and `hanja` are HID Lang1 and Lang2. On a JIS Mac they share the Kana (`0x68`) and Eisu
  (`0x66`) keycodes; on Windows they share VK_KANA and VK_KANJI. A Japanese keyboard's Kana key
  therefore travels as `hangul`, which is accepted because it lands on the same Windows VK.
- **`keyup`** carries the same `key` and `us` as the `keydown` it releases, even if Shift changed
  in between. Auto-repeat is more `keydown`s with no `keyup` between them. `caps_lock` is sent as a
  `keydown` and a `keyup` together on each press. `hangul` and `hanja` use the same tap rule: each
  physical press sends both messages, and the physical release sends nothing.
- **On the receiver**, `ctrl` is Control, `alt` is Option or Alt, and `cmd` is Command on a Mac,
  the Windows key on Windows and Super on Linux. It types a character as given, pressing or
  releasing Shift around it as its own layout needs, and falls back to `us` when its layout has no
  key for the character. A name it cannot press is dropped; a receiver without `hangul` or `hanja`
  drops them in the same way as any unknown name.
- **Caps Lock** is each machine's own, and a `caps_lock` press turns over the lock of the machine
  it is typed on. What that does to a letter depends on the `caps_case` capability:
  - **Both ends say `caps_case`.** The sender works out each letter's case from the lock its
    Caps Lock presses ask for: its own lock as its input leaves, turned over once by each
    `caps_lock` press it sends (a held key is one press), until its input comes home or moves to
    a peer without the capability. The receiver types the letter in the case it arrives in,
    whatever its own lock. So Caps Lock pressed on the sender's keyboard changes the case typed,
    on whichever machine the input is.
  - **Either end does not.** As before the capability: the sender names a letter with its own
    lock, which on a Mac or a Windows PC the presses it sends on do not move, and a receiver may
    type a plain key with its own lock applied on top. Neither end then acts on the other's
    `caps_case`.
- **A phone** has no physical keys to map. It shows a modifier row named for the platform it is
  driving and sends names directly: Command-C to a Mac is `keydown cmd`, `keydown "c"` with `us`
  `"c"`, `keyup "c"`, `keyup cmd`.

### Which physical key sends which name

The machines fall in two families: the Mac (`macos`, `ios`), and the PC (`windows`, `linux`,
`android`, and any unknown platform). Between two machines of the same family every key goes out
as itself. Between the two families, the sender applies its user's saved style:

| Physical key on the sender | Same family | Across, Semantic (the default) | Across, Positional | Across, Mac keyboard layout (PC sender only) |
|---|---|---|---|---|---|
| Mac Control | `ctrl` | `cmd` | `ctrl` | — |
| Mac right Control | `ctrl_r` | `cmd` | `ctrl` | — |
| Mac Command | `cmd` | `ctrl` | `cmd` | — |
| Mac right Command | `cmd_r` | `ctrl` | `cmd` | — |
| Mac Option | `alt` | `alt` | `alt` | — |
| Mac right Option | `alt_r` | `alt` | `alt` | — |
| PC Control | `ctrl` | `cmd` | `ctrl` | `ctrl` |
| PC right Control | `ctrl_r` | `cmd_r` | `ctrl_r` | `ctrl_r` |
| PC Windows or Super | `cmd` | `ctrl` | `cmd` | `alt` |
| PC right Windows or Super | `cmd_r` | `ctrl_r` | `cmd_r` | `alt_r` |
| PC Alt | `alt` | `alt` | `alt` | `cmd` |
| PC right Alt or AltGr | `alt_r` | `alt_r` | `alt_r` | `cmd_r` |

- Semantic makes the everyday shortcuts line up: Command-C on a Mac arrives as Control-C on a PC,
  and Control-C on a PC as Command-C on a Mac. Positional keeps each key in its place. Mac keyboard
  layout maps a PC keyboard's modifiers to the corresponding Mac keys by their positions.
- The Mac's rows across families are 1.4.x's `DEFAULT_KEY_MAP` and `LEGACY_POSITIONAL_KEY_MAP`
  as they stand, sides folded. The PC's are Windows' capture names and 1.4.x's `POSITIONAL_SWAP`.
  Same family is new: the Mac as itself with its sides kept (the first design named the folded
  positional map), and Windows' capture swapped back, since the Windows receiver presses the Windows key for
  `cmd`.
- The saved style is the Mac's `key_map` (a style name, or a map a user wrote by hand, which
  applies across families only) and Windows' `modifier_style`. Both survive the migration. A
  Linux app keeps `modifier_style` as Windows does.
- The PC keeps `modifier_style` locally; it is not sent to peers or shared by Same on all machines.
  Key messages contain only the resulting key names, which older peers already understand. A
  settings file without this field defaults to Semantic.
- A Linux sender reads keys by evdev code: `KEY_LEFTCTRL` and `KEY_RIGHTCTRL` are PC Control,
  `KEY_LEFTMETA` and `KEY_RIGHTMETA` Windows or Super, `KEY_LEFTALT` Alt and `KEY_RIGHTALT` right
  Alt or AltGr. A Linux receiver presses the same codes for the same names.

## 8. Zones

A zone is part of this machine's screen that leads to one peer:

The local `ssh` action opens an SSH terminal from an edge, corner or shortcut on this computer.
It is local-only and is never sent in `arrangement`.

```json
{"peer": "<b64>", "kind": "edge"}
{"peer": "<b64>", "kind": "part", "parts": ["start", "middle"]}
{"peer": "<b64>", "kind": "corner", "corner": "top_right", "edge": "right"}
{"peer": "<b64>", "kind": "notch"}
```

Any zone may also carry `"off": true`, which keeps it in the list and out of use. `peer` is `""`
only for the entry migrated from 1.4.x, which never links. A zone never names a phone.

- **Which edge a zone crosses.** An `edge` zone is the whole of its peer's `side`, and a `part`
  zone is some of its thirds (`start`, `middle` and `end`, top to bottom or left to right), so
  changing the side moves them. A `corner` zone names its corner and the edge it counts as
  crossing, one of the two that corner touches. A `notch` zone is the Mac's notch and crosses the
  top edge. These are 1.4.x's rules: its corner and notch could lead to the PC through an edge
  other than the one facing it, and a zone keeps that. The migration never changes where a
  pointer lands, so it writes what 1.4.x did: a Mac's corner zone crosses by the corner's own
  left or right edge whatever the side (the way home, which is not a zone, uses the side), and a
  PC's corner zone crosses the side (1.4.x built its corner push with the return edge), or the
  corner's own left or right edge while no side is set. An app with no control for a corner's
  edge writes the same again on every save.
- **Where the pointer lands.** At the peer's edge opposite the one crossed, at the fraction along
  it where the pointer left. A `corner` zone lands at the end of that edge nearest the corner: 0.0
  for a top or left end, 1.0 for a bottom or right one.
- **What they measure.** The thirds and corners are measured as 1.4.x measures them
  (`return_edge.py`): a third against the display the pointer is on, a corner in an 8-pixel box
  that wins over the edge it sits in.
- **Order and overlap.** Corners are checked first, then edges, then parts, then the notch, and the
  first that holds the pointer wins. Apart from a corner inside an edge, two zones in use never
  cover the same stretch: the settings refuse a list where they would, and an `arrangement` that
  would make two overlap is applied and turns the clashing zones for the sender `off`, with a
  notice naming both machines. The exception is a machine with no link up at that moment, in
  either direction: its clashing zones are set aside instead (`off` and `"aside": true`), with a
  notice saying it is not connected, and the same holds when the user gives a machine a side or a
  way on the Crossing page, which then offers no thirds of a side held only by such a machine. A
  machine that is only asleep must not lose its layout: when it links, a zone set aside is put back
  in use, unless another zone in use covers that stretch, when it stays `off` like any other clash.
  Only a machine whose link reports that it no longer has this pairing (section 2, initiator step
  3) keeps its zones `off` for good, and the app says so in its window, not only in its log. Any
  edit of the zone by the user clears `aside`. An edge, part or corner zone that the Crossing page turns off
  also carries `"page_off": true`, scoped or unscoped; layout compilation keeps the contact off until the
  page turns that way back on, including when display metadata is absent. The mark leaves with a contact
  the tile has left. Thirds picked on the page are kept as `"page_parts"` on the peer's unscoped
  `part` zone, and each contact layout compilation writes keeps the thirds it touches as
  `"contact_parts"`; a contact crosses only by the picked thirds it touches, all three being the whole
  edge. Both are local marks: no new message, capability or protocol version.
  A zone's stretch is its peer's `side` for an `edge` zone, the
  chosen thirds of it for a `part` zone, and the corner for a `corner` zone; the `notch` is a
  stretch of its own, which only another `notch` zone covers: it fires on a dwell and 1.4.x let
  it stand beside the edge, but a Mac has one notch, so it leads to one machine. 1.4.x let the
  edge and the thirds both be on, where the edge covered the thirds, so the migration and a
  save of those methods write the thirds `off`. Two machines may share one side by thirds.
- **Every machine starts with its whole edge.** Pairing gives the new machine an `edge` zone,
  and so does an `arrangement` for a machine that has no zone yet, and so does reading a
  settings file in which a paired desktop has none (pairing made no zones before 1.5.0-beta.5).
  On a Mac with one desktop machine paired and no side for it, Beamer holds `right` unstamped and
  with no author, as the Crossing page shows, so the edge crosses from pairing and a side either
  machine chooses wins over it.
  An `edge` zone whose side another zone in use already covers is written `off`, so the file
  stays one the settings accept. A machine with a side and no way in, because another machine
  holds that side, is named on the Crossing page with the machine that holds it.
- **A drawn crossing.** The Crossing page may keep, on a peer's own entry, a path the user drew
  on one of this machine's displays: `"drawn": {"display": <key or null>, "path": [{"side",
  "span": [low, high]}, ...]}`, each piece a stretch of one edge as a fraction along it, top to
  bottom or left to right, so one path may wrap a corner (`core/drawn.py`). While Edge is on it
  stands in for the contact's thirds and the wrap-around sides: compilation writes one `edge` zone
  per piece with that `side`, `display` and `contact_span`, marked `"drawn": true`, landing through
  the contact on that edge when there is one and otherwise as a wrap-around side lands. Its stretch
  is exactly its span: another machine's thirds and wraps keep out of the thirds it crosses, and a
  second drawing gives way where the first lies. Picking other thirds or sides, or Clear, removes
  it; a display that has gone leaves the page's ways. It is local like every zone: not in the shared
  ways (section 10) and in no message, and a machine without it ignores the key.
- **A peer with no zones** can still be reached by the shortcut and the menus.
- **The same list, both ways.** A machine's zones are where its own pointer crosses when its own
  hardware drives, and where a driven pointer is sent onward or home (section 5).
- **Never shared.** Zones and the direction switches belong to the machine that has them, and no
  message carries them. Only a pair's `side` is kept in step between the two, by `arrangement`.

**`arrangement`** says which of the sender's edges faces the receiver: `{edge, set_at, by}`.
`edge` is `left`, `right`, `top` or `bottom`; `set_at` an integer of unix seconds; `by` the
machine that made the change. The receiver sets its own `side` for the sender to the opposite
edge, and stores `set_at` and `by` as `side_set_at` and `side_by`, when the message is newer
than what it holds: a higher `set_at`, or the same `set_at` and the larger `by` compared as
bytes. It ignores one whose `set_at` is more than a day ahead of its own clock, or above
2^53 - 2. A change made here is stamped with the current time, and never lower than the stamp
held plus one. A side is never cleared by message. A machine with three peers keeps three sides,
each settled with that one peer.

`arrangement` may also carry **`way_back`**, a boolean: whether the sender has a zone in use, and
able to fire (an `edge` or `part` zone of a side that is set, a `corner` or a `notch`), that leads
to the receiver. The sender includes it every time it sends an `arrangement`: when the link comes
up, when it changes that machine's side or zones, and, once it has applied an `arrangement` from
that machine, in answer, so the machine that set the side learns at once that it was taken but
leads nowhere. The receiver keeps the last one it was told as `way_back` on the sender's entry,
whether or not the side in the same message was newer, and its Crossing page names the sender as
having no way back while it is `false`. An answer is sent only after an `arrangement` that changed
something here, so two machines never answer each other in turn. A version 6 machine from before
1.5.0-beta.5 ignores it, as it ignores any unknown key (Encodings).

With `way_back` false, `arrangement` may also carry **`way_back_by`**, a machine id: the machine
whose zone in use already covers the sender's side for the receiver, which is why the sender's own
zone there was turned `off` (Every machine starts with its whole edge, and Order and overlap). The
sender includes it whenever one such machine holds that side, the first in its zone list when
several do, and never with `way_back` true or absent. The receiver keeps it as `way_back_by` on the
sender's entry beside `way_back`, and drops it whenever an `arrangement` from the sender carries
`way_back` without it; one that is not a valid id, or is the receiver's own, is ignored as if
absent. With it, the receiver's Crossing page says which machine is in the way ("Bee has Sea on its
left too"), naming it by its own entry for that id and as another machine when it has none. A
version 6 machine from before 1.5.0-beta.5 ignores it, as it ignores any unknown key (Encodings).

**From 1.4.x's settings.** The migration turns the one pair's ways across into zones for its one
peer, one of each kind, with `off` set for each method that was not on: an `edge` zone; a `part`
zone with the saved thirds, `off` as well when the edge is on; a `corner` zone with the saved
corner, crossing the edge the rule above gives; and, on the Mac, a `notch` zone.
`shortcut` in the methods sets the machine's `shortcut`. So the one-machine Crossing page turns a
way across on and off by `off`, and finds the thirds and corner it had.

## 9. The round trip

Every `ack` says how long the responder held it:

| Field | |
|---|---|
| `seq` | the highest `seq` dealt with on this link, 0 before any |
| `held_us` | integer microseconds from dealing with that `seq` to sending this `ack`, 0 to 2^31 - 1; the sender clamps to that range |
| `locked` | `true` while Windows clears its lock screen and drops input; absent otherwise |

- An initiator ends the link on an `ack` that is malformed, whose `seq` goes backwards, or whose
  `seq` is higher than any it sent: the stream cannot be trusted.
- An `ack` whose `seq` is higher than the last one gives one sample:
  `round trip = (now - when that seq was sent) - held_us`, and 0 if that is below 0. An `ack` that
  repeats a `seq` gives none, and carries `held_us: 0`. The owner measures every link that
  carries its input, a phone included.
- **When the responder acknowledges**, timed from the last `ack` it sent on that link: input dealt
  with 15 ms or more after it is acknowledged at once; input dealt with sooner is acknowledged 15
  ms after it, in one `ack` for everything up to then; and with no input, an `ack` goes 0.4
  seconds after the last, as a heartbeat (2 seconds on a quiet idle link, below). 1.4.x held every
  `ack` 15 ms, so its figure read up to 15 ms high; with `held_us` the figure is the network and
  the injection, whatever the timer.

**Quiet idle links** (`idle_quiet_v1`, 1.6.0-beta.22). Every idle message wakes a reader and a
writer on both machines, and an idle desktop pair used to exchange about 13 a second. When both
first frames carry `idle_quiet_v1: true` (desktops only; phones never send it), a link turns quiet
once 10 seconds pass with no message but `ping` and `ack` in either direction. Quiet, the
responder's heartbeat `ack` goes every 2 seconds, and each end sends its `ping` and response probe
every 3 seconds; an echo still answers each probe at once. The first other message either way
(input, clipboard, settings, anything) ends quiet at once on the end that sends or receives it:
the full rates return, and a probe already scheduled further off comes forward to a second away.
No message type is new, and a peer that did not send the field gets the full rates and the old
limits both ways, so 1.5.x and earlier 1.6.0 betas see no change.

A reader cannot see exactly when its peer turned quiet, so the silence it allows depends on when
that silence began. A silence that would end more than one second before the link could turn quiet
(10 seconds after the last real message either end saw) keeps the full limit, 2 seconds for an
initiator and 2.5 seconds for a responder; any later one gets the quiet limit, 4 seconds for an
initiator and 5 seconds for a responder. A real message during a silence starts the full limit
again from that message. So while a link carries input, and for the 6.5 seconds after it, loss is
detected exactly as before, the 1.5-second unacknowledged-input rule included; only a link idle for
10 seconds or more takes up to 4 or 5 seconds to notice a peer that went silent. A peer that
closes or resets the connection is noticed at once either way.

**The jitter window's inputs.** Each initiator link keeps its samples, with the time each was
taken, for the last 30 seconds while it carries input. From them the app shows the median and
the spread and decides on the warning (Open questions, 4). It logs, every 60 seconds while input is
on that link, the count, the median, the 95th percentile, the largest and the mean `held_us`, so a
report can be read from the log.

## 10. Text and shared settings

**`identify_screens`** briefly labels the recipient's physical displays with the numbers shown
on the sender's Crossing map. Both ends advertise the optional `identify_screens` capability;
older peers receive no request. Wire version 6 is unchanged.

```json
{"type":"identify_screens","data":{"displays":{"0":2,"1":1}}}
```

`displays` contains one to sixteen syntactically valid display keys with unique integer labels
from 1 to 16. Structurally invalid requests are ignored. If the supplied key set differs from
the recipient's current display keys, the recipient replaces the supplied labels with numbers
for all its current displays. Labels use each machine's top-to-bottom, left-to-right map order.
The receiver shows click-through, non-activating overlays for three seconds, without changing
input ownership, saving settings or relaying the request. This is a control message, without
an input sequence number or acknowledgement.

**`text`** is a string the receiver types as it stands, for a phone's keyboard, where naming each
key would lose accents and emoji. The receiver advertises `text` only if it can type any Unicode
text.

- At most 4096 bytes as UTF-8. A longer one is dropped whole, and acknowledged.
- `\n` is typed as Return and `\t` as Tab. Every other character from U+0000 to U+001F, and U+007F
  to U+009F, is dropped.
- It is typed as characters, not keys, so the receiver's layout and any modifier the sender has
  down play no part. A sender does not send `text` while it holds a modifier on that link.
- It carries a `seq` and is acknowledged like any input.

There is no preedit/composition, selection, range replacement or grapheme-deletion operation.
Senders keep provisional composition local and send committed text. Backspace and cursor keys
are interpreted by the target application; one key event need not delete or move over one
extended grapheme cluster. Receivers do not normalise text or infer a target document's ranges.

The current Wayland EIS injector can only type characters in the desktop's keymap, so it does
not advertise `text`. Windows, macOS and X11 retain it. Ordinary key input and shared clipboard
capabilities are independent of `text`.

**`settings`** is Same on all machines: 1.5.0's Same on both machines, extended from one peer to
every peer.

```json
{"type": "settings", "data": {
  "on": true, "set_at": 1790000000, "by": "<b64>",
  "crossing": {"resistance_px": 120, "block_while_dragging": true, "shortcut": true,
               "trigger_key": "alt_r", "shortcut_goes_to": "last", "trigger_style": "double_tap", "double_tap_ms": 300},
  "design": {"glow_style": "glow", "glow_colour": "colourful", "effect_length": "normal",
             "effect_size": "medium", "effect_pace": 1.0, "effect_size_fraction": 0.045,
             "frame_rate": "display", "shortcut_arrival": true, "shortcut_arrival_style": "match"},
  "groups": ["crossing", "design", "shortcut", "names"],
  "stamps": {"trigger_style": [1789990000, "<b64>"], "glow_colour": [1790000000, "<b64>"]},
  "names": {"<id>": {"label": "Studio", "set_at": 1790000000, "by": "<b64>"}}}}
```

- `on` is a boolean, `set_at` an integer of unix seconds, `by` the `b64` id of the machine that
  made the change, or `""`. A sender always sends all three. A receiver reads a missing `by` as
  `""`, and also reads a `by` spelt in standard base64 with padding, as the desktops do; a
  message missing `on` or `set_at`, or with any of the three of the wrong type or not an id, is
  malformed and ignored whole. The receiver validates this envelope before reading `design_sync`,
  so a malformed outer field drops the optional Design state with the rest of the message.
  `crossing` and `design` are objects, present only when `on` is
  true; one that is absent or is not an object brings no values, and the message stands.
- `groups` is an optional array of `"crossing"`, `"design"`, `"shortcut"` and `"names"`.
  Its order is Crossing, Design, Shortcut, Names. A local group-picker change sets `on` true
  exactly when at least one group is selected. A legacy 1.5.0–1.5.1 state may change `on` while
  preserving this machine's group selection; that on/off state is forwarded unchanged. Crossing carries resistance and drag protection; Design carries
  design values; Shortcut carries the switch, trigger and destination; Names carries `names`.
  Values for unselected groups are ignored. Without `groups`, a 1.5.0–1.5.1 state keeps its old
  on/off behaviour and applies values only to groups selected locally. It never changes a local
  group selection; with none selected, its `on` true selects every group, as turning it on locally
  does. Older peers ignore `groups` and continue applying their known Crossing and
  Design keys. `layout` is independent of groups and always travels to peers advertising `layout`.
- `names` is an optional object, present only when `on` is true and Names is selected when `groups`
  is present. Each key is a machine id and each
  value is `{label, set_at, by}`: `label` is a trimmed string of at most 64 code points, including
  the empty string; `set_at` is an integer of unix seconds and `by` is the `b64` id of the machine
  that changed it. An invalid entry is ignored without dropping other names or settings. Each id's
  entry is accepted independently when its stamp is newer than the one held for that id: a higher
  `set_at`, or the same `set_at` and the larger `by` as bytes. The clock bounds above apply to each
  entry. A receiver writes a name for its own id to its local `name`; another known id updates that
  peer's optional `label`. Unknown ids are ignored. With `on` false, `names` is ignored. Older peers
  ignore this optional member.
- **Each value stands alone.** Unlike every other message, a value in `crossing` or `design`
  outside the table below, or one this receiver cannot hold (an effect it does not have), is
  left out and the rest still applied, and the message is not malformed for it; an unknown key
  is ignored. Whether a message's state is newer is decided by `set_at` and `by` alone, and each
  value's by its own stamp: one with values left out still wins, takes its stamps, and is sent on
  as it came.
- The values:

  | Key | Allowed |
  |---|---|
  | `resistance_px` | integer 0 to 2000 |
  | `block_while_dragging`, `shortcut`, `shortcut_arrival` | boolean |
  | `trigger_key` | a key name from section 7 that is not a character, a media key, `browser_back`, `browser_forward`, `backspace`, `tab`, `enter`, `esc`, `space` or `print_screen` |
  | `shortcut_goes_to` | `"last"`, `"next"` or `"ticked"`; absent means `"last"` |
  | `trigger_style` | `"double_tap"` or `"hold"` |
  | `double_tap_ms` | integer 50 to 2000 |
  | `glow_style` | `"glow"`, `"beam"`, or an effect id from `effects.py` |
  | `glow_colour` | `"signal"`, `"colourful"`, `"ocean"`, `"sunset"`, `"mono"`, or a colour pack id from `effects.py` |
  | `effect_length` | `"short"`, `"normal"` or `"long"` |
  | `effect_size` | `"small"`, `"medium"` or `"large"` |
  | `effect_pace` | number 0.25 to 2.5; when valid it takes precedence over `effect_length` |
  | `effect_size_fraction` | number 0.02 to 0.08; when valid it takes precedence over `effect_size` |
  | `frame_rate` | `"display"`, `"half"` or `"quarter"`: each machine plays at its own display's refresh, or a half or a quarter of it; 1.5.3 and later, absent from older peers, which leaves the receiver's own; an unknown value is dropped |
  | `shortcut_arrival_style` | `"match"`, `"locator"`, or an effect id from `effects.py` |

  The optional numeric fields are also sent in `design_sync.values`. If absent or invalid, a new
  peer converts the legacy preset to its corresponding slider stop: Short 0.5, Normal 1.0, Long
  2.0; Small 0.03, Medium 0.045, Large 0.06. The legacy preset fields always contain the nearest
  preset for the numeric value, so 1.5.0–1.5.2 peers ignore the new keys and keep a usable setting.

- Shared: the crossing's feel (resistance, the drag guard, the shortcut, its key and where it goes) and the
  Design page. Never shared: zones, `side`, the direction switches, the Mac's notch look and
  haptics, and appearance. Version 5's `methods`, `edge_parts` and `corner` are zones now and
  leave the message, and with them goes 1.5.0's mirroring of the corner.
- `shortcut_goes_to` is optional. Beamer 1.5.0 to 1.5.2 ignore it and keep Last machine.
- **Painted zone registers** are an optional desktop extension negotiated by
  `desk_zone_registers_v1`, in addition to `profiles`. A capable sender puts each profile's
  `zone_registers` and `notch_registers` in its desk state and omits the aggregate `zones` value.
  Each zone id has its own `{value, set_at, by}` register; a removed zone is retained as
  `{value: null, set_at, by}`. Each `(computer, display)` notch has the same independent register;
  an off notch is a live value with `job: null`. A receiver validates each register on its own and
  merges by the existing desk order: higher `set_at`, then greater `by` bytes. Equal stamps use a
  canonical value tie-break, with a tombstone greater than a live value. The visible zone document
  is projected from live values, then applies the usual bounds and overlap validation. Peers without
  this capability receive the legacy aggregate `zones` snapshot and no object registers. A receiver
  migrates a legacy snapshot into object registers at that snapshot's stamp; missing ids become
  tombstones against ids already held. Versions without this capability ignore both new members.
- **Newer wins**: a higher `set_at`, or the same `set_at` and the larger `by` as bytes. This
  replaces the Mac winning a tie, since there may be no Mac. A `set_at` more than a day ahead of
  the receiver's clock, or above 2^53 - 2, is ignored. The outer stamp decides `on` and `groups`.
- **Each value has its own stamp** (1.5.2). `stamps` is an optional object, present only when
  `on` is true, with one `[set_at, by]` per value sent, stamped when a person changed that value
  on that machine, whether Same was on or off. A receiver takes a value only when its stamp is
  newer than the one it holds for that key, by the rule above, and keeps that stamp with it. So
  an edit carries only what was changed, and a value the sender missed or never set cannot
  overwrite a real choice elsewhere. Before 1.5.2 the whole state travelled under the outer stamp:
  rc14 (10-10-2026) showed one machine's edit rewriting seven of another's values. A value held
  without a stamp of its own counts as stamped with the state it came in. That is every value of
  a peer that sends no `stamps`, so a 1.5.0 or 1.5.1 peer behaves as it did against its own kind.
  A fresh machine's values hold `[0, ""]`, so it adopts the group's and never sends its defaults
  over anyone's. A stamp for a key not sent is ignored; one may be later than the outer `set_at`, since a value
  changed while its group was off is stamped then, and is bounded by the same day-ahead rule. The
  receiver seeds its own unstamped values once, from its outer stamp, and stores them; later
  changes to the outer stamp (on, off, the groups) never restamp a value.
- **Answering.** A receiver that holds a newer value than one in the message sends its own state
  to its peers, or the sender, having taken nothing from its own message, would never learn it.
  A receiver that holds no newer value sends nothing back, so the exchange stops. A peer from
  before 1.5.2 takes only a whole state newer than its own, so it ignores an answer whose outer
  stamp equals the state it just sent; it learns the newer value at the next change made on a
  1.5.2 machine with Same on. A value kept back over a trigger clash is not taken, so a message
  carrying only that is not sent on.
- **From and to whom.** A machine takes `settings` only from a peer whose capabilities list
  `settings`, and sends its state to every such peer after each handshake and on every change. One
  that takes a newer state, or any newer value, sends the message on, unchanged, to every other
  such peer it has a link to. One that takes nothing does not send it on, so it stops. Turning it
  off travels the same way.
- A change made here is stamped with the current time, and never lower than the stamp held plus
  one, so a change on a machine whose clock is behind still wins.
- Each settings file keeps its group selection and one local `same_before_sync` snapshot. Before
  an accepted incoming update changes local shared values or the selection, save the previous
  selection and affected values. The snapshot expires after 30 days, is replaced by the next
  accepted change, and is never sent. Name entries follow the accepted group policy even when an
  older outer stamp carries newer per-entry names. Updates that change only stamps do not replace
  the snapshot. Revert restores saved values, clears the snapshot, stamps the restoration as a new
  local change and announces it under the current group selection, keeping sync on. A
  selection-only update records `selection_only` in the local snapshot: Revert restores the
  previous selection while keeping the current values. Restored names and direct Design
  advertisements receive fresh stamps too. Group selection and snapshots are never key-mapping
  policy; each system keeps its own mapping.

**Follow a machine's design.** Each machine's Design page has **Match design with**: None, or one
paired machine advertising both `settings` and `design_sync`. The selection is local; there is no
group object and the selection is never sent. Only machines linked now are listed, plus the one
followed while it is away; with none, the page says so in one line. A linked machine that does not
advertise `design_sync` is shown unavailable with “Needs beta.6 or later”. Eligibility is the
capability alone; the `app` version string is never compared.

The optional `design_sync` member is independent of `on`. A capable machine sends its own current
Design state to each directly linked capable peer after link-up and whenever its Design changes,
even while Same on all machines is off. The state is:

```json
{"type":"settings","data":{"on":false,"set_at":1790000000,"by":"<b64>",
  "design_sync":{"set_at":1790000001,"by":"<b64>","values":{
    "glow_style":"glow","glow_colour":"colourful","effect_length":"normal",
    "effect_size":"medium","effect_pace":1.0,"effect_size_fraction":0.045,"frame_rate":"display",
    "shortcut_arrival":true,"shortcut_arrival_style":"match"}}}}
```

`design_sync` is a complete independently stamped Design state. Its `set_at` and `by` use the
newer-wins ordering and clock bounds above. Values are validated individually; unsupported keys or
values are ignored. Missing `effect_size` means `"medium"`; its wire type is string and allowed
values are `"small"`, `"medium"` and `"large"`. `effect_pace` and `effect_size_fraction` are
optional numbers with the bounds and preset fallback described above. Same on all machines has precedence: the follow
selection stays set but does not apply while Same is on. A newer state from the selected machine
applies to this machine's Design only when its stamp is newer than this machine's own Design stamp.
The follower keeps the leader's `set_at` and `by`, so an announcement carries the same stamp through
a chain (C follows B, B follows A) and both sides of a mutual follow converge on the newest state
when their initial announcements cross in flight. If applying a state leaves every Design value
identical, it is not a change and nothing is announced; the newer stamp is still kept locally, so an
older state cannot replace it.

In 1.6, Match design with also carries the validated Crossing resistance and drag-protection values in
`design_sync.values`. Optional `design_sync.crossing` maps up to 32 paired desktop IDs to
`{side, edge, thirds, edges, corners}`: a facing side or empty string, an edge boolean, a
non-empty list of selected thirds, and lists of explicit edges and corners. Lists contain unique
known values. Invalid snapshots are ignored without discarding valid visual settings. No peer
permissions, connection details, drawings or device-local notch choices enter this snapshot.
The follower takes only the row addressed to its own ID and applies it to the selected leader:
facing side, explicit edges and corners become their opposites; thirds keep their order. It
adopts reciprocal placement even when its previous local picture had a newer stamp. Other peer
rows and the Come back through the notch choice remain local. Crossing edits advance the direct
follow-state stamp and are announced after saving and rearming. Old peers without this optional
snapshot retain their own crossing setup. Each hop advertises its own effective crossing row.
Same-on Design precedence still keeps the shared visual/control values; it does not pause this
optional reciprocal crossing projection. Follow paths continue to detect cycles in that mode.

While a machine follows another, its followed Design controls (style, landing animation, colour,
length and size) are locked, dimmed under a “Following <name>'s design” banner whose Stop
following button ends it and keeps the design shown; local controls stay live. Turning off
Same on all machines resumes following from the selected machine's latest received state. Removing
or unpairing the selected machine resets the selection to None. An offline followed machine leaves
the last look in place; the next link-up sends its current state and catches the follower up.
Older peers ignore the optional field. A peer that does not send it cannot be followed.

**Shared tile picture.** The optional `layout` member is independent of `on` and carries the
complete machine-id-to-tile map. Its `set_at` and `by` use the newer-wins ordering and clock bounds
above; a receiver keeps the newest valid state, compiles its own zones from the picture, and sends
the state on unchanged to other linked peers advertising both `settings` and `layout`. Zones and
sides remain local, and `arrangement` continues to settle sides with peers that do not advertise
`layout`.

```json
{"type":"settings","data":{"on":false,"set_at":1790000000,"by":"<b64>",
  "layout":{"set_at":1790000001,"by":"<b64>","tiles":{
    "<machine id>":{"x":0,"y":0,"w":160,"h":100,
      "displays":{"0":{"x":-1280,"y":0,"w":1280,"h":800},
                  "1":{"x":0,"y":0,"w":1920,"h":1080}}}}}}}
```

`tiles` has at most 33 entries, keyed by machine id. Each tile has integer `x`, `y`, `w` and `h`
canvas units, with positive `w` and `h`. A tile may also carry `name`, the machine's advertised
name (up to 64 characters). A map may show this machine, any desktop peer it holds, and a third-party
machine only when an in-use, non-dormant, not-left-out desktop peer lists that id in `paired_with`
and the third-party tile has a valid name. A phone, dormant, left-out or not-in-use peer cannot
admit a third-party tile. Unnamed third-party tiles and ids outside these rules are dropped.
A tile may also carry `displays`, a map of 1 to 16 display
keys to `{x, y, w, h}` logical rectangles in that machine's own display arrangement; `x` and `y`
may be negative, and widths and heights are positive. The display rectangles are fitted into the
machine's canvas tile while preserving their arrangement. A tile may also carry `display_offsets`, a
map from display key to integer `{x, y}` translations in canvas units. A present offset marks that
display as split from its group; the reported logical rectangle remains unchanged. Omitted offsets
keep the display grouped, and dragging the machine moves the group together. A receiver ignores
malformed `layout` as a whole. Peers without `displays` receive the same machine tiles without the
nested display map or its offsets.
Beamer 1.5.0 to 1.5.2 ignore this unknown optional member and keep their existing Crossing page.

## 11. Files (`files_v1` and `files_v2`)

Files use the existing authenticated, encrypted version-6 channel in both directions, independently
of input focus. No additional socket, port, pairing token, clipboard message or wire-version change
is involved. Only directly paired peers advertising `files_v1` may exchange `file` messages.
A phone (`ios` or `android`, port 0) receives on the encrypted link it initiated;
the desktop sends through its responder on that same link. Files do not require
input ownership, `allow_drive`, a desktop listening port on the phone or a second
connection. Both endpoints must advertise `files_v1`; v2 framing requires both
endpoints also to advertise `files_v2`. Unknown/absent capabilities receive no
file messages. An old phone receives none; a v1-only peer keeps the v1 bounds.
Unknown capabilities are ignored; older peers receive no file message. An authenticated peer is
still untrusted with respect to file names, sizes and content.

Desktop apps allow incoming offers by default (`files_receive: true`). Ordinary offers need a
local Accept. A native drop requires local authorisation at the destination. Clipboard file
paste is off by default. When enabled, copied files from a trusted peer can be staged
automatically up to the lower of the clipboard limit (50 MB by default) and the incoming limit.
Larger copies within the incoming limit are offered for saving instead.

From 1.6.1 the existing `files_max_mib` setting keeps its saved number and uses decimal MB
(1,000,000 bytes). It defaults to 1,024 MB and allows up to 65,536 MB. The separate protocol
ceiling of 68,719,476,736 bytes is unchanged. `files_destination` defaults to `Downloads/Beamer`
and is local only.
Changing the destination or lowering the limit below an offered/accepted transfer's total cancels
that incoming transfer. Turning receiving off cancels incoming transfers that no longer
have permission. Unpairing cancels the peer's transfers. A transient disconnect pauses them.

Every message has this envelope, without an input `seq`:

```json
{"type":"file","data":{"kind":"cancel","id":"<32 lowercase hexadecimal digits>"}}
```

The transfer id is a fresh random 128-bit value chosen by the sender. State is bound to both this
id and the authenticated 16-byte peer id, never a display name, address or new channel.

- **Under `files_v1`** (when either end advertises only `files_v1`): each file frame, including the
  length, counter and AEAD tag, is at most 48 KiB. Raw chunks are at most 16 KiB (base64 on the
  wire). There is at most one unacknowledged data chunk per transfer and four active transfers per
  endpoint. A chunk is sent only after the previous chunk's acknowledgement.
- **Under `files_v2`** (when both ends advertise `files_v1` and `files_v2`): each file frame,
  including the length, counter and AEAD tag, is at most 256 KiB. Receivers accept raw chunks up to
  128 KiB (base64 on the wire), and senders emit 64 KiB raw chunks. The sender maintains a sliding
  window of up to 256 KiB of unacknowledged raw chunk bytes per transfer (`next_offset - done <=
  256 KiB`, four 64 KiB chunks in flight).
- **Input priority**: outgoing `file` frames are placed in a separate lower-priority bulk queue on
  the link writer. High-priority frames (`mousemove`, `keydown`/`keyup`, `mousedown`/`mouseup`,
  `scroll`, `gesture`, `text`, `focus`/`accept`/`refuse`/`switch`, `ping`, and due input `ack`s)
  are always drained ahead of queued `file` frames so live input and crossing frames never wait
  behind queued bulk file data. A caller's send callback accepts only frames for its current
  encrypted link within a bounded queue budget and never queues an entire transfer.

### Offer and manifest

Preparation is asynchronous: scan and hash regular files before offering; include directory entries
even when empty. No absolute source path or source metadata is sent. The sender sends `offer`:

```json
{"type":"file","data":{"kind":"offer","id":"<id>","manifest":"<sha256>",
 "count":2,"total":3,"name":"Project"}}
```

`count` is the number of entries (1–4096), `total` the sum of file sizes in bytes (including zero-byte
files), and `name` a display label. `manifest` is lowercase SHA-256 of the complete entries array
encoded as ASCII JSON with keys sorted, `,` and `:` separators, no whitespace, and non-ASCII
characters escaped (Python `json.dumps(entries, sort_keys=True, separators=(',', ':'),
ensure_ascii=True)`). Array order is retained and defines the byte stream order.

The sender then sends pages of 1–16 entries, awaiting `manifest_ack` before each next page. It
reduces the entry count when JSON escaping would otherwise exceed the 48 KiB frame budget:

```json
{"type":"file","data":{"kind":"manifest","id":"<id>","manifest":"<sha256>",
 "start":0,"entries":[{"path":"Project","kind":"dir"},
 {"path":"Project/a.txt","kind":"file","size":3,"sha256":"<sha256 of file>"}]}}
{"type":"file","data":{"kind":"manifest_ack","id":"<id>","next":2}}
```

`start` and `next` count entries. Repeated identical pages are acknowledged; changed or out-of-order
pages fail. Accumulated manifest JSON is bounded to 2 MiB. A fully received manifest is validated
against its digest, total and local size limit before the offer can be accepted. Until acceptance,
no destination folder or file is created. Unsupported, disabled or over-capacity receivers answer
`reject` with a short `reason`.

For clipboard files the last `manifest_ack` may include `paste` set to `limit` or `manual`
when the receiver needs explicit acceptance. On `complete`, `paste` set to `failed` means the
receiver saved the files but could not place them on its clipboard. These optional hints
do not change acceptance, transfer status or retry behaviour.

Paths are relative forward-slash paths, at most 1024 UTF-8 bytes and 32 components; each component
is at most 240 UTF-8 bytes. Empty, dot, parent, absolute, drive-qualified and backslash paths,
control/format/surrogate characters, Windows-forbidden punctuation, trailing dots/spaces and Windows
device names (including console and superscript-number variants) are rejected. NFC/case-folded
duplicates are rejected. Every ancestor must have its own `dir` entry. Entries describe only
`dir` (exactly `path`, `kind`) or `file` (exactly `path`, `kind`, integer `size`, lowercase SHA-256
`sha256`). Links, special files and Windows reparse points are refused while preparing sources.

### Acceptance, chunks and completion

Accepting creates a fresh private staging directory inside the selected destination (0700 on
POSIX; a protected owner/System DACL on Windows), checks available space and creates only the
validated tree. A new transfer starts with:

```json
{"type":"file","data":{"kind":"ready","id":"<id>","manifest":"<sha256>","offset":0}}
{"type":"file","data":{"kind":"chunk","id":"<id>","offset":0,"bytes":"YWJj"}}
{"type":"file","data":{"kind":"ack","id":"<id>","offset":3}}
{"type":"file","data":{"kind":"finish","id":"<id>","manifest":"<sha256>"}}
{"type":"file","data":{"kind":"complete","id":"<id>","manifest":"<sha256>"}}
```

Offsets count bytes in the concatenation of all `file` entries in manifest order; directories and
empty files contribute no bytes. A chunk cannot cross a file boundary. Only the next contiguous
offset is written and acknowledged after a successful write; fully repeated chunks are acknowledged
without writing. Overlapping, forward or oversized chunks fail. Under `files_v1`, the sender
accepts only an acknowledgement for its one outstanding chunk, or an offset already acknowledged.
Under `files_v2`, acknowledgements are cumulative: the sender accepts any acknowledgement with
`offset <= next_offset`, advances `done` when `done < offset <= next_offset`, and sends additional
chunks while `next_offset < total` and `next_offset - done < 256 KiB` (or sends `finish` once
`done == total`). A receiver may not resume or acknowledge beyond bytes actually sent. Duplicate
`ready` messages do not open additional send windows. Neither end acknowledges input `seq` for
these messages.

The sender checks the original device/inode, size and nanosecond modification/change stamps while
hashing, before/after each chunk read, and again for every source at completion. Windows initial
path-to-handle comparison omits `ctime` because CPython reports different creation/change-time
semantics there; the full descriptor stamp, including change time, is then retained and checked
throughout the transfer. Source changes fail the transfer. POSIX source opens traverse parents through no-follow directory descriptors;
Windows checks attributes and the opened handle's final path, refusing reparse redirection.

On `finish`, the receiver checks every final file size and SHA-256, synchronises file content,
and removes execute permissions. Source permissions, extended attributes, ACLs, resource forks and
trust metadata are never copied. Before publication, macOS files receive a fresh, read-back-verified
`com.apple.quarantine` marker through libc descriptor APIs (no GUI bindings). Windows files receive
a read-back-verified `Zone.Identifier` with `ZoneId=3`; unsupported marker storage fails closed.
Linux has no universal download marker: regular files remain 0600. These markers are metadata
defence in depth; this protocol does not promise malware scanning or OS launch-policy enforcement.

POSIX staging writes, tree traversal and publication use directory descriptors and `O_NOFOLLOW`.
The destination's identity is rechecked before publication. Windows pins accepted destination
ancestors and the staging root against rename/delete while in use, refuses reparse attributes and
checks opened file paths. Local processes running as the same user remain outside the remote-peer
threat model; they can alter the app and any delivered file after completion.

Only after validation does the receiver rename the staged tree into a fresh private
`Beamer-<unique>/Files` directory, never replacing an existing path, and send `complete`. The local
snapshot includes that directory as `path` and the selected root paths as `paths`. Originals are
never deleted; received files are never launched or opened automatically. Hash, write, permission,
trust-marking and publication failures send `error` with a short `reason` and remove staging.

### Disconnect, resume and cancellation

Disconnect pauses; staging and the last successfully written offset remain in memory. When the
same authenticated peer reconnects advertising `files_v1`, an accepted sender sends:

```json
{"type":"file","data":{"kind":"resume","id":"<id>","manifest":"<sha256>"}}
```

The receiver requires the same peer, transfer id and manifest digest, then answers `ready` with its
contiguous written offset. This also recovers a lost acknowledgement: received bytes can exceed
the sender's last acknowledged offset, but never its highest sent offset. Before acceptance the
sender repeats the offer, and the receiver acknowledges its last complete manifest page. A completed
receiver repeats `complete` after a repeated offer, `resume` or `finish`. Unanswered active exchanges
retry their resume/offer control after approximately ten seconds; no additional bulk data is queued
while awaiting an acknowledgement. Paused transfers may also be resumed deliberately in the UI.

`cancel` is terminal in either direction and removes partial staging. A cancelled/rejected/failed
id cannot be resumed or silently accepted again. At most 64 history records, four active/pending
offers, 32 peers, two concurrent source scanners and 1024 queued incoming frames are retained.
Reliable local actions and preparation completions are coalesced separately by the bounded peer
and transfer ids; incoming frame pressure cannot discard them. Revocation and cancellation take
priority over incoming frames. Cancellation, policy revocation and unpairing signal affected
workers immediately, including during final hash/trust validation. Publication checks the signal
again directly before rename. Directory scanning iterates lazily and stops at the entry limit;
disk and scan work never runs on the GUI thread.

Resume is in-process only. App shutdown releases partial staging and discards transfer state;
after a process restart a new explicit offer and acceptance are required. A hard process/OS crash
can leave an unadvertised private `.beamer-*` staging directory; it is never automatically resumed,
opened or treated as completed. There is no durable journal and no promise of power-loss recovery.

### Phone receipt and local drop zones

A desktop phone drop zone is only a local source-selection action. It sends the
ordinary `file` offer/manifest/ready/chunk/ack/finish/complete sequence and never
sends `file_drag` controls. The authenticated link supplies the peer identity;
the transfer remains bound to that identity and its random 128-bit transfer id.

Phone receiving is a separate local opt-in, off by default, followed by explicit
local acceptance of every validated offer. Pairing, a desktop drop, and layout
import permission are not file acceptance. Disabled receipt rejects the offer.
The phone's receipt policy is not advertised. The sender must tolerate refusal.

The initial phone receiver supports manifests containing only regular files at
the manifest root. It rejects any directory or nested path before acceptance,
with reason `Zip folders before sending to a phone`. It retains all section 11
path, entry, size, digest and frame validation; filenames are never rewritten
to make an invalid manifest acceptable. This is a local receiver restriction,
not a new wire dialect. Desktop folder support is unchanged.

Phones implement v1 and v2 receiver controls, including repeated manifest-page
acknowledgements, duplicate contiguous-chunk acknowledgement, in-process resume,
and idempotent completed-transfer receipts. v1 raw chunks are at most 16 KiB;
v2 receivers accept up to 128 KiB, with desktop senders using 64 KiB chunks and
a 256 KiB window. Every file frame's size includes the 24-byte framing overhead;
the v1/v2 caps remain 48/256 KiB. Control and manifest pages retain the 48 KiB
budget. Unnegotiated larger file frames are rejected before storage operations.

Before acceptance, manifests exist only in bounded memory. No payload or public
download is created. After acceptance, write into app-private staging. On finish,
verify every size and SHA-256, flush/close successfully, then publish without
overwriting existing files. iOS publishes a unique batch under Documents/Received;
Android publishes verified files through MediaStore.Downloads pending rows. OS
download provenance metadata described above is desktop-specific; phones never
execute/open received content automatically or copy source permissions/metadata.

Send `complete` only after the local download is published successfully. Failed
verification, storage or publication sends `error` and cleans this transfer's
staging and newly created outputs; cancellation before commit does the same.
No other transfer's or pre-existing file may be removed. Publication of several
Android rows is not a power-loss-atomic batch; no restart recovery is promised.
No partial file may be published. App restart requires a fresh offer/acceptance;
temporary artefacts are never silently resumed or represented as completed.

## 11A. Native cross-edge file dragging (`file_drag_v1`)

Both identities must advertise `files_v1` and `file_drag_v1` before either end sends or dispatches
these controls. `files_v2` is an optional faster transport; dragging also works over `files_v1`.
The handshake remains limited to 16 capabilities;
native-enabled Mac and Windows desktops substitute `file_drag_v1` for the legacy `ping_rtt`
capability. Updated transports retain RTT probes through the optional authenticated identity
boolean described above. Older peers keep Send/Paste and normal pointer crossing; when their
feature offer cannot retain mutual `ping_rtt`, RTT probes remain unavailable. Linux X11 and
Wayland do not advertise native dragging in this revision.

Control frames share the existing authenticated channel and input-priority queue. They carry no
paths, file bytes or input sequence number. Their exact schema is:

```json
{"type":"file_drag","data":{"kind":"begin","id":"<32 lowercase hexadecimal digits>"}}
```

`kind` is `begin`, `ready`, `drop` or `cancel`; extra envelope or data fields are invalid. The
complete encrypted frame, including its 24-byte framing/authentication overhead, is at most 512
bytes. The id is the existing file transfer id; every session is also bound to the authenticated
peer id. One native drag is active at an endpoint. Duplicate begin controls do not replace it;
the last 64 peer/id pairs prevent replay after cancellation or completion.

1. The source obtains local file URLs from the current native drag at an edge drop target. It
   cancels that local OS drag, switches input ownership, creates the ordinary asynchronous file
   offer and sends `begin` after the remote focus acceptance. Only the current input owner may
   begin a receiving drag; waiting for acceptance prevents begin overtaking the focus writer.
2. The target waits for the complete validated file manifest, then starts a copy-only native
   promise drag and sends `ready`. Mac supplies root `NSFilePromiseProvider` items; Windows
   supplies `FileGroupDescriptorW` and indexed `FileContents` streams through OLE `IDataObject`.
   Manifest preparation and native startup have a 30-second timeout.
3. The physical left-button release remains owned by the remote peer. Releasing before ready
   cancels. After ready, the source waits up to five seconds for `drop`; returning home during
   this acknowledgement wait does not cancel a destination already selected by the release.
   The target sends `drop` when the native destination commits the copy gesture. This control
   acknowledges the gesture only, never successful file delivery.
4. W4 consent is unchanged: Receive files must be enabled and each offer explicitly accepted in
   Files. Neither the native drop nor a promise request accepts an offer. The existing Files
   page shows progress, errors and cancellation. Promises wait off the input/UI thread for
   verified completion in the normal receive staging directory (up to ten minutes), then expose
   those verified bytes to the chosen native destination. They never expose partial bytes.
5. Escape, returning home before release, native cancellation, capability loss or link loss
   terminates the drag and cancels its underlying file transfer. Native drag sessions are not
   resumed after reconnect. A bounded cancellation record also rejects a bulk file offer that
   arrives after its higher-priority drag cancellation.

The native operation is always a copy: originals are never removed and clipboard content is not
replaced. Mac destination writes refuse replacement and retain the staging file's quarantine
metadata. Windows virtual streams contain file content only; the Shell drop target owns writing
the final destination and its metadata. The normal verified staging copy remains available in
Files. Destination write failures surface through the native promise error as well as cancellation
while its transfer is active; Files completion denotes verified staging, not a guarantee that an
arbitrary third-party drop target successfully saved its own copy.

## Versions

- **Wire version 6** is in Beamer 1.5.0 and later. It refuses versions 5 and below, and they refuse
  it; each side names the other machine to update.
- **Pairing version 3** is in 1.5.0 and later, and pairs only with itself.
- 1.4.x's settings are migrated once and kept, so going back to 1.4.x on both machines works.

## The vectors

The test vectors for version 6 and pairing version 3 are `core/tests/v6_vectors.json`, and
version 5's, kept byte for byte, `core/tests/v5_vectors.json`; the tests beside them replay each
one against the code and against the primitives written out by hand.

## Changes from version 5

- The preamble is 62 bytes and carries the pair's key id and an ephemeral X25519 share; the keys
  take the X25519 result beside the token and bind the key id, both shares and a direction byte
  in place of the prefixes' order, which gives forward secrecy; the salt is `beamer-link-v6`.
- `hello` and `welcome` carry each machine's id, checked there, and a `hello` naming the wrong id
  is answered `wrong_id`; a typed token, and any token migrated from 1.4.x, no longer links.
- The handshake is bounded as a whole (5 seconds, the preamble in 1) on both sides, where version
  5's initiator bounded each read at 2 seconds; one pending handshake per address.
- A responder keeps one link per peer and at most one owner, where version 5 kept one link and let
  the newest replace it. `focus` is answered with `accept` or `refuse`.
- `focus` and `switch` name machines by id, not `"mac"` and `"windows"`, and carry a route.
  `focus` no longer carries `return_edge`: the responder's own zones say where its edges lead,
  and the owner sends only its `resistance_px`.
- `hello` no longer carries `return_edge` and `resistance_px`; the arrangement travels only as
  `arrangement`, which names the sender's edge and a `by`, not `mac_edge`.
- `hello` and `welcome` carry the name, platform, app version and capabilities; the `settings: 1`
  flag became the `settings` capability.
- The clipboard follows `focus` instead of going before it, and goes back only when it changed
  under the owner that is leaving.
- `ack` carries `held_us`, and the responder acknowledges a lone event at once.
- Each initiator counts `seq` from 1 on every link; version 5's Mac carried it across reconnects.
- New messages: `accept`, `accepts`, `refuse`, `paired`, `text`.
- `settings` gains the optional `design_sync` member for per-machine Design matches; older betas
  ignore it, while 1.5 keeps it separate from the existing `on` switch.
- `settings` gains the optional independently stamped `layout` member for the shared tile picture;
  peers without the `layout` capability do not receive it.
- `focus` and `switch` may carry the optional `display` and `side` pair for landing on a named
  display edge; peers without the `displays` capability receive neither field.
- The `caps_case` capability (carried in `caps_extra`): between two machines that say it, a
  letter's case follows the Caps Lock presses its sender forwards (section 7). No message changes,
  and a pair where either end lacks it behaves as before.
- `input_language`, `clipboard_file_paste` and `shared_pointer_v1` travel in `caps_extra`:
  `input_language` adds opt-in OS keyboard layout synchronisation, `clipboard_file_paste` advertises
  staged cross-computer file copy-paste, and `shared_pointer_v1` adds opt-in collaborative
  shared-pointer driving with `shared_focus` and `origin` loop prevention.
- `focus` gains optional `resume: true` for reconnect re-takes that keep the remote cursor in place.

## Changes from the first design

- **Taking input.** The first design let a `focus` in when it named "the current owner's own switch
  request by its route number". Version 6 has no such path: only a machine with no owner, or its
  own owner, can be taken, and a hand-over is the owner letting go.
- **Non-owners.** The first design dropped a non-owner's `focus`, `arrangement` and settings. Version 6
  answers its `focus` with `refuse`, so it can take its input home at once, and handles
  `arrangement` and `settings` from any peer, because they are between two paired machines rather
  than part of driving; dropping them would lose every change made while nobody drives.
- **The clipboard** is one per machine, not one per link; it follows the input through the owner.
- **Capabilities** gain `clipboard`, since a phone may take no clipboard at all.
- **A driven machine is not taken** (`busy`): the first design did not say what a machine whose own input
  is elsewhere does when taken.
- **Mac to Mac keys** keep their sides; the first design named 1.4.x's positional map, which folds them.
- **Pairing's associated data** gains platform and port, so the pairing code's AD construction
  changes too, not only the bytes fed in.
- **The id in the clear.** The first design put the sender's machine id in the preamble and both ids in
  the keys. Version 6 puts a per-pair key id there instead, with the ids sealed in `hello` and
  `welcome`, and adds forward secrecy (decided 1 and 2).
- **Pairing by QR** carries a second secret (decided 7).
- **Design matching** is a local choice to follow one machine directly. Applying a newer state
  republishes the local result so chains carry on; identical values publish nothing, so mutual
  follows converge without forwarding received state (decided 8).

## Decided

Decided on 30-09-2026, 6 on 01-10-2026, and 8 on 02-10-2026. The text above already follows these.

1. **A per-pair key id in the preamble, not the machine id.** The first 16 bytes of
   `HKDF-SHA-256(token, salt "beamer-link-v6", info "beamer-key-id")`; the machine ids travel in
   `hello` and `welcome` and are checked there; there is no empty-id lookup; key ids are unique
   across entries (section 2).
2. **Forward secrecy in version 6.** An ephemeral X25519 share in each preamble, the result in
   `ikm` and both shares in `info`; a zero result ends the handshake (section 2).
6. **No typed tokens, and no migrated ones.** Follows from 1: 1.5.0 has no token field, and a
   key id is an offline test of its token. The first decision let a migrated token of pairing's
   spelling link; since a typed token can have that spelling and 1.4.x kept no record of which
   it was, no migrated token links, and Overview asks the user to pair that machine again
   (sections 1 and 2).
7. **The QR's extra secret.** 16 random bytes per code in the QR as `k`; `qr: 1` in
   `pair_start` makes the password the code followed by those bytes (section 6).
8. **Follow a machine's Design directly.** A local selection names at most one paired machine and
   never goes on the wire. Machines send their own stamped Design to direct capable peers; a
   follower that changes applies and announces its own resulting state. Identical values announce
   nothing, so a mutual follow converges. Same on all machines takes precedence (section 10).

## 12. Phone layout editing (`phone_layout_v1`)

17-10-2026. Optional extension of wire v6; authentication, framing and input messages are
unchanged. The phone initiates the connection with `platform:ios|android`, `port:0`. Both
`hello.caps` and `welcome.caps` must contain `phone_layout_v1`. A phone supporting macro layouts
also advertises `phone_layout_macros_v1` in `hello.caps`; the responder offers it in `welcome.caps`
only for a port-0 iOS/Android phone handshake that requested both phone-layout capabilities. On
that scoped welcome, the phone-layout offer replaces the desktop-only `profiles` capability, so
the existing 16-capability limit and desktop-to-desktop capability sets stay unchanged. The
macro capability gates macro tiles and logical `primary` chords in custom and macro chords. A
profile needing that feature remains stored but read-only/unsyncable with a peer that does not
negotiate it. Never dial a phone, relay a layout through another desktop, or use `settings`,
desktop `layout`, input `seq` or transport `ack` as a layout transaction. Peers without
`phone_layout_v1` receive no layout messages and retain normal pairing/input behaviour.

The phone owns its profiles and a separate permission, **Allow layout editing from paired
computers**. Migrated installations start with that permission off; a new pairing may enable
it explicitly. Capability is support, not permission. Denied requests return
`permission_denied`, without profile contents. `welcome.accepts` governs input independently.
Layout messages never take input, switch desktop, or run a shortcut.

### Records and bounds

The normative profile and action model, including optional trackpad `type_top`, macro tiles and
logical `primary` chords, is in
`tools/phone_layout_schema.md`; machine-readable structure and cross-language examples are
`tools/phone_layout_schema.json` and `tools/phone_layout_vectors.json`. Paid phone apps implement
these language-neutral contracts independently; desktop GPL source is not copied into them.

`type_top` is an optional trackpad zone for Type mode and does not change the screen's schema
version. Macro tiles use 1–16 ordered chord, text or delay steps; each delay is at most 5000 ms,
the sum of delays at most 10000 ms, and combined text at most 4096 UTF-8 bytes. `primary` resolves
to `cmd` on macOS and `ctrl` on Windows/Linux. A profile needs `phone_layout_macros_v1` if it
contains a macro tile or a custom/macro chord containing `primary` as a modifier or key.

A profile envelope is `{profile_id, revision, schema, profile}`. `profile_id`, `request_id`
and `operation_id` are lowercase UUID strings. Machine ids retain the canonical `b64` format.
`revision` and `collection_revision` are integers 1 through 2^53−1. `base_revision:0` creates
a new profile only. The phone persists per-profile monotonic revisions and deletion tombstones;
collection revision increases on any profile or default-map change. No wall-clock ordering.
Profile ids, revisions, default flags and editor selection never enter the strict v1 profile.

Sync maxima: 64 desktop-created profiles, 16 pages per drawer, eight tiles per page, eight
non-folder children per folder, 48 KiB UTF-8 JSON per profile, 64 KiB per complete message.
Existing larger phone collections/profiles are retained. Oversized profiles are listed with
`syncable:false`; no truncation or destructive migration. Manifests page at 64 summaries with
an opaque cursor of at most 128 characters, bound to the collection revision. A stale cursor
returns `snapshot_changed`; discard incomplete pages and restart. Deny additional desktop
creation above the negotiated collection limit. Unknown schemas/actions are retained whole
and read-only, never filtered into a writable partial profile.

### Messages

Every row is a normal `{type,data}` frame. D→P is responder→initiator. P→D is
initiator→responder. All data include `phone_id`, equal to the authenticated phone identity.
All except `phone_layout_changed` include `request_id`; every mutation and mutation result
includes `operation_id`. Every P→D message includes `collection_revision`.

| Type | Direction | Other data |
| --- | --- | --- |
| `phone_layout_get` | D→P | `resource:"manifest"|"profile"`; `profile_id` for a profile; manifest continuation includes both `cursor` and `collection_revision`, a fresh request neither |
| `phone_layout_manifest` | P→D | `editable`, `profiles` summaries, `next_cursor` (string or null). First page also `defaults`, `pairings`, `envelope_versions:[1]`, `schema_versions:[1]`, `limits` |
| `phone_layout_profile` | P→D | Flattened envelope: `profile_id`, `revision`, `schema`, `profile` |
| `phone_layout_put` | D→P | `profile_id`, `base_revision`, `schema:1`, complete `profile`; optional `make_default:{screen,desktop_id}` requires `base_collection_revision` and commits atomically with the profile |
| `phone_layout_delete` | D→P | `profile_id`, `base_revision`, `base_collection_revision`; `replacement_default_id` required when removing any current default |
| `phone_layout_defaults` | D→P | `base_collection_revision`, complete `defaults` array, committed atomically |
| `phone_layout_result` | P→D | `status`; `profile_id` and `revision` when applicable; safe optional `path` (max 256 characters), `reason` (max 240 characters) |
| `phone_layout_changed` | P→D | `changed:[{profile_id,revision}]`, `deleted:[profile_id]`, each at most 64; coalesce and reconcile from the manifest |

A summary is `{profile_id,revision,schema,screen,name,desktop_id,syncable}` with an optional
safe `reason`. A pairing summary is exactly `{id,name,platform}` for a paired desktop, without
host addresses or tokens. `limits` is
`{max_profiles:64,max_pages:16,max_tiles:8,max_folder_tiles:8,max_profile_bytes:49152}`;
peers may advertise lower positive limits. Continuation pages omit first-page metadata.
Each page echoes its own request id. An empty or missing default array never means permission.

`defaults` is an array of `{screen,desktop_id,profile_id}`, at most one per screen/pin pair;
`desktop_id:null` is the general fallback. References must match the profile screen and pin.
Deleting the final profile of a screen is refused. A replacement default must match the same
scope. Explicit manual profile choice wins for that session; after a desktop change use the
screen's pinned default, then its unpinned default. Saved profile pins are changed explicitly,
never by previewing a platform. A removed desktop pin remains unavailable until reassigned.

Results are `applied`, `conflict`, `invalid_profile`, `unsupported_schema`, `permission_denied`,
`not_found`, `too_large`, `busy`, `invalid_operation`, `invalid_defaults`, `snapshot_changed`.
Conflicts name current revision and require an explicit fetch; no force-write flag exists.
An error reason must never echo a text tile, chord input, token or arbitrary incoming payload.

### Atomicity, receipts and reconnect

The phone serialises local and remote edits through the same durable store. Validate permission,
whole-profile schema, pairing references, capacity and exact base revisions before committing.
Release held keys/buttons before replacing an active layout at a safe UI boundary. Persist the
profile/default change and its receipt atomically, then send `applied`. A transport acknowledgement
proves neither validation nor persistence.

Persist the last 256 operations per authorised desktop for seven days, with payload hash and
original result. Retrying an identical operation id and payload returns the original receipt;
the same id with different payload is `invalid_operation`. Beyond receipt retention, fetch
and compare first; ambiguous delivery requires explicit review before issuing a new id.

Desktop caches keep confirmed, draft and at most one immutable queued/pending write per profile
separate. Apply is one complete profile (and optional default change), never all profiles. Local
edits after send form a newer draft; an earlier receipt cannot clear it. Five seconds without a
receipt means **Delivery unconfirmed**, not failure or success. Unsent offline writes coalesce,
remain durable and bounded, and are reconciled against a fresh manifest before sending. Changed
base revision means conflict, not overwrite. Pending writes retry the identical operation.

Cancel restores the confirmed baseline before submission, or the queued/pending payload after
submission. Cancel queued change is separate and only valid before send. After send, query and
offer a compensating edit. Conflict choices are Use phone version, Keep as a new profile, and
Review and replace; review fetches the latest revision before another normal compare-and-swap.
Delayed events never roll a cache backwards. Permission revocation or unpairing drops queued
writes and marks cached data unavailable. Diagnostic logs contain ids, sizes, revisions and
status codes only, never profile bodies.

## 13. Desktop context (`desktop_context_v1`)

Added 17-10-2026, without changing wire version 6. This is a read-only, desktop-to-phone
extension on the authenticated phone-initiated link. Both `hello.caps` and `welcome.caps`
must contain `desktop_context_v1`; the initiator must have `platform:ios|android`, `port:0`.
It does not use input ownership, a second listener, discovery broadcasts or relaying. Desktop
initiators never send this message. Peers without the capability receive no context frames.

### Consent and collection

Each desktop stores `desktop_context:{enabled,window_titles,media,presentation,notes}` on its
local paired-peer entry. Every value is a strict boolean and defaults false, including after
repairing malformed settings or pairing again. These grants never join synced settings.
The desktop's Machines view shows the grant and its scopes beside that phone's direction
switches. Turning off sharing invalidates pending samples and sends an empty disabled snapshot;
removal closes the link and removes the grant. Changing a grant invalidates work already in flight.

With `enabled:true`, only foreground application identity and output volume/mute are shared.
`window_titles` additionally allows a foreground window title; `media` allows track/artist and
playback state; `presentation` allows presentation application and slide/count; `notes` additionally
allows current-slide speaker notes and requires `presentation`. No title, media metadata or notes
are collected for a scope no connected, consenting phone has enabled. Collected content is never
logged or persisted. Each phone's outgoing snapshot is filtered again at the writer against its
current grant; one phone's broader grant cannot widen another's.

Native reads run on a background worker with bounded operations, independently of input and UI.
No application is launched and no system permission prompt is raised by background collection.
Unavailable, denied, inactive or unsupported sources produce null and clear previous content.
Mac adapters use NSWorkspace/Accessibility, system output volume, Music/Spotify dictionaries and
Keynote/PowerPoint dictionaries. Windows uses foreground-process identity, Core Audio, GSMTC and
an already running PowerPoint slideshow. Mac Automation permission is requested only by the
desktop's explicit **Allow app access…** action, for supported apps already running, never by
the background worker. OS/application availability can leave individual sections null. Linux does not
advertise this capability in this implementation.

### Message and bounds

`{"type":"desktop_context","data":{...}}` is a full replacement snapshot, not a patch.
All data fields below are required. Unknown fields or versions are rejected for version 1.
Maximum encoded UTF-8 JSON size: 32,768 bytes. There is no acknowledgement or command response.

| Field | Value |
| --- | --- |
| `version` | Integer `1` |
| `seq` | Integer 1 through 9,007,199,254,740,991, increasing on this connection; reset on reconnect |
| `expires_in_ms` | Integer `15000` |
| `enabled` | Boolean, equals `permissions.enabled` |
| `permissions` | Exactly the five consent booleans above; notes implies presentation; all false when disabled |
| `app` | Null or `{id,name}`; optional `window_title` only with its permission |
| `audio` | Null or `{volume,muted}`; finite volume in `[0,1]`, strict boolean mute |
| `media` | Null or `{app_id,title,artist,state}`; state `playing`, `paused` or `stopped` |
| `presentation` | Null or `{app_id,slide,total}`; optional `notes` only with its permission |

Application ids and names have a 256-byte UTF-8 limit; titles and artist names 1,024 bytes;
notes 8,192 bytes. Strings are truncated at UTF-8 boundaries. Control characters below U+0020
except LF and TAB are removed. Application id/name must be non-empty. Slide and total are strict
integers, `1 <= slide <= total <= 100000`; boolean values are not integers. All four sections
must be null when disabled. Media/presentation must be null without the corresponding grant.
Omitting optional title/notes means unavailable; an empty string means available and empty.
Mac app ids are bundle identifiers; Windows foreground ids are lower-case executable basenames,
and GSMTC media ids are source AppUserModelIDs. Never interpret an id as a path to open or execute.
Slide numbers refer to the document's slide index/count, not hidden-slide/custom-show ordinals.

The producer samples no faster than once per second, sends changed snapshots and a refresh at
least every five seconds while the worker is healthy. A slow reader retains only the newest
queued context snapshot, without delaying input acknowledgements behind a context backlog.
No eligible opted-in phone means no native collection. A new connection receives a fresh
snapshot (including the all-null off state). Receivers clear content immediately on disabled,
disconnect, unpair, or after 15 seconds without a fresh snapshot measured with their monotonic
clock. Reject repeated/decreasing sequence numbers on the same connection; never compare them
across connections or use a wall-clock timestamp to extend freshness.

### Phone consumer contract

The later phone implementation must show which desktop the readout describes. Application
identity is a profile-selection hint, never an instruction to switch, issue a chord or execute
text. Automatic profile switching itself defaults off on the phone. Before enabling it, provide
an explicit app-to-profile mapping and a visible **Automatic / Manual** override; choosing a
profile manually holds it until the user explicitly resumes automatic switching. Reconnect,
foreground changes and new snapshots must not clear that manual choice. Unknown apps and stale
or unavailable context retain the selected profile and display an unavailable readout. Notes
are read-only text. Permission grants can only be changed at the desktop.

The independent phone implementations can replay `tools/desktop_context_vectors.json`, which
contains accepted snapshots and required rejections. `core/tests/test_desktop_context.py` also
exercises capability/role gates, no-collection defaults, native failure clearing, encrypted
delivery and consent changes during an in-flight sample.

## 14. Desktop shortcuts (`desktop_shortcuts_v1`)

Added 27-10-2026, without changing wire version 6. This is a one-way, desktop-to-phone
extension on the authenticated phone-initiated link, and it replaces the retired desktop editing of
phone layouts for Pocket. Both `hello.caps` and `welcome.caps` must contain `desktop_shortcuts_v1`;
the initiator must have `platform:ios|android`, `port:0`. The phone asks by listing the capability
in its hello. To stay inside the 16-capability limit the desktop evicts one slot phones never use
(`profiles`, then `design_sync`, then `settings`, then `node_mode_v1`) when it offers it. Desktop initiators never
send or receive this message, and a phone sends nothing in reply.

The desktop owns one ordered list of up to 32 shortcuts, edited on its Mobile page and stored in
its own settings as `mobile_shortcuts:{revision,shortcuts}`. It is the same list for every paired
phone; it never joins synced settings.

`{"type":"desktop_shortcuts_sync","data":{...}}` is a full replacement, not a patch. All fields
are required and unknown fields or versions are rejected for version 1. Maximum encoded UTF-8
JSON size: 32,768 bytes.

| Field | Value |
| --- | --- |
| `version` | Integer `1` |
| `peer_id` | The sending desktop's machine id (22-character `b64`), the phone's cache key |
| `revision` | Integer 0 through 2^53−1. Rises by one on every save that changes the list, and survives restarts. `0` with an empty list means nothing was ever saved |
| `shortcuts` | Array of at most 32, in the order the user set. Each is exactly `{id,name,icon,chord}` |

A shortcut: `id` a lowercase UUID, stable across edits; `name` 1 to 48 characters with no control
characters; `icon` one of the 16 symbol ids `app browser copy paste cut undo redo keyboard text
folder media window arrow star code terminal`; `chord` is `{key,modifiers}`. `modifiers` holds
distinct values from `primary cmd ctrl alt shift` in that order (`primary` is `cmd` on macOS and
`ctrl` on Windows and Linux, resolved by the desktop being driven, as in section 12). `key` is a
single lower-case character, or one of `enter esc tab space backspace delete insert home end
page_up page_down left right up down` or `f1` to `f24`. An empty modifier list is valid (`f5`).

The desktop sends the current list when a capable phone's link comes up and again after every
save that changes it. A phone replaces its cache for that `peer_id` only when `revision` is
greater than the cached one, or the cache is empty. It keeps the cache while offline, and re-renders
a placed block at once. Deleting every shortcut sends an empty list with a higher revision; a
placed block stays and shows its empty state. Receivers run a chord by sending the ordinary input
frames of section 7 to the desktop that is controlled, never by anything in this message.

`tools/desktop_shortcuts_vectors.json` holds accepted messages and required rejections for the
independent phone implementations; `core/tests/test_desktop_shortcuts_wire.py` replays them.

## Desktop actions (`desktop_actions_v1`)

Paired desktops may negotiate `desktop_actions_v1` to send a symbolic desktop switch without
changing input ownership. The encrypted message is exactly `{"type":"desktop_action","data":{"action":"next"}}`,
the same with `"previous"`, or `{"type":"desktop_action","data":{"action":"desktop","desktop":N}}` where N is
a strict integer from 1 through 16. Extra data fields, booleans, chords and forwarding destinations
are rejected. Both ends must advertise the capability. Phones cannot send or receive it.

Each handshake keeps the existing sixteen-capability wire limit: desktop peers omit the
phone-only `desktop_context_v1`; phone peers omit `desktop_actions_v1`. The internal identity
may hold both capabilities. This does not change the v6 hello schema or its limit.

The sending app requires an active paired desktop with sending enabled. The receiving app
requires an active paired desktop allowed to drive it, plus local `virtual_desktops.accept_remote`
consent (default false). Permission and connection freshness are checked on receipt and again
before dispatch. Local lock, pause, held-input, platform and configured-shortcut checks still
apply. The receiver resolves the symbolic action using its own settings; a remote action cannot
forward to another peer or cross machines. There is no arrival acknowledgement: successful
queueing or input injection must not be reported as an observed desktop switch. Wayland does
not advertise or execute this capability.

## Selected key routes (media-key extension)

Selected-key support uses the existing `media_keys` capability and an explicit grant exchange,
so the sixteen-capability handshake budget and existing Beam/audio offers are unchanged. A
receiving desktop sends `{"type":"key_route_grants","data":{"keys":["media_next","f8"]}}`
on an authenticated incoming link. This is the exact set of keys that desktop locally permits
from that peer; it grants no keyboard or pointer lease. An empty list revokes all grants.
Legacy peers ignore the unknown control and never emit grants, so a new source keeps its keys
local. A source cannot treat the `media_keys` capability alone as permission.

The optional top-level boolean `keyboard_media` on `key_route_grants` reports whether the
receiver accepts media keys with normal keyboard input. When false, the sender keeps new
media presses local while controlling that peer. Absence preserves legacy behaviour.
This flag grants no selected keys. Their exact list stays in `data.keys` for older peers.

Two optional notices on the same link do not alter those grants. Before refreshing grants,
`media_receive_enabled` carries just a boolean `enabled` to distinguish the main switch from
per-computer permissions. A rejected press can return `key_refused` with just the key name
and a reason from `core.key_routes.REFUSALS`. Only a matching press sent on this connection
within five seconds can produce a notice. Older versions ignore these messages.

The source then sends `{"type":"key_route","data":{"key":"f8","down":true}}`, followed
by the same key with `down:false`. These are bounded control messages, without input sequence
numbers or focus acknowledgements. Only the six media/volume keys and the function/navigation
catalogue in `core/key_routes.py` are valid. Extra fields, modifiers, printable strings and
non-boolean states are rejected. Both maps and wire lists are limited to 32 keys; a local
source grant lists at most 32 canonical machine IDs for each key.

The receiver checks the current authenticated desktop link, `allow_drive`, capability and its
local exact key/source grant on every frame. The source suppresses only after receiving an
explicit grant on its live outbound link. Each physical press pins its normal, local or remote
decision until release. Revocation, disconnect and capture failure release held keys; later
physical releases stay consumed. Normal input and routed input retain separate ownership, so
one source cannot release another source's held key. No route is relayed to another machine.
No new routed presses are accepted during unlocking or when input authority is unavailable.
Secure-desktop and tunnel links cannot send selected-key routes. These settings and grants are
local, off by default and excluded from shared settings and profiles.

## Display peers (`display_peer_v1`)

This desktop-only v6 extension binds one reciprocal return edge to a single ownership visit.
Both authenticated link identities must advertise `display_peer_v1` and `displays`. It grants
no input permission: the receiver's existing `allow_drive` consent and all ordinary focus
refusals still apply. The sender must refuse unsupported transmission, never strip the
extension and take ownership without the negotiated return.

A taking `focus.data` may add `display_peer`, an ordinary edge-shaped object with exactly
`peer`, `kind`, `display`, `side`, `target_display`, `target_side`, `contact_span`, and
`target_span`. `peer` is the authenticated owner's machine ID; `kind` is `edge`; `display` and
`side` must equal the focus landing display and side. Both display keys use the existing
1–64-character display-key grammar. `target_side` is opposite `side`. Each span is a pair of
finite numbers within `[0,1]`, strictly increasing. The focus offset must lie in
`contact_span`. A stay, keyboard-only or mouse-only focus cannot introduce this object.

The receiver validates the locally present guest display, installs this exact return edge
before replying `accept.data.display_peer: true`, and gives it priority over ordinary zones
and local monitor resistance. Acknowledgement does not assert that a hypervisor viewer has
been tested. The owner buffers physical input until the acknowledgement; missing support,
refusal or timeout returns input home without replaying held presses locally. A normal stay
preserves the existing reciprocal edge; only a new visit can install another one.

The geometry is neither persisted nor copied into shared layout/zones. Let-go, disconnect,
permission loss, escape and lock use the ordinary ownership release path, which clears it.
Local guest display-map changes also end the visit, asking the owner to recover on the original
host source display. Re-arm and incoming input both recheck that map. Arrival grace is retained.
The native host must additionally confirm viewer/input ownership each session, recheck live
negotiated capabilities immediately before takeover, reserve the seam ahead of local movement,
and cancel on viewer exit, topology changes or reconnect. Saved assignments alone never arm it.

The sixteen-capability limit is unchanged. For a VM-capable desktop offer, phone layout and
desktop phone-context tags are omitted. Optional `ping_rtt` is omitted when needed for VM or
Beam capacity; input and media capabilities keep their slots. If a VM offer still does not fit,
`display_peer_v1` is omitted and the host assignment stays inactive. With simultaneous VM,
audio and Beam there may be no Beam slot; the existing Beam offer policy retains the base
offer rather than evicting a useful capability. Mobile and unknown peer roles receive no VM
capability. These are link offers; a larger internal identity is not sent unfiltered.

## Headless display media (`headless_display_v1`)

This private v6 extension is a separate encrypted media path for a Beamer-owned headless
display. It is not the PiP `video-v1` mode. No app advertises it by default. `LinkSession` only
creates a session when both admitted desktop identities advertise `headless_display_v1`,
`display_peer_v1` and `displays`. The v6 limit remains 16 capabilities: phone layout tags are
omitted for a headless-capable desktop, `ping_rtt` is omitted when needed, and
`headless_display_v1` is removed if the offer still cannot fit or its required display tags are
missing. The wire limit is never raised.

`headless_offer` and `headless_accept` are closed-schema control objects. Both contain version
1, stream/source/destination, grant, epoch, visit, viewer output, session, mode generation,
display identity and configuration ID. Offers additionally contain one exact mode and UDP
port. Acceptances must echo every binding and the full mode unchanged; only the port may differ.
Source and destination are distinct authenticated 16-byte machine IDs represented as lowercase
hex. The visit, output, session, grant and config values are fresh non-zero 16-byte identities.
Generation and epoch are positive integers, not booleans.

An input takeover for this media path carries optional `focus.data.headless_binding`, alongside
`display_peer`, only when both desktop identities advertise `headless_display_v1`,
`display_peer_v1` and `displays`. The object has exactly `visit_id`, `output_id`, `display_id`,
`mode` and `generation`: the first two are the offer's non-zero lowercase 32-digit hex IDs,
`display_id` is the offer's native source display ID as a display-key string, `mode` is the
exact validated media mode, and `generation` is the offer's mode generation. The focus
`display` and reciprocal `display_peer.display` equal that raw ID on the wire. A headless
binding on a stay or without `display_peer` is malformed.

The source accepts that focus only for its locally approved, currently safe capture, the
configured authenticated viewer identity and the exact current visit, output, mode and owned
display. The media TCP leg and input TCP leg may differ, but both must authenticate as that
same paired peer. Only at the receiver does the raw native ID resolve to the current desktop
display-map index; absence or ambiguity refuses takeover rather than landing on a physical
index with the same spelling. The receiver checks the binding again before deferred landing,
on subsequent input and during re-arm, ending ownership and releasing held input when source
approval, capture, media or display mapping is lost. A same-scope epoch renewal may retain the
previously accepted input grant for at most three seconds while its replacement media offer is
pending; a changed visit, output, mode, generation, display or authenticated peer gets no grace.
On the viewer, a source-side reciprocal return is observed through the owner and closes the
overlay before restoring the local pointer lease.

The mode object is exactly `width`, `height`, `visible`, `scale`, `codec`, `profile`, `level`,
`cadence`, `rate_bps`, `max_access_unit` and `colour`. Width and height are coded pixel
dimensions, each at most 8192 and at most 40 million pixels total. `visible` is an explicit
positive rectangle contained in those coded dimensions; it is the sole displayed and input-mapped
rectangle, so coded padding is outside it and never presented. Visible width and height must divide
exactly by scale. Scale is exactly 1 or 2. The first
format is SDR BT.709 8-bit 4:2:0 (`bt709-sdr420-8`). H.264 uses High profile and levels 4.2 or
5.1 at 30 fps. HEVC uses Main profile and levels 4.1, 5.1, 5.2, 6.1 or 6.2 at 30 or 60 fps.
60 fps requires HEVC. The level must bound both picture samples and samples per second; H.264 also
observes macroblock picture and macroblock-per-second limits. An unsupported tuple is rejected
instead of silently reducing resolution. `rate_bps` is a positive
ceiling up to 100 Mbit/s (at least 1 Mbit/s for 30 fps and 12 Mbit/s for 60 fps). The AU limit
is positive and at most 4 MiB. A 30 fps mode names its actual cadence; it cannot be described as
the 60 fps target.

Only a trusted local controller may create a source offer, and it must pass fresh approval and a
safe source state. A decoded frame, remote request, pairing, or hello cannot create that grant.
The accepted mode, visit, output, generation, display, stream and grant are included in the key
derivation context. Directional keys are derived from the current authenticated link key using
HKDF-SHA256 and the separate `beamer-headless-media-v1\0` domain; PiP, audio and control keys are
not reused. Session, grant, epoch and configuration changes invalidate the old channel. Safety
states and feedback carry the same grant and configuration binding. Unsafe state, stale heartbeat,
link revoke, stop or lock clears channel keys and in-flight fragments. A new visit needs a fresh
grant and decoded IDR.

Media datagrams use ChaCha20-Poly1305 and a distinct `HMD1` packet marker. Each authenticated
fragment binds stream, source, destination, grant, config, epoch, packet sequence, frame number,
capture timestamp, total AU length, fragment index/count and keyframe flag. Datagrams are at
most 1200 bytes. The hard AU maximum is 4 MiB, further clamped to the negotiated mode; the
resulting fragments are bounded to 3961 at the current header size. Replay memory is 8192 packet
sequences. Reassembly retains at most two incomplete frames for 150 ms, drops expired/delivered
frames, and enforces the mode's rate and cadence ceilings. The UDP endpoint comes from the
authenticated control peer plus the negotiated port, never from a host field in the offer.

`ready_for(visit, output, display, mode, generation, *, decoded_idr, reciprocal_accepted,
direction)` is a controller gate, not a native readiness probe. Callers must pass
`direction='receive'`; the sending direction always fails readiness. It checks the receiving
slot only, where `output` is the local viewer's session output identity and `display` is the remote
source's native display identity. It requires the accepted grant, a fresh safe heartbeat, an exact
binding match, a complete authenticated keyframe access unit received on that channel, and
strict-boolean decoded-IDR and reciprocal-return facts from trusted native/route owners. The
received keyframe marker does not prove that a decoder or presentation surface accepted the frame.
No native encoder, decoder, capture source, or packet scheduler is implied by the wire contract.
Until those owners are qualified, callers must leave the capability unadvertised and the headless
route unavailable.

## Open questions

Open. None touches the wire; the recommendation in each is the design 1.5.0 follows until it is
decided.

3. **The Crossing page and missing pairings.** The first design offered a zone to P only when
   every machine that may drive this one is paired with P. Adding a phone that is not paired with
   P would then take away a zone the desktops use. **Recommendation: offer the zone whenever this
   machine is paired with P, arm it only for owners whose `reach` includes P (section 5), and have
   the page name each machine that cannot follow it.**
4. **The jitter warning's threshold.** **Recommendation: warn when, over the last 30 seconds and at
   least 50 samples, the 95th percentile is 20 ms or more above the median**, and show the median
   and that gap in plain words.
5. **A peer that is already paired.** Pairing refuses a machine already in the list once it has
   linked, so to pair again after one side has removed the other, the user removes it on both.
   **Recommendation: keep the refusal**; the window says exactly which machine still has it.

### Paired desktop setup

Desktop clients with the extended `setup_once_v1` capability on both ends may send
`setup_once` on a directly paired encrypted link. Every frame has `type: "setup_once"`
and a `data` object. An edit has `kind: "set"`, a feature name, a positive safe-integer
`revision` and a validated `value`. A receipt has `kind: "ack"` and echoes the
feature and revision. Permission receipts also carry `decision` with `ask`, `allowed`,
`declined` or `withdrawn`. The receiver acknowledges after saving the edit for the current
pairing key. The sender retains the latest unacknowledged edit through disconnects
and restarts and retries it on any eligible link to that peer. A pending decision
is checked at a lower rate until the receiver answers.

Visual portal preferences can apply immediately. Permission requests require a
local decision and never carry an OS permission, file path, screen identifier or
device selection. A false permission value withdraws a pending request. It cannot
revoke permission the recipient granted locally. Replayed edits are acknowledged
without asking again. Each accepted or declined setup decision belongs to that
pairing alone. A restored unanswered request must be repeated on a capable link
before the recipient presents it. A local revocation retries its declined receipt
after reconnect. A late approval for that revision cannot supersede the decline.
Group-only, mobile and server links do not carry these messages.

The setup features are `portal` and `portal_arrival` (visual preferences), plus
`files_receive`, `file_staging`, `clipboard_send`, `clipboard_receive`, `screen_view`,
`keyboard_layout`, `shared_pointer`, `control_send` and `control_receive` (consent).
Direction names describe the recipient's setting. Screen access uses the viewer's
local display approval for this pairing. A binding created by setup is separate
from a manual viewer approval and requires negotiated setup on the viewing link.
Automatic sound and microphone routing
continue to use the separate `audio_approval_v1` exchange on first control.
Setup messages cannot grant audio permission or select a device.

A computer that offers `audio_play_on_v1` accepts a `purpose` on `audio_approval_request`:
`hear` when the sender asks to hear the recipient, `other` for anything else. It also accepts
the blocker `play_on_here` in `audio_follows_status` and `audio_follows_highlight`: the
controlled computer's **Play on** keeps its sound there. Neither is sent to a computer without
the capability, which gets `muted` instead. An acceptance sent by Beamer itself, a request with
the purpose `other`, or one from the opposite direction never lets sound leave the recipient.
A request without a purpose counts only when that visit's sound offer is accepted.
