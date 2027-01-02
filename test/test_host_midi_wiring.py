#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Hardware MIDI wiring across hotplug, board loads and saves.

Runs the real Host load / hotplug / save code against a fake JACK. The native
utils library is replaced by a stub, so no JACK, lilv or mod-host is needed.
"""

import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

import mod.host as H

LK = "Launchkey"
UM = "UM-2"


class Jack:
    def __init__(self):
        self.ports = {}  # name -> (alias, isOutput)
        self.edges = set()

    def hw(self, isAudio, isOutput):
        return [n for n, (_, o) in self.ports.items() if o == isOutput and not isAudio]

    def connect(self, a, b):
        self.edges.add((a, b))
        return True

    def disconnect(self, a, b):
        self.edges.discard((a, b))
        return True


class HostMidiWiringTest(unittest.TestCase):
    def setUp(self):
        self.jack = J = Jack()
        self.boards = {}
        patcher = mock.patch.multiple(H,
            get_jack_hardware_ports=J.hw,
            get_jack_port_alias=lambda n: J.ports.get(n, (None,))[0],
            midi_port_alias_to_name=lambda alias, _: alias,
            connect_jack_ports=J.connect,
            disconnect_jack_ports=J.disconnect,
            charPtrToString=lambda s: s,
            get_pedalboard_info=lambda path: self.boards[path],
            save_last_bank_and_pedalboard=lambda *a: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        h = self.host = H.Host.__new__(H.Host)
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = False
        h.pedalboard_teleports_gen = 0
        self.msgs = []
        h.msg_callback = lambda msg, *a, **k: self.msgs.append(msg)
        h.send_notmodified = lambda *a, **k: None
        h.load_pb_plugins = h.load_pb_snapshots = h.load_pb_parameters = lambda *a: None
        h.snapshot_clear = lambda: None
        h.addressings = mock.MagicMock()
        h.mapper = H.InstanceIdMapper()
        h.midiports, h.connections = [], []
        h.midi_aggregated_mode = h.midi_loopback_enabled = h.first_pedalboard = False
        h.midi_loopback_port = None
        h.jack_external_prefix, h.jack_usbgadget_prefix = "mod-external", "mod-usbgadget_"
        h.first_user_bank, h.current_pedalboard_snapshot_id = 1, 0
        h.transport_sync, h.transport_bpb, h.transport_bpm, h.transport_rolling = "none", 4, 120, False
        h.set_transport_bpb = h.set_transport_bpm = h.set_transport_rolling = lambda *a: None
        h.hasSerialMidiIn = h.hasSerialMidiOut = False
        h.serialmidiconns = {"ttymidi:MIDI_in": [], "ttymidi:MIDI_out": []}
        h.audioportsIn = h.audioportsOut = h.cvportsIn = h.cvportsOut = []
        h.descriptor = {}
        h.init_plugins_data()

    # -- helpers ------------------------------------------------------------------

    def board(self, path, ins, arcs):
        self.boards[path] = {
            'title': path, 'width': 0, 'height': 0, 'version': 0,
            'midi_separated_mode': True, 'midi_loopback': False,
            'hardware': {'midi_ins': [{'symbol': s, 'name': n} for s, n in ins], 'midi_outs': []},
            'connections': [{'source': s, 'target': t} for s, t in arcs],
            'plugins': [], 'timeInfo': {'available': False},
        }

    def load(self, path, *instances):
        self.host.reset(None, lambda ok: None)
        for i in instances:
            self.host.mapper.get_id("/graph/" + i)
        self.host.load(path)

    def plug(self, port, alias):
        self.jack.ports[port] = (alias, False)
        self.host._handle_port_appeared(port, False, 0)

    def unplug(self, port):
        del self.jack.ports[port]
        self.jack.edges = {e for e in self.jack.edges if port not in e}
        self.host.jack_port_deleted(port)

    def serial(self, port, present):
        if present:
            self.host._handle_port_appeared(port, port.endswith("_out"), 0)
        else:
            self.jack.edges = {e for e in self.jack.edges if port not in e}
            self.host.jack_port_deleted(port)

    def ttl(self):
        d = tempfile.mkdtemp()
        self.host.save_state_mainfile(d, "T", "T")
        with open(os.path.join(d, "T.ttl")) as fh:
            return fh.read()

    def saved(self):
        """Returns ({symbol: device name}, [arcs]) as written to the .ttl."""
        ttl = self.ttl()
        devices = dict(re.findall(r'lv2:name "([^"]*)" ;\s*lv2:portProperty \S+ ;\s*lv2:symbol "(midi_\w+)"', ttl))
        arcs = re.findall(r"ingen:tail <([^>]*)> ;\s*ingen:head <([^>]*)>", ttl)
        return {s: n for n, s in devices.items()}, arcs

    # -- stories ------------------------------------------------------------------

    def test_absent_audio_input_survives_save_and_reopen(self):
        h = self.host
        h.audioportsIn = ["capture_1", "capture_2"]
        h.jack_hw_capture_prefix = "system:capture_"
        sent = []
        h.send_notmodified = lambda msg, *a, **k: sent.append(msg)
        arcs = [("capture_1", "synth/in"), ("capture_3", "synth/in")]
        self.board("/original", [], arcs)
        self.load("/original", "synth")

        live = "connect /graph/capture_1 /graph/synth/in"
        missing = "connect /graph/capture_3 /graph/synth/in"
        self.assertIn(live, self.msgs)
        self.assertNotIn(missing, self.msgs)
        instance = h.mapper.get_id_without_creating("/graph/synth")
        self.assertNotIn("connect system:capture_3 effect_%d:in" % instance, sent)
        self.assertIn("connect system:capture_1 effect_%d:in" % instance, sent)
        ttl = self.ttl()
        self.assertIn("lv2:symbol \"capture_3\"", ttl)
        self.assertRegex(ttl, r"lv2:port [^;]*<capture_3>[^;]*;")
        saved_arcs = re.findall(r"ingen:tail <([^>]*)> ;\s*ingen:head <([^>]*)>", ttl)
        self.assertCountEqual(saved_arcs, arcs)
        self.board("/saved", [], saved_arcs)

        self.msgs[:] = []
        self.load("/saved", "synth")
        self.assertIn(live, self.msgs)
        self.assertNotIn(missing, self.msgs)
        self.assertCountEqual(self.saved()[1], arcs)
        h.audioportsIn += ["capture_3", "capture_4"]
        self.msgs[:] = []
        sent[:] = []
        self.load("/saved", "synth")
        self.assertIn(live, self.msgs)
        self.assertIn(missing, self.msgs)
        instance = h.mapper.get_id_without_creating("/graph/synth")
        self.assertIn("connect system:capture_3 effect_%d:in" % instance, sent)
        self.assertIn("connect system:capture_1 effect_%d:in" % instance, sent)
        self.assertCountEqual(self.saved()[1], arcs)

    def test_audio_layout_changes_without_reloading_the_board(self):
        h = self.host
        h.audioportsIn = ["capture_1", "capture_2", "audio_from_slave_1"]
        h.audioportsOut = ["playback_1", "playback_2"]
        h.jack_hw_capture_prefix = "system:capture_"
        self.board("/live", [], [("capture_1", "synth/in")])
        self.load("/live", "synth")
        self.msgs[:] = []

        captures = ["capture_1", "capture_2"]
        playbacks = ["playback_1", "playback_2"]
        h.reconcile_jack_audio_ports(captures + ["capture_3", "capture_4"], playbacks)
        self.assertEqual(self.msgs, [
            "add_hw_port /graph/capture_3 audio 0 Capture_3 3",
            "add_hw_port /graph/capture_4 audio 0 Capture_4 4",
        ])

        extra = ("/graph/capture_3", "/graph/synth/in")
        h.send_modified = lambda msg, callback, **kwargs: callback(True)
        h.connect(*extra, callback=lambda ok: self.assertTrue(ok))
        h.pedalboard_edited = True
        self.msgs[:] = []

        h.reconcile_jack_audio_ports(captures, playbacks)
        self.assertEqual(self.msgs, [
            "disconnect %s %s" % extra,
            "remove_hw_port /graph/capture_3",
            "remove_hw_port /graph/capture_4",
        ])
        self.assertTrue(h.pedalboard_edited)
        self.assertCountEqual(self.saved()[1], [("capture_1", "synth/in"), ("capture_3", "synth/in")])

        h.pedalboard_edited = False
        self.msgs[:] = []
        h.reconcile_jack_audio_ports(captures + ["capture_3", "capture_4"], playbacks)
        self.assertEqual(self.msgs[-1], "connect %s %s" % extra)
        instance = h.mapper.get_id_without_creating("/graph/synth")
        self.assertIn(("system:capture_3", "effect_%d:in" % instance), self.jack.edges)
        self.assertFalse(h.pedalboard_edited)
        self.assertIn("audio_from_slave_1", h.audioportsIn)
        self.msgs[:] = []
        h.reconcile_jack_audio_ports(captures + ["capture_3", "capture_4"], playbacks)
        self.assertEqual(self.msgs, [])

    def test_backend_publication_refreshes_and_repairs_the_live_layout(self):
        h = self.host
        h.jack_backend_identity = None
        h.jack_hw_capture_prefix = "system:capture_"
        h.audioportsIn = ["capture_1", "capture_2"]
        h.audioportsOut = ["playback_1", "playback_2"]
        self.board("/live", [], [("capture_3", "synth/in")])
        self.load("/live", "synth")
        self.msgs[:] = []

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "jack-backend")

            def publish(restart_needed):
                with open(path + ".tmp", "w") as handle:
                    handle.write("CAPTURE=4\nPLAYBACK=2\n" + restart_needed)
                os.replace(path + ".tmp", path)
                h.refresh_jack_audio_ports(path)

            publish("")
            publish("RESTART_NEEDED=1\n")
            self.assertEqual(self.msgs, [])
            publish("RESTART_NEEDED=0\n")
            self.assertEqual(self.msgs[-1], "connect /graph/capture_3 /graph/synth/in")

            instance = h.mapper.get_id_without_creating("/graph/synth")
            edge = ("system:capture_3", "effect_%d:in" % instance)
            self.assertIn(edge, self.jack.edges)
            self.msgs[:] = []

            # A down/up switch between stats ticks can drop a cable without a layout delta.
            self.jack.edges.remove(edge)
            h.refresh_jack_audio_ports(path)
            self.assertNotIn(edge, self.jack.edges)
            publish("RESTART_NEEDED=0\n")
            self.assertIn(edge, self.jack.edges)
            self.assertEqual(self.msgs, [])

    def test_input_only_device_replugged_twice_keeps_its_wiring(self):
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        self.jack.ports["system:midi_capture_2"] = (LK, False)
        self.load("/synth", "synth")

        # JACK never reuses a MIDI port number
        self.unplug("system:midi_capture_2")
        self.plug("system:midi_capture_3", LK)
        self.unplug("system:midi_capture_3")
        self.plug("system:midi_capture_4", LK)

        self.assertIn(("system:midi_capture_4", "effect_0:in"), self.jack.edges)
        self.assertEqual(self.saved(), ({"midi_capture_4": LK}, [("midi_capture_4", "synth/in")]))

    def test_absent_device_wiring_is_saved_and_applied_on_plug(self):
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        self.load("/synth", "synth")

        self.assertEqual(self.saved(), ({"midi_capture_2": LK}, [("midi_capture_2", "synth/in")]))
        self.plug("system:midi_capture_5", LK)
        self.assertIn(("system:midi_capture_5", "effect_0:in"), self.jack.edges)

    def test_unplugged_device_wiring_is_saved(self):
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        self.jack.ports["system:midi_capture_2"] = (LK, False)
        self.load("/synth", "synth")
        self.unplug("system:midi_capture_2")

        self.assertEqual(self.saved(), ({"midi_capture_2": LK}, [("midi_capture_2", "synth/in")]))

    def test_absent_device_keeps_wiring_when_another_device_has_its_number(self):
        self.jack.ports["system:midi_capture_2"] = (UM, False)
        self.host.midiports = [["system:midi_capture_2", UM, []]]
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        self.load("/synth", "synth")

        self.assertEqual(self.saved(), ({"midi_capture_2": UM, "midi_capture_100": LK},
                                        [("midi_capture_100", "synth/in")]))
        self.plug("system:midi_capture_3", LK)
        self.assertEqual({a for a, b in self.jack.edges if b == "effect_0:in"}, {"system:midi_capture_3"})

    def test_plugged_device_given_an_absent_devices_number_keeps_its_wiring(self):
        self.board("/synth", [("midi_capture_5", LK), ("midi_capture_2", UM)], [("midi_capture_2", "synth/in")])
        self.load("/synth", "synth")

        self.plug("system:midi_capture_5", UM)
        self.unplug("system:midi_capture_5")
        self.plug("system:midi_capture_6", UM)

        self.assertIn(("system:midi_capture_6", "effect_0:in"), self.jack.edges)
        self.assertEqual(self.saved(), ({"midi_capture_6": UM, "midi_capture_100": LK},
                                        [("midi_capture_6", "synth/in")]))

    def test_unchecked_device_plugged_in_is_cut_from_mod_host(self):
        self.board("/synth", [("midi_capture_2", LK)], [])
        self.load("/synth")
        self.jack.edges.add(("system:midi_capture_3", "mod-host:midi_in"))  # mod-host's own auto-connect
        self.plug("system:midi_capture_3", UM)

        self.assertNotIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)

    def mod_host_connects(self, port):
        self.jack.edges.add((port, "mod-host:midi_in"))
        self.host.jack_midi_in_connected(port)

    def test_unchecked_device_is_cut_when_mod_host_connects_after_plug_in(self):
        self.board("/synth", [("midi_capture_2", LK)], [])
        self.load("/synth")
        self.plug("system:midi_capture_3", UM)
        self.mod_host_connects("system:midi_capture_3")

        self.assertNotIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)

    def test_checked_device_and_midi_through_stay_when_mod_host_connects(self):
        self.board("/synth", [("midi_capture_2", LK)], [])
        self.load("/synth")
        self.plug("system:midi_capture_3", LK)
        self.plug("system:midi_capture_1", "alsa_pcm:Midi-Through/midi_capture_1")
        self.mod_host_connects("system:midi_capture_3")
        self.mod_host_connects("system:midi_capture_1")

        self.assertIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)
        self.assertIn(("system:midi_capture_1", "mod-host:midi_in"), self.jack.edges)

    def test_connection_in_aggregated_mode_is_left_alone(self):
        self.board("/synth", [], [])
        self.load("/synth")
        self.host.midi_aggregated_mode = True
        self.jack.ports["system:midi_capture_3"] = (UM, False)
        self.mod_host_connects("system:midi_capture_3")

        self.assertIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)

    def test_midi_through_feeds_mod_host_after_a_switch(self):
        self.board("/synth", [("midi_capture_2", LK)], [])
        self.load("/synth")
        self.plug("system:midi_capture_1", "alsa_pcm:Midi-Through/midi_capture_1")

        self.assertIn(("system:midi_capture_1", "mod-host:midi_in"), self.jack.edges)

    def test_checked_device_plugged_in_feeds_mod_host(self):
        self.board("/synth", [("midi_capture_2", LK)], [])
        self.load("/synth")
        self.plug("system:midi_capture_3", LK)

        self.assertIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)

    def test_load_cuts_unchecked_devices_from_mod_host_but_not_serial_midi(self):
        for port in ("system:midi_capture_3", "ttymidi:MIDI_in"):
            self.jack.ports[port] = (port, False)
            self.jack.edges.add((port, "mod-host:midi_in"))
        self.board("/synth", [], [])
        self.load("/synth")

        self.assertEqual({a for a, b in self.jack.edges if b == "mod-host:midi_in"}, {"ttymidi:MIDI_in"})

    def test_switch_back_from_aggregated_cuts_unchecked_devices(self):
        self.board("/synth", [("MIDI_in", "Serial")], [])
        self.boards["/synth"]['hardware']['midi_outs'] = [{'symbol': 'MIDI_out', 'name': 'Serial'}]
        self.jack.ports["system:midi_capture_3"] = (UM, False)
        self.load("/synth")
        self.assertEqual(self.host.midiports[0][0], "system:MIDI_in;system:MIDI_out")

        self.host.set_midi_devices_change_mode(True)
        self.jack.edges.add(("system:midi_capture_3", "mod-host:midi_in"))  # mod-host reconnect on leaving aggregated
        self.host.set_midi_devices_change_mode(False)
        self.host.set_midi_devices_separated(["system:MIDI_in;system:MIDI_out"])

        self.assertNotIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)
        self.assertEqual([p[0] for p in self.host.midiports], ["system:MIDI_in;system:MIDI_out"])

    def test_device_checked_again_feeds_mod_host(self):
        self.jack.ports["system:midi_capture_3"] = (UM, False)
        self.board("/synth", [], [])
        self.load("/synth")
        self.host.set_midi_devices_separated(["system:midi_capture_3"])

        self.assertIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)
        self.host.set_midi_devices_separated([])
        self.assertNotIn(("system:midi_capture_3", "mod-host:midi_in"), self.jack.edges)

    def test_reloading_while_absent_wires_once(self):
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        for _ in range(3):
            self.load("/synth", "synth")
        self.plug("system:midi_capture_3", LK)

        self.assertEqual(self.host.connections, [("/graph/midi_capture_3", "/graph/synth/in")])

    def test_switching_board_while_absent_drops_old_wiring(self):
        self.board("/synth", [("midi_capture_2", LK)], [("midi_capture_2", "synth/in")])
        self.board("/other", [], [])
        self.load("/synth", "synth")
        self.load("/other", "synth")
        self.plug("system:midi_capture_3", LK)

        self.assertEqual((self.host.connections, self.saved()[1]), ([], []))

    # -- serial (DIN) MIDI --------------------------------------------------------

    SERIAL_ARCS = [("serial_midi_in", "synth/in"), ("synth/out", "serial_midi_out")]

    def test_serial_ports_that_restart_keep_their_wiring(self):
        self.host.hasSerialMidiIn = self.host.hasSerialMidiOut = True
        self.board("/synth", [], self.SERIAL_ARCS)
        self.load("/synth", "synth")
        del self.msgs[:]

        self.serial("ttymidi:MIDI_in", False)
        self.serial("ttymidi:MIDI_out", False)
        self.assertEqual(self.msgs, ["remove_hw_port /graph/serial_midi_in",
                                     "remove_hw_port /graph/serial_midi_out"])
        self.assertEqual(self.host.connections, [])
        self.assertEqual(self.saved()[1], self.SERIAL_ARCS)

        del self.msgs[:]
        self.serial("ttymidi:MIDI_in", True)
        self.serial("ttymidi:MIDI_out", True)
        self.assertEqual(self.msgs, ["add_hw_port /graph/serial_midi_in midi 0 Serial_MIDI_In 0",
                                     "connect /graph/serial_midi_in /graph/synth/in",
                                     "add_hw_port /graph/serial_midi_out midi 1 Serial_MIDI_Out 0",
                                     "connect /graph/synth/out /graph/serial_midi_out"])
        self.assertEqual(self.jack.edges, {("ttymidi:MIDI_in", "effect_0:in"),
                                           ("effect_0:out", "ttymidi:MIDI_out")})
        self.assertEqual(self.saved()[1], self.SERIAL_ARCS)

    def test_serial_ports_absent_at_load_are_saved_and_wired_on_appear(self):
        self.board("/synth", [], self.SERIAL_ARCS)
        self.load("/synth", "synth")

        self.assertEqual(self.host.connections, [])
        ttl = self.ttl()
        self.assertIn("<serial_midi_in>", ttl)
        self.assertIn("<serial_midi_out>", ttl)
        self.assertEqual(self.saved()[1], self.SERIAL_ARCS)

        self.serial("ttymidi:MIDI_in", True)
        self.assertEqual(self.host.connections, [("/graph/serial_midi_in", "/graph/synth/in")])
        self.assertEqual(self.saved()[1], self.SERIAL_ARCS)

    def test_serial_wiring_stays_with_its_board(self):
        self.board("/synth", [], self.SERIAL_ARCS)
        self.board("/other", [], [])
        self.load("/synth", "synth")
        self.load("/other", "synth")
        self.serial("ttymidi:MIDI_in", True)

        self.assertEqual((self.host.connections, self.saved()[1]), ([], []))
        self.assertIn("<serial_midi_in>", self.ttl())
        self.assertNotIn("<serial_midi_out>", self.ttl())

    def test_serial_port_in_aggregated_mode_is_only_noted(self):
        self.host.midi_aggregated_mode = True
        self.serial("ttymidi:MIDI_in", True)
        self.assertEqual((self.host.hasSerialMidiIn, self.msgs), (True, []))
        self.serial("ttymidi:MIDI_in", False)
        self.assertEqual((self.host.hasSerialMidiIn, self.msgs), (False, []))


if __name__ == "__main__":
    unittest.main()
