# Mapping MIDI from a WebSocket client

How a client such as pi-Stomp maps a control to a parameter. These messages go through `Host.address()`, like the web page's `POST /effect/parameter/address/`. `<port>` is `/graph/<instance>/<symbol>` or `/pedalboard/<symbol>`, and `<symbol>` can be `:bypass`. Channels count from 0. CC 131 is pitch bend.

| To mod-ui | |
|---|---|
| `midi_learn <port> <min> <max>` | Map the next free CC that moves. Until then the old mapping stays on record, and is what gets saved |
| `midi_learn_cancel <port>` | Stop, and put the old mapping back |
| `midi_assign <port> <channel> <cc> <min> <max> <owner>` | Map this CC, taking it from the port `<owner>`, or `-` if it should be free. The value doesn't change until the control moves. Also changes a range |
| `midi_unassign <port>` | Remove the mapping |

| From mod-ui | Sent to | |
|---|---|---|
| `midi_map <instance> <symbol> <channel> <cc> <min> <max>` | All | The only proof that a mapping exists. `-1 -1` means it is gone |
| `midi_learn_in_use <port> <channel> <cc>` | The learner | A CC that already controls `<port>` moved. The learn goes on |
| `midi_learn_ended <port>` | The learner | The learn could not start, or something else ended it |
| `midi_assign_refused <port>` | The sender | Nothing changed: `<owner>` is out of date, the port can't be mapped, or it had no mapping to remove |

## Rules

- A learn started here keeps the old mapping on record until a new one arrives. One started by the web page drops it first: no socket owns that learn, so nothing would put the mapping back if the page were closed.
- mod-host has one learn at a time, so mod-ui does too, and a newer one ends the older. A learn belongs to the socket that started it, and ends when that socket closes.
- mod-host never learns a CC that is in use. Keep it that way: X/Y pads move two CCs at once, and learn finds the second by skipping the first.
- That CC still works while a learn waits. mod-host reports the value it changed, which is how mod-ui knows the control moved. Values set by a client or a snapshot are not reported, but a plugin that changes its own mapped port is.
- mod-host learns in the parameter's own slot. `midi_map` does not stop it from waiting, so ending a learn takes `midi_unmap`, then `midi_map` with the old mapping.
- mod-host applies a CC only to the first port that has it, so the old owner is released first.
- A learn can end while mod-host's report of it is on its way. `midi_mapped` for a port that isn't learning is ignored.
