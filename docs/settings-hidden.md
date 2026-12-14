# MOD features hidden on pi-Stomp

pi-Stomp runs this UI on hardware that is not a MOD device. Several screens upstream
adds are reachable here but cannot work, because they assume files, services or a
device bus that only MOD images have. They are hidden in the browser rather than
deleted: the server routes stay as upstream wrote them, so the diff against upstream
stays small and turning one back on is a one-line change.

Most of the list lives in one block in `html/index.html`, guarded by `BLOKAS_ENABLED`
(`true` on pi-Stomp, set by `pi-gen-pistomp`'s `mod-ui.service`). The exception is the
Tone3000 entry at the end, which is gated where it is built rather than on the main page,
because it appears inside each plugin's file selector.

## Hidden, and why

### Settings screen (`#mod-settings`)

The whole screen assumes `/data`. pi-Stomp's data dir is `/home/pistomp/data`
(`MOD_DATA_DIR`), and `/data` does not exist, so every write there fails:

| Screen | What it does | Result on pi-Stomp |
|---|---|---|
| Device | shows Unit, Build Date | reads `/etc/mod-release/`, absent → `---` |
| Audio | Copy mono output buffer | writes `/data/jack-mono-copy`; `jackdrc` has no mono handling |
| Audio | Buffer size | `POST /set_buffersize/N` changes mod-host's block size, not jackd's `-p`, and the readout still reports the new size as applied |
| Audio | Separate S/PDIF outs | Duo X only |
| Updates | Update channel | stored but nothing reads it |
| Updates | Start update mode | MOD restore partition |
| Updates | Control Chain firmware | MOD peripheral bus |
| Backup & Restore | all | shells out to `mod-backup`, which is not installed on pi-Stomp |
| Developer | JACK Net Manager | writes `/data/enable-netmanager` |
| Developer | Restart controller screen | writes `/data/autorestart-hmi`; the request fails with HTTP 500 |
| Maintenance | Reflash controller | needs the HMI |
| Maintenance | Delete user data | `rm -rf` then restarts `jack2`; our unit is `jack.service` |

Re-enabling this properly is its own project: it needs a pi-Stomp variant of
`/system/prefs` and `/system/exechange` that uses `DATA_DIR` and maps the settings
that do apply (see the follow-up in `~/dev/upstream-merge-2026-12.md` §11.4).

### Plugin Store (`#mod-cloud-plugins`)

The store filters by `bin_compat`, taken from `/etc/mod-hardware-descriptor.json`.
pi-Stomp has no such file, so the page sends `bin_compat=Unknown` and
`api.mod.audio/v2/lv2/plugins` answers with an empty list. With no cloud results the
store shows only the plugins already installed, which the Constructor already lists.

PatchStorage is the store that serves this hardware: it filters by
`platforms=8046&targets=8280` (`rpi-aarch64`) and returns 367 plugins. Keeping one
store that works beats two where one is always empty.

To re-enable, either give the image a hardware descriptor with `bin-compat`, or point
the store at a different compatibility value.

### Control Chain Devices (`#mod-devices`)

MOD's peripheral bus. pi-Stomp drives its LCD, encoders and switches directly, so the
window can only report no devices. Its firmware check also reaches
`download.mod.audio`.

### Tone3000 entry (`Browse tones`, `.file-list-btn-t3k`)

The merge brings upstream's Tone3000 integration: a "Browse tones" row and a T3K button
on NAM-model, cabinet/IR ports, which open TONE3000's OAuth popup and download the
selected model into `user-files/NAM Models`.

Three things are needed before that can be offered:

| Needed | Who provides it | State here |
|---|---|---|
| Publishable key (`t3k_pub_…`, the OAuth `client_id`) | the vendor, once per product | not configured |
| Registered `redirect_uri` | agreed with TONE3000 | the device origin is user-variable (`pistomp.local`, a LAN IP, port 80) |
| Commercial agreement | TONE3000 | required for a company's hardware; sign-off comes before release |

With no key, `get_t3k_api_key()` returns empty, so `t3k_available()` is false and the
entry points are not built at all (`parameter.t3k` in `html/js/modgui.js` drives both the
button and the row). This is a removal, not a disabled control: leaving the button and
ending on the splash's "No Tone3000 API key is configured on the system" is the bug this
avoids. `T3KIntegration.startSelectFlow` also returns immediately, so a stale reference
cannot open the popup.

`T3K_ENABLED` (`mod/settings.py`, default `1`) is the build's own switch on top of that:
the entry appears only when the switch is on **and** a key resolves. Pin
`T3K_ENABLED=0` in `mod-ui.service` to keep it off even after a key is added. The splash
copy is still upstream's ("MOD Audio … friends at Starless", MOD's logo), so the page
must be rebranded before the feature is turned on. See issue #264.

## Changed, not hidden

### Report a problem

The button stays: on pi-Stomp it reports to
`https://github.com/TreeFallSound/pi-stomp/issues` instead of a MOD forum topic.
`PI_STOMP_FEEDBACK_URL` overrides it. The dialog wording is neutral ("paste it into a
new report") because the target is a forum on MOD and an issue tracker here.
