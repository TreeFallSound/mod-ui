# For upstream: two first-load fixes

Two changes in this fork belong in mod-audio/mod-ui. Both came out of profiling a
pi-Stomp first load, and neither is pi-Stomp specific — a MOD Dwarf with the same
number of installed plugins and cables pays the same cost.

Commits here: `29310a4f` ("First load: one teleport post per load, and index plugins on
demand").

## 1. One teleport POST per load, not one per cable

**Symptom.** Loading any pedalboard sent 121 `POST /pedalboard/teleports/` on a
25-plugin board. Every one carried the same map, with the generation the server had
just sent. On a device that is a serial queue of writes in the middle of a load.

**Cause.** `connect()` aborts through `disconnect()` when the input is already taken:

```js
if (self.pedalboard('connected', output, input)) {
    self.pedalboard('disconnect', jack)
```

During a load every cable hits that branch, and `disconnect()` ends with
`self.pedalboard('teleportsChanged', [])`, which POSTs the whole map. `connect()` already
takes `skipModified` for this exact reason — its own comment says *"during a load: the
map came from the server, posting it back is noise"* — but `disconnect()` had no such
branch. `resetData()` shows the same awareness: it sets `teleportsTeardown` specifically
so teardown "saves pointless writes". The load path simply was not covered.

**Fix.** `disconnect(jack, skipModified)` passes the flag to `teleportsChanged` as
`skipPost`; the load path (`connect(...)`, the `finalActions` in the bundle loader) passes
`true`; `finishTeleportLoad()` posts the finished map once at the end of the load.

Worth noting for review: the single end-of-load post is *not* a redundant write.
`set_teleports()` on the server ignores a map identical to the one it holds, so an
unchanged board does not get marked modified. Posting only at load end also means the map
reflects a complete board rather than a snapshot of a half-built one.

**Suggested test.** In our fork: `test/js/teleport.test.js`, "disconnect during a load
posts no teleport map". It fails if `disconnect` stops honouring `skipModified`.

## 2. Build the plugin search index on demand, not on every load

**Symptom.** ~1.4 s long task on the main thread of every first page load, before the
board was interactive.

**Cause.** `effects.js` calls `desktop.resetPluginIndexer(allplugins)` as soon as
`/effect/list` answers. That builds a lunr index over every installed plugin — 685 on
this device, and the payload is 609 KB. Every *read* of that index is inside an
`if (term)` branch (two in `cloudplugin.js`, one in `effects.js`), so a load never
touches it.

**Fix.** `resetPluginIndexer` parks the data and drops any built index;
`searchPluginIndexer(term)` builds it on the first search; all three call sites use the
accessor. The deferred build costs the same wall time once, but it is paid when the user
actually types in the search box instead of blocking the board from appearing.

Measured on the device: overlay-hidden-after-`loading_end` went from 1936 ms to ~950 ms,
and the long task disappeared.

## Measuring it

`loading_end` → overlay hidden is the useful interval: `loading_end` is when the last
plugin message has been handled, so anything after it is the browser's own work. The
overlay is `.screen-loading.blocker`; it hides via `stop()`, so watch its `style`
attribute. Chrome's `longtask` observer over the same window catches the blocking work.

## Not fixed here

`adapt()` itself is not the cost (0 ms of samples). After these two fixes a load still
spends ~736 ms between `loading_end` and the board being interactive, but none of it is
blocking work: ~320 ms is plugin GUIs arriving, ~148 ms is the 200 ms poll interval in
`callAdaptLater`, and ~268 ms is the loading overlay's 250 ms fade. See
[`docs/first-load.md`](first-load.md) for the phase-by-phase evidence and how to measure
it.
