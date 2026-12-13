# MOD features hidden on pi-Stomp

pi-Stomp runs this UI on hardware that is not a MOD device. Several screens upstream
adds are reachable here but cannot work, because they assume files, services or a
device bus that only MOD images have. They are hidden in the browser rather than
deleted: the server routes stay as upstream wrote them, so the diff against upstream
stays small and turning one back on is a one-line change.

The list lives in one block in `html/index.html`, guarded by `BLOKAS_ENABLED`
(`true` on pi-Stomp, set by `pi-gen-pistomp`'s `mod-ui.service`).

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

## Changed, not hidden

### Report a problem

The button stays: on pi-Stomp it reports to
`https://github.com/TreeFallSound/pi-stomp/issues` instead of a MOD forum topic.
`PI_STOMP_FEEDBACK_URL` overrides it. The dialog wording is neutral ("paste it into a
new report") because the target is a forum on MOD and an issue tracker here.
