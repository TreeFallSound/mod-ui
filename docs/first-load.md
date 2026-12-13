# First load: what happens, and where the time goes

What the browser does between a WebSocket connect and the board being usable, with the
measured cost of each part. Evidence only: it records what the code does and what the
device measures, not what should change. Line numbers are against
`merge/upstream-mod-ui-2026-12` at `1ebcd104`.

Measured on a pi-Stomp v3 (Pi 4, Chromium, headless, 20 plugins on the board, 685
installed plugins), three runs.

## The phases

```
loading_start ──► add × N ──► loading_end ──► GUIs render ──► fit ──► overlay hides
     │             │              │                              │
   overlay      placeholders   bulk fetch                   adapt(forced)
   shows        registered     + snapshot name
```

| Phase | Where | Measured |
|---|---|---|
| `loading_start` → overlay visible | `host.js:628`, `wait.js:21` (`show(250)`) | same tick as the event |
| `add` messages, placeholders registered | `host.js:466` (`plugins[instance] = {x, y}`) | **5 ms** for 20 plugins |
| `loading_end` | `host.js:632` | **270 ms** after page start (3 runs: 243–300) |
| plugin GUIs render and get positions | `modgui.js` → `pedalboard.js:1933` | **+320 ms** |
| fit runs, overlay starts hiding | `pedalboard.js:1671` → `wait.js:25` (`hide(250)`) | **+148 ms** |
| overlay actually gone | `hide(250)` animation | **+268 ms** |

`loading_end` → overlay hidden totals **~736 ms**. The three parts are independent, so
they are worth reading separately:

- **320 ms is work.** The GUIs are arriving and being given positions.
- **148 ms is polling granularity.** `callAdaptLater` reschedules at a fixed 200 ms
  (`pedalboard.js:1660`), so the fit runs on average half an interval after the last GUI
  is placed.
- **268 ms is the fade.** `WaitMessage.stop()` calls `hide(250)` (`wait.js:25`). Nothing
  waits on it; it is animation.

## What gates the fit

`scheduleAdapt` (`pedalboard.js:1625`) debounces to `callAdaptLater`
(`pedalboard.js:1643`). Before laying the board out, `callAdaptLater` polls two
conditions and reschedules itself every 200 ms while either holds:

1. `pb_loading` is true (`host.js:8`, cleared in `finishLoading`, `host.js:689`) — the
   load's own flag.
2. **Any registered plugin has no `position` method** (`pedalboard.js:1653-1654`). A
   placeholder — `{x, y}`, registered from the `add` message — has no `position`, so
   every plugin still rendering counts as pending.

That second condition is what the 320 ms is: the fit cannot run until the last GUI has
been built. In `adapt`, the same distinction decides whether a plugin contributes its
size or only its coordinates (`pedalboard.js:1466`).

The poll is abandoned after 10 s (`pedalboard.js:1659`), so a plugin that never arrives
cannot hold the board forever.

## What the overlay waits on

`pedalboard.js:1669-1687`:

```js
self.data('pedalboardFinishedLoading')(function () {
    self.pedalboard('adapt', forcedUpdate)
    self.data('wait').stopIfNeeded()
    ...
})
```

`stopIfNeeded()` (`wait.js:29`) hides the overlay only when no per-plugin waits are
registered. It is inside the callback, so it runs after `adapt`.

`pedalboardFinishedLoading` (`desktop.js:1743`) calls back **synchronously** on a first
load: it clears `loadingPeldaboardForFirstTime` and calls
`onPedalboardFirstLoadComplete`, which starts the plugin-bar search as a separate,
unsupervised operation (`desktop.js:1431`) and then calls the callback immediately.

Consequence, measured: the overlay does not wait for the plugin-bar search. In one run
the overlay was gone at 963 ms and `effectBox search` began at 711 ms but ran
fire-and-forget; `showPlugins` did not start until 855 ms, after the overlay was gone.
The plugin bar renders 685 plugins at one `renderPlugin` per `setTimeout(..., 1)`
(`effects.js:365`), which continues well after the board is usable.

## Things that are not on the critical path

Measured, not assumed:

- **`scheduleAdapt` call volume.** ~218 calls per load, of which ~146 arrive during the
  load with `forced=false`. They do not extend the wait: by then `callAdaptLater` is in
  its poll branch, which reschedules on its own timer rather than restarting. Adding a
  load-time gate that drops those calls measured as **no change** (see the note in
  `docs/upstream-first-load.md`).
- **`adapt` itself.** 0 ms of profile samples. It is not where the time goes.
- **The plugin bar.** Starts after the overlay is gone; does not delay interaction.

## Dependency graph

```
WS loading_start (host.js:628)
  ├─ pb_loading = true
  ├─ pendingPlugins = []
  └─ wait.start() → overlay fades in (250ms)

WS add × N (host.js:466)
  ├─ plugins[instance] = {x, y}        ← placeholder, no position()
  ├─ adapt(true)  per plugin           ← fits against placeholders only (x, y)
  └─ pendingPlugins.push(...)

WS loading_end (host.js:632)
  ├─ GET /effect/bulk        ┐ in parallel
  ├─ GET /snapshot/name      ┘
  └─ finishLoading() when both return
       ├─ addPlugin × N → GUI renders, icon gets .position()
       ├─ scheduleAdapt(true)        ← forced: the fit that ends the load
       ├─ pb_loading = false
       └─ desktop.init()

scheduleAdapt(forced) (pedalboard.js:1625)
  └─ debounce → callAdaptLater (:1643)
       └─ polls every 200ms while pb_loading OR a plugin lacks position()
            └─ 10s cap (:1659)
                 └─ pedalboardFinishedLoading() (desktop.js:1743)
                      ├─ on first load: onPedalboardFirstLoadComplete (desktop.js:1431)
                      │    ├─ effectBox('search')     ← fire-and-forget, does not gate
                      │    └─ callback() immediately  ← synchronous on a first load
                      └─ callback: adapt(forced), then wait.stopIfNeeded()
                           └─ stop() → hide(250)
```

## What the fork did differently

Recorded because both differences are easy to assume are still present, and neither is.

The pre-merge fork (`origin/merge/upstream-mod-ui-2026-10`, commits `43cde7fb` and
`40eb3876`, June 2026) attacked this in two ways:

1. **`stopIfNeeded()` hoisted out of the `pedalboardFinishedLoading` callback.** In the
   fork this helped because the fork's `pedalboardFinishedLoading` chained the callback
   behind `effectBox('search')` plus a 500 ms timer, so the callback — and the overlay —
   really did wait for the plugin search. On this branch that chaining is gone
   (`desktop.js:1743` calls back synchronously), so hoisting the call changes nothing.
2. **A `bulkLoading` gate suppressing non-forced `scheduleAdapt` during a load**, plus a
   fixed ~400 ms drain instead of a restart-per-call timer. Ported onto this branch, the
   gate measured as no change: `callAdaptLater`'s poll already keeps knob-image bumps
   from restarting anything.

Neither is a loss: the current branch reaches the same end by different means.

## How to measure

The interval that answers "how long does a load feel" is `loading_end` → overlay hidden.
`loading_end` is handled when the last plugin message has been processed, so everything
after it is the browser's own work.

- `loading_end` arrives as a WebSocket message; wrap `window.WebSocket` before the page
  script runs and record `performance.now()` on it.
- The overlay is `.screen-loading.blocker`. It is always in the DOM and toggled by
  `show()`/`hide()`, so watch its `style` attribute with a `MutationObserver` and record
  when `display` leaves and returns to `none`. Do not test `offsetParent` or
  `getComputedStyle` at page load to find it: it is `display:none` from the start.
- To tell work from animation, additionally record when `WaitMessage.stop()` is called
  (patch `desktop.pedalboard.data('wait').stop`) and when every plugin in
  `desktop.pedalboard.data('plugins')` has a `position`. The gap between those two is the
  poll interval plus the fade.
- Chrome's `longtask` observer over the same window shows whether the time is one
  blocking task or many small ones. After the two fixes in `upstream-first-load.md`
  there are no long tasks on this board; the remaining time is not CPU-bound.
- Switching boards for a comparison: setting the board server-side and then loading a
  fresh tab is unreliable if the tab is opened first — the earlier tab's own connect can
  reload the previous board. Verify `desktop.title` and
  `Object.keys(desktop.pedalboard.data('plugins')).length` inside the page rather than
  trusting that the board you asked for is the one that loaded. An earlier version of
  this measurement did not, and every row compared the same board.
