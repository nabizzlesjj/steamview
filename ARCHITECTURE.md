# Architecture

How SteamView is put together, and why the awkward parts are the way they
are. Read this before changing the focus hook or the resolver.

---

## Overview

```
gamepad focus moves in the library grid
        │
        ▼
  src/steam/focus.ts  ── the Steam-coupled module, feature-flagged ──┐
        │  reports { appid, name, kind, heroUrl, … }                 │  on failure:
        ▼                                                            │  log once,
  debounce (preview_delay_ms), cancel stale requests                 │  disable the
        │                                                            │  overlay only
        ▼                                                            │
  call('get_media_for', entry)  ─────────────────────────────────────┤
        │                                                            │
        ▼                                                     settings + backend
  Python: cache → resolve → cache                              keep working
        │
        ▼
  PreviewOverlay: trailer → screenshots → hero art
```

The frontend is deliberately thin. It reports *which entry is focused*
and renders *whatever media object comes back*. Every judgement about
which URL to prefer, which name matches which store entry, and what to
cache lives in Python, where it is unit-testable without a Deck.

---

## Focus detection and UI injection

This is the part most likely to break on a SteamOS update. It is confined
to two files: `src/steam/bindings.ts` (everything Steam-specific) and
`src/steam/focus.ts` (the listener and the failure policy).

### No Valve component is patched

`routerHook.addGlobalComponent()` renders the overlay through a supported
Decky API. Nothing patches, wraps or mutates a Steam component, so there
is no patch to go stale. The overlay is a sibling of Steam's UI, not a
graft onto it.

It is also `pointer-events: none` and never focusable, so it cannot
intercept gamepad navigation in any state.

### Detection

1. `bindings.spWindow()` locates Steam's UI window. It wraps `findSP()`
   and remembers the last good answer, because `findSP()` searches the
   *active* navigation context — which is the Quick Access Menu's while
   that menu is open, the very moment the preview is usually switched on.
2. The focused element is read from two sources that feed one handler:
   a passive, capture-phase `focusin` listener for an instant response,
   and a 250 ms poll of `document.activeElement` that guarantees one (see
   [Two sources, one answer](#two-sources-one-answer)).
3. Scope check, in `bindings.isInScope`:
   - on a game's **detail page** → ignore. Steam already fills that
     screen with the game's own artwork and Play button.
   - inside `gamepadLibraryClasses.GamepadLibrary` → continue.
   - anything else (the store, the QAM, a context menu) → ignore.
4. `bindings.findAppIdForElement` walks up the React fiber tree from the
   focused element, at most 30 levels, for the first component whose
   props carry an app identity.
5. `appStore.GetAppOverviewByAppID()` turns that id into a full overview,
   which is classified native or shortcut and handed to the backend.

### Why a fiber walk instead of class names

Valve's prop names (`app`, `overview`, `appid`) are semantic and survive
minification. CSS class names are hashed per build. Matching on data
shape is therefore substantially more durable than matching on markup.

The one place class names are unavoidable — scoping to the library — goes
through `@decky/ui`'s class mapper, which resolves them at load time by
module shape. They are lookups, not hardcoded strings.

The detail-page exclusion carries two independent signals, the container
classes *and* the `/library/app/` route, because either can go stale
alone: class names are minified per build, and the route only helps if
Steam's router writes it to the document location.

### Two sources, one answer

Steam moves real DOM focus as the highlight moves, so
`document.activeElement` always names the highlighted capsule. Whether a
`focusin` *event* reaches us is another matter: it depends on which
window holds system focus, which varies by device and changes whenever
the Quick Access Menu opens or closes.

So the event is treated as a fast path and the poll as the guarantee.
Each tick reads `activeElement` (falling back to
`getFocusNavController()` for a highlight that never reached the
document), compares it by identity with the last element either source
handled, and only runs the fiber walk when it changed — one property
read and one comparison per tick otherwise. It skips ticks while the
window is hidden, and stops entirely when the preview is off.

Up to 1.2.0 the poll ran only if no event arrived in the first five
seconds. Combined with the realm bug below, that made the plugin's
behaviour depend on how quickly the user closed the QAM after enabling
it: an early event switched the poll off for good.

### Realms

Decky plugins run in Steam's `SharedJSContext`. The library is rendered
in the separate SP window, and every window has its own `Element`,
`HTMLElement` and friends — so `node instanceof Element` here is **false**
for every node in the library. It fails silently, exactly as if nothing
were focused.

Up to 1.2.0, `focus.ts` checked each `focusin` target that way. Every
event therefore read as "nothing highlighted" and blanked the preview;
it only ever worked because the poll, which read `activeElement`
without the check, put it back 250 ms later — when the poll was running
at all. That is the "appears for a second, then vanishes" report.

DOM checks go through `steam/dom.ts`'s `isElement`, which tests
`nodeType` instead, and an ESLint rule rejects `instanceof` against any
DOM class anywhere in `src/`. A browser harness with the library in a
same-origin iframe — a separate realm, as SP is — reproduced the bug
against the real `focus.ts` and confirms the fix for events delivered
early, late, and not at all.

### Failure policy

`startFocusTracking` returns `{ ok, reason, stop }`. Every callback body
is wrapped; the initial wiring is wrapped; five consecutive handler
exceptions detach tracking entirely and report it through an
`onFailure` callback. Failures log **once**, not per event, so a broken
build cannot spam the console at gamepad-input frequency. A listener
that cannot attach is not fatal on its own: the poll still answers.

On failure the plugin stays loaded: the QAM panel appears, states the
reason inline, and every setting still works. Only the overlay is gone,
and the library is untouched either way.

Switching the preview off and on again is a genuine retry. Tracking is
keyed on what the user asked for, not on whether tracking is up — keyed
on the latter, one failed start could never be retried short of
reloading the plugin.

### If the overlay never mounts

The overlay is rendered through Decky's router hook. When a Steam client
update outpaces the installed Decky — as Steam's September 2026 client
did to Decky 3.2.8 and older, fixed in 3.2.9 — that hook can fail to
attach, and nothing errors: the preview simply never appears, while the
QAM panel, which Decky mounts separately, carries on. The overlay
therefore reports its own mount to the store, and if it has not mounted
within a few seconds of load the panel says so and points at updating
Decky.

### The View button

With **Show preview → When I press View**, nothing appears on its own.
A press shows the highlighted game's preview; a second press, or moving
to another game, hides it. `peek.ts` holds that as a pure state machine
over one value — the `entryKey` the preview was summoned for — and the
debounce is skipped, because the press is itself the signal that the
user has stopped.

`bindings.onViewButton` hears the button through
`SteamClient.Input.RegisterForControllerInputMessages`. Two of that
API's properties are undocumented and handled in `steam/controllerInput.ts`:

- **The callback changed shape between Steam builds.** Older builds pass
  an array of `{ nA: button, bS: pressed }`; newer builds pass
  `(controllerIndex, button, pressed, …)`. The button IDs are the same
  `EGamepadButton` values in both, View being `9`. A plugin that handles
  one shape goes silently dead on the other — the Steamcord plugin hit
  exactly that — so both are parsed.
- **The unregister handle varies:** a function on some builds, an object
  with `unregister()` on others.
- **The IDs are not reliably the published ones.** `@decky/ui` publishes
  View as `9`, and 1.3.0 listened for that; on a Deck, pressing View did
  nothing. Steamcord had already measured the D-pad arriving as 20–23
  rather than the published 4–7 on September 2026 builds. So the button
  is *captured*: **Preview button → Change** listens for the next press
  and stores whatever ID Steam actually sent. A Deck's View button turned
  out to send **35**, which has been the default (`preview_button`) since
  1.3.2. A stored value counts only if `preview_button_captured` is set:
  every save rewrites the whole settings file, so 1.3.0 and 1.3.1 stored
  their default, 9, for anyone who changed any setting, and honouring
  that would have kept the corrected default from ever reaching them. `createCapture` ignores the A press that started it, which Steam
  can report as still held, and a capture that hears nothing says why —
  no messages at all, messages in an unreadable shape, or no fresh press —
  instead of failing quietly.

Presses are taken as edges: a held button that Steam reports again does
not toggle twice. Steam's own callback wrapper swallows exceptions, so
the handler logs its own rather than looking like a dead button.

It is a notification, not an interception — Steam handles the press
exactly as it would without the plugin, so SteamView cannot block,
delay or consume input. The subscription exists only while that mode is
selected and the preview is on.

**Games.** View is commonly a map button, and a preview starting to play
behind a game would be a real cost. Two things stand in the way. Steam
stops passing buttons to its UI once a game has focus — confirmed by
Steamcord's users, whose push-to-talk depends on this API and stopped
working in games for exactly that reason. And a press counts only when
the focus tracker reports a highlighted *library* entry, which a game's
page and Play button are not.

1.3.0 also ignored presses while the SP window reported itself hidden.
What Gamescope reports there is unverified, and a window that always
read as hidden would drop every press — one possible cause of View doing
nothing — so 1.3.1 removed it; the two guards above cover the same case.

If the API is missing, `onViewButton` returns null and the settings
panel says so under the setting, rather than leaving a mode in which
the preview simply never appears.

### Overlay geometry

The overlay renders into a portal host appended to the SP window's body.
This matters: `position: fixed` resolves against the nearest ancestor
carrying a transform, and Steam's content region is transformed for its
page transitions, so a card rendered in place is positioned and clipped
by that region rather than the screen.

The host spans the *library pane* — inset past the search field and
collection tabs above, and the button-hint bar below — so the overlay can
only ever cover the game grid.

Note that Game Mode renders its UI zoomed: a Deck's 1280x800 panel is
roughly an 870x545 CSS viewport, leaving a pane only ~380px tall against
a 377px Large card. The card is clamped to the pane, and when that clamp
binds the media shrinks while the info panel does not.

#### Sizing across displays

Game Mode runs on far more than a Deck — a docked Deck, a Bazzite
desktop, a plain SteamOS install at 1080p, 1440p or 4K — and a card
whose width is a fixed pixel count is right on exactly one of them.

`bindings.measureLibraryPane` reads the rect of Steam's own container,
preferring `CollectionContents` (the grid) and falling back to
`GamepadLibrary` (the whole library page). A rect is only believed if it
plausibly *is* the library: most of the viewport's width, a real slice of
its height, and insets that leave positive space.

`overlayGeometry` then turns that into a card, as pure arithmetic with no
DOM, which is what makes it testable:

- **Width** is a fraction of the pane, the fraction being whatever the
  Deck's tuned width was over the Deck's pane. A Deck therefore
  reproduces 280 / 380 / 480 exactly, and a larger display keeps the
  proportion. It is then clamped to per-size minima and maxima, and to
  the pane itself — the last of which wins outright, since overhanging
  the grid is worse than being narrower than intended.
- **Type, padding and margins** scale with the rendered width, clamped
  to 0.8–1.6, so the proportions tuned by eye survive rather than being
  re-tuned per resolution.
- **Insets** are the *larger* of the measurement and the Deck-verified
  floor (96 top, 72 bottom). Those are CSS pixels, which zoom does not
  change — zoom scales the coordinate space, so Steam's stylesheet keeps
  its numbers and only the viewport grows. Taking the larger can only
  move the pane inward from behaviour already verified on hardware,
  which matters because the element available to measure is sometimes
  the library page rather than the grid, and its top edge then sits
  *above* the search field. Wasted space is a cost; covering the search
  field is a bug.

The pane is re-measured on window resize (docking, undocking, a
resolution change) and once per settled focus, which is the cheapest
moment at which the container is certainly mounted.

#### Dynamic positioning

Optionally the card moves to the side of the pane the highlighted game is
*not* on, so it never covers what the user is looking at.

`bindings.measureFocusCentre` reads the focused element's rect and
returns its centre as a 0..1 fraction of the pane — measured against the
pane rather than the viewport, since a pane inset from the left edge
would otherwise bias every fraction rightwards. It reads
`document.activeElement`, which is safe here for the same reason the
overlay cannot interfere with navigation: the card is `pointer-events:
none` and never focusable, so it can never be the thing measured.

It is sampled at the *settle* point rather than on every focus event.
That is the moment the highlight has stopped moving, so the focused
element really is the capsule the user landed on, and it costs nothing
extra — the pane is being measured there anyway.

`overlayGeometry.nextSide` then applies hysteresis: a dead band of ±0.08
around the middle in which the previous answer stands. Without it,
scrolling along a row that straddles the centre would flip the card on
every step, which is far more distracting than the overlap the feature
exists to prevent. Only the horizontal half is decided; the vertical half
is the user's setting, because that is taste rather than occlusion.

`tests/frontend/overlayGeometry.test.mjs` runs the arithmetic across
Deck, 1080p, 1440p and 4K viewports and asserts the card never outgrows
its pane, never shrinks as the pane grows, and never inverts the size
ordering.

---

## Media resolution

### Entry classification

Two signals, in order of trust: `app_type === EAppType.Shortcut`
(authoritative, from Steam), then the appid falling at or above `2^31`
(Steam's synthetic shortcut range). Real store appids are in the low
millions, so the ranges do not overlap.

### Path A — native Steam app

`appdetails?appids={appid}&l=english&cc=us`, then read `movies[]`,
`screenshots[]`, `short_description` and `genres[]`.

### Path B — non-Steam shortcut

No store appid exists, only a display name. Search `storesearch` with
progressively stripped variants of that name — raw, minus the store
suffix (`(Epic)`, `[GOG]`, `- Ubisoft Connect`), minus the edition suffix
(`Deluxe Edition`, `GOTY`) — score the candidates, and run Path A on the
winner. Failing that, fall back to whatever artwork the client already
holds for the shortcut.

**Ranking is deliberately conservative.** A missed match costs a trailer;
a wrong match shows a different game entirely. A candidate must clear
**0.82** similarity, combining a character ratio with a token-set ratio,
and any disagreement on a numeric token **halves** the score. Roman
numerals are folded to digits first, which is what separates `Grand Theft
Auto V` from `Grand Theft Auto IV` (0.40) while `Cyberpunk 2077 (Epic)`
still matches `Cyberpunk 2077` (1.00). Single-letter numerals are left
alone, because `I`, `V` and `X` are ordinary title words often enough
(`I Am Bread`, `Mega Man X`) that rewriting them would invent matches.

### Trailer selection

In order:

1. **Microtrailer** — `{cdn}/steam/apps/{movie_id}/microtrailer.webm`
   across the Cloudflare, Akamai and Fastly hosts. Valve does not publish
   this path, so it is **probed with a HEAD request** and used only on a
   2xx. The result is cached with the media object, costing one request
   per game ever.
2. **The movie's own 480p `webm`**, which *is* in the API payload and so
   is always correct when present. This is the safety net.
3. **The movie's 480p `mp4`**, for entries with no webm variant.

If Valve moves or removes microtrailers, step 1 stops matching and step 2
takes over with no code change.

**Steam stopped sending trailer files.** Around October 2026 the
`appdetails` payload dropped `webm` and `mp4` from movies; each now
carries only streaming manifests, `dash_av1`, `dash_h264` and
`hls_h264` (reported independently by two other projects whose parsers
broke on it; this session could not reach Steam's API to see it first
hand). Steps 2 and 3 above therefore find nothing on a current payload,
and the microtrailer is the only plain file left. The resolver still
reads 2 and 3 for any payload that carries them.

**With sound.** The microtrailer exists to be a silent hover loop, so it
is the wrong clip when the user turns **Muted** off. Every result also
carries `trailer_stream_url`, the movie's `hls_h264` manifest, accepted
only from a `*.steamstatic.com` host because hls.js fetches every
segment it lists. `trailerSources.ts` orders what to try: with sound,
the stream first, then any legacy file, then the silent clip; muted, the
clip first, then the stream — which is also what gives a game with no
clip a trailer again. The player works down that list, and only when
every source has failed does the overlay drop to screenshots. Keeping
all three in one cached result makes the choice the frontend's; entries
cached before the stream field existed are re-resolved once.

**Why hls.js.** Steam's browser is Chromium 126 by the most recent
reports, and native HLS playback only arrived around Chrome 142, so the
stream is fed through Media Source Extensions by hls.js (Apache-2.0),
added in 1.3.3 with the user's go-ahead. It is the *full* build,
imported as its own pre-minified file because `@decky/rollup` does not
minify (≈620 KB of the bundle). The light build was tested and rejected:
with the audio as a separate rendition — the usual layout for streams
packaged from DASH — it played video with no sound at all.

hls.js runs in the plugin's window while the `<video>` lives in Steam's
SP window. That pairing, the Muted case and the separate-audio case were
tested in Chromium against locally generated HLS streams, with the video
in a separate popup window, and again with hls.js bundled exactly as the
plugin build bundles it: video and audio decoded in every case, and the
transmuxing worker hls.js injects survived bundling. Its configuration
is a preview's, not a player's: capped to the card's size, about ten
seconds buffered.

Playback starts with an explicit `play()` (`src/playback.ts`) rather than
the `autoplay` attribute, so a refusal can be handled. Chromium may
refuse to start a video with sound that no click asked for. Steam's
browser has been seen allowing it — the AudioLoader plugin starts menu
music with a plain `play()` — but if it ever refuses, the trailer plays
silently instead of falling back to screenshots, and the Muted row says
why. Tested in Chromium under both autoplay policies: sound allowed
plays audibly; refused falls back to silent, still playing.

### Metadata language

The title, description and genres come from `appdetails`, which localises
them via its `l=` parameter. That parameter does not take ISO codes: it
takes Valve's own short names — `brazilian`, not `pt-BR`; `koreana`, not
`ko`; `schinese`, not `zh-Hans`. A wrong code does not error, it silently
returns English, which is indistinguishable from the feature not working.

What makes this small is that Steam's client speaks the same vocabulary.
`SteamClient.Settings.GetCurrentLanguage()` returns one of those exact
strings, so "match Steam" is a pass-through rather than a mapping table
— and a mapping table is precisely the thing that would rot.

The value is still validated against a fixed allowlist of the 29 codes on
**both** sides: the frontend so the dropdown cannot offer a dead option,
the backend because it is the side that puts the value in a URL. Anything
unrecognised falls back to English rather than being guessed at. A test
asserts the two lists are identical, since a code offered in one and
rejected by the other is a silent dead end.

Resolution order for a lookup: the language the frontend resolved (it
asked the client, so it wins), then the persisted setting, then English.
The backend never sees `auto` as a language — only the frontend can
resolve it, because only the frontend can see the client.

**Search stays English.** Path B matches a shortcut's display name, which
launchers write in the canonical (usually English) title. Searching
`storesearch` in the display language would return localised names for
the same games and drag the similarity score below the 0.82 threshold,
losing matches for nothing. Matching is not presentation: the game is
found in English, then described in the user's language.

Cache keys carry the language, because the cached payload holds a
localised title, description and genres — without it, switching language
would keep serving the old one until the entry expired. English keys are
left unsuffixed so that upgrading does not invalidate a warm cache.

### Networking

SteamOS ships an outdated CA bundle, and certificate verification fails
inside the Decky plugin process. `http._open` attempts verification
first and falls back to an unverified connection **only** after a genuine
certificate error — never a timeout, DNS failure or HTTP status — logging
once and remembering the decision for the session. What travels over it
is public game metadata; the plugin sends no credentials and nothing
user-identifying.

The only hosts contacted are `store.steampowered.com` and the
`*.steamstatic.com` CDNs. There is no telemetry of any kind.

### Caching

Two layers, memory over disk. Successes live **7 days**; failures live
**1 hour**, so an offline moment does not poison the cache but a
genuinely storeless game is not re-fetched on every pass. Disk is capped
at 600 entries, pruned oldest-first.

Native games key by `app:{appid}`. Shortcuts key by a hash of their
normalised **name**, because synthetic shortcut appids are machine-local
and change if the shortcut is recreated, while the name is what was
actually resolved against.

Duplicate in-flight requests for the same entry are coalesced.

### Failure contract

Every backend method returns a well-formed media object regardless of
input — unparseable entry, upstream failure, read-only filesystem. No
input makes it raise. The `note` field carries why
(`no-confident-match`, `no-store-entry`, `resolve-error`), and one
info-level log line per resolution records the source, resolved appid,
trailer kind and screenshot count.

---

## Risks

| # | Risk | Mitigation |
| --- | --- | --- |
| 1 | Microtrailer path changes or disappears | Probed, never assumed; falls back to Steam's trailer stream |
| 1a | Steam changes its trailer delivery again | Every source is optional and tried in turn; with none, screenshots, as for a game with no trailer |
| 2 | `focusin` stops firing for gamepad nav | Not relied on: the `activeElement` poll always runs, with the nav controller behind it |
| 2a | A DOM check assumes one realm | `isElement` in `steam/dom.ts`; ESLint rejects `instanceof` against DOM classes |
| 2b | Steam outpaces Decky's router hook | The QAM panel detects that the overlay never mounted and says to update Decky |
| 2c | Steam changes the controller-input callback again | Both known shapes parsed; an unknown shape parses to no events, so View mode does nothing rather than misfiring, and the default *Automatically* mode does not depend on it |
| 3 | Valve renames the props the fiber walk looks for | Four candidate paths; all constants in one block in `bindings.ts` |
| 4 | Steam rate-limits `storesearch` on a large library | 3 concurrent max, 7-day cache, backoff honouring `Retry-After` |
| 5 | Video decode costs battery | 480p cap, muted, autoplay delay, teardown on blur, data-saver mode |
| 6 | A SteamOS update breaks the hook entirely | Feature flag: overlay off, library and settings untouched |
| 7 | Valve renames `GetCurrentLanguage` or its return values | Validated against an allowlist; an unknown answer falls back to English, so the preview keeps working in English rather than breaking |
| 8 | Steam's library layout changes so the focused element is not the capsule | Dynamic positioning degrades to the user's static corner; nothing else depends on it |

---

## Not in scope

Restyling the library grid; emulation / ROM / ES-DE local media
integration; per-game manual media overrides; custom themes and
animations. And no telemetry or analytics, ever.
