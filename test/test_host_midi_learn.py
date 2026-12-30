#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
MIDI learn sessions and direct mapping, over the websocket.

Runs the real Host and Addressings against ModHost, a model of how mod-host keeps its
MIDI mappings. After every test the two must agree. The native utils library is stubbed.
"""

import sys
import types
import unittest
from unittest import mock

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

from tornado.concurrent import Future

import mod.host as H
from mod.addressings import Addressings, MIDI_PITCHBEND_AS_CC
from mod.session import Session

GAIN = "/graph/amp/gain"
TONE = "/graph/amp/tone"
MIX = "/graph/delay/mix"
BYPASS = "/graph/delay/:bypass"
CV = "/cv/graph/lfo/out"


class ModHost:
    """One slot per port. A learn waits in the port's own slot, and skips CCs in use."""

    def __init__(self, report):
        self.report = report
        self.slots = {}  # (instance id, symbol) -> [cc or None, minimum, maximum]
        self.learning = None
        self.full = False
        self.received = []

    def send(self, msg, callback=None, datatype=None):
        self.received.append(msg)
        cmd, args = msg.split(" ", 1)
        ok = getattr(self, cmd)(*args.split(" "))
        if callback is not None:
            callback(ok)

    def midi_learn(self, instance_id, symbol, minimum, maximum):
        if self.learning is not None:
            del self.slots[self.learning]
        self.learning = (int(instance_id), symbol)
        self.slots[self.learning] = [None, float(minimum), float(maximum)]
        return True

    def midi_map(self, instance_id, symbol, channel, controller, minimum, maximum):
        if self.full:
            return False
        self.slots[(int(instance_id), symbol)] = [(int(channel), int(controller)), float(minimum), float(maximum)]
        return True

    def midi_unmap(self, instance_id, symbol):
        key = (int(instance_id), symbol)
        if self.learning == key:
            self.learning = None
        return self.slots.pop(key, None) is not None

    def cv_unmap(self, instance_id, symbol):
        return True

    def move(self, controller, value=0.5, channel=0):
        for (instance_id, symbol), (cc, _, _) in self.slots.items():
            if cc == (channel, controller):
                self.report("param_set %d %s %f" % (instance_id, symbol, value))
                return
        if self.learning is not None:
            key, self.learning = self.learning, None
            self.slots[key][0] = (channel, controller)
            self.report("midi_mapped %d %s %d %d %f %f %f" % (key + (channel, controller, value) +
                                                              tuple(self.slots[key][1:])))


def task(func, *args, **kwargs):
    """gen.Task, which the tornado the tests run on no longer has."""
    future = Future()
    func(*args, callback=future.set_result, **kwargs)
    return future


class Client:
    def __init__(self):
        self.told = []
        self.write_message = self.told.append


class HostMidiLearnTest(unittest.TestCase):
    def setUp(self):
        h = self.host = H.Host.__new__(H.Host)
        self.sent = []
        h.msg_callback = self.sent.append
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = False
        h.crashed = False
        h.midi_learn = None
        h.mapper = H.InstanceIdMapper()
        h.addressings = Addressings()
        self.modhost = ModHost(h.process_read_message_body)
        h.send_modified = h.send_notmodified = self.modhost.send
        h.plugins = {}
        for instance, symbols in (("/graph/amp", ("gain", "tone", "enabled")), ("/graph/delay", ("mix",))):
            h.plugins[h.mapper.get_id(instance)] = {
                'instance': instance, 'uri': "urn:x", 'bypassCC': (-1, -1), 'bypassed': False,
                'ports': dict((s, 0.5) for s in symbols), 'midiCCs': dict((s, (-1, -1, 0.0, 1.0)) for s in symbols),
                'addressings': {}, 'designations': ("enabled", None, None, None, None),
            }
        for patcher in (mock.patch.object(H, "is_plugin_bypassable", lambda uri: True),
                        mock.patch.object(H.gen, "Task", task, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = Session.__new__(Session)
        self.session.host = h
        self.pedal = Client()
        self.other = Client()

    def tearDown(self):
        h, learning = self.host, self.modhost.learning
        waiting = h.midi_learn and (h.midi_learn.instance_id, h.midi_learn.portsymbol)
        self.assertEqual(waiting, learning)
        slots = dict((k, tuple(v)) for k, v in self.modhost.slots.items() if k != learning)
        records = {}
        for held in h.addressings.midi_addressings.values():
            for a in held:
                key = (a['instance_id'], a['port'])
                self.assertNotIn(key, records)
                self.assertIs(h.plugins[a['instance_id']]['addressings'][a['port']], a)
                records[key] = ((a['midichannel'], a['midicontrol']), a['minimum'], a['maximum'])
        records.pop(learning, None)
        self.assertEqual(records, slots)

    def learn(self, port, client=None):
        self.session.ws_midi_learn(port, 0.0, 1.0, client or self.pedal)

    def assign(self, port, controller, owner="-", minimum=0.0, maximum=1.0, channel=0):
        self.session.ws_midi_assign(port, channel, controller, minimum, maximum, owner, self.pedal)

    def address(self, port, actuator_uri):
        done = mock.Mock()
        instance, symbol = port.rsplit("/", 1)
        self.host.address(instance, symbol, actuator_uri, "", 0.0, 1.0, 0.5, 0, {}, done)
        done.assert_called_once_with(True)

    def cc(self, port):
        instance, symbol = port.rsplit("/", 1)
        held = self.host.plugins[self.host.mapper.get_id(instance)]['addressings'].get(symbol)
        return held and held['midicontrol']

    def maps(self):
        return [m.split(" ", 1)[1] for m in self.sent if m.startswith("midi_map ")]

    def saved(self, port):
        instance, symbol = port.rsplit("/", 1)
        return self.host.plugins[self.host.mapper.get_id(instance)]['midiCCs'][symbol]

    # learning

    def test_free_cc_completes(self):
        self.learn(GAIN)
        self.assertFalse(self.host.pedalboard_edited)
        self.modhost.move(20)
        self.assertEqual(self.maps(), ["/graph/amp gain 0 20 0.000000 1.000000"])
        self.assertTrue(self.host.pedalboard_edited)
        self.assertEqual(self.pedal.told, [])

    def test_new_cc_replaces_the_old_one(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        self.modhost.move(21)
        self.assertEqual(self.cc(GAIN), 21)

    def test_own_cc_can_be_learned_again(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        self.modhost.move(20)
        self.assertEqual(self.cc(GAIN), 20)
        self.assertEqual(self.pedal.told, [])

    def test_used_cc_is_offered_and_not_taken(self):
        self.assign(MIX, 7)
        self.assign(BYPASS, 8)
        self.learn(GAIN)
        self.modhost.move(7)
        self.modhost.move(8)
        self.assertEqual(self.pedal.told, ["midi_learn_in_use /graph/delay/mix 0 7",
                                           "midi_learn_in_use /graph/delay/:bypass 0 8"])
        self.assertEqual((self.cc(MIX), self.cc(BYPASS), self.cc(GAIN)), (7, 8, None))
        self.modhost.move(20)
        self.assertEqual(self.cc(GAIN), 20)

    def test_values_that_did_not_come_from_a_cc_are_not_offered(self):
        self.learn(GAIN)
        self.host.process_read_message_body("param_set %d tone 0.3" % self.host.mapper.get_id("/graph/amp"))
        self.assertEqual(self.pedal.told, [])

    def test_old_mapping_is_still_saved_while_learning(self):
        self.assign(GAIN, 20, minimum=0.2, maximum=0.8)
        self.learn(GAIN)
        self.assertEqual(self.saved(GAIN), (0, 20, 0.2, 0.8))

    def test_ports_that_cannot_be_mapped(self):
        for port in ("/graph/gone/x", "/graph/amp/gone", "/graph/amp/enabled"):
            self.learn(port)
            self.assign(port, 9)
            self.assertEqual(self.pedal.told, ["midi_learn_ended " + port, "midi_assign_refused " + port])
            del self.pedal.told[:]
        self.assertEqual(self.modhost.received, [])

    def test_mapping_of_another_type_goes_once_a_cc_is_learned(self):
        amp = self.host.plugins[self.host.mapper.get_id("/graph/amp")]
        cv = {'actuator_uri': CV, 'instance_id': self.host.mapper.get_id("/graph/amp"), 'port': "tone"}
        for change in (lambda: self.modhost.move(20), lambda: self.assign(TONE, 21)):
            amp['addressings']['tone'] = cv
            self.host.addressings.cv_addressings[CV] = {'name': "LFO", 'addrs': [cv]}
            self.learn(TONE)
            self.session.ws_midi_learn_cancel(TONE, self.pedal)
            self.assertIs(amp['addressings']['tone'], cv)
            self.learn(TONE)
            change()
            self.assertEqual(self.host.addressings.cv_addressings[CV]['addrs'], [])
            self.assertIn("cv_unmap %d tone" % cv['instance_id'], self.modhost.received)
            self.assertIn(self.cc(TONE), (20, 21))
            self.session.ws_midi_unassign(TONE, self.pedal)

    # ending a learn

    def test_cancel_restores(self):
        self.assign(GAIN, 20, minimum=0.2, maximum=0.8)
        del self.sent[:]
        self.learn(GAIN)
        self.session.ws_midi_learn_cancel(GAIN, self.pedal)
        self.modhost.move(30)
        self.assertEqual(self.maps(), [])
        self.assertEqual(self.cc(GAIN), 20)
        self.assertEqual(self.pedal.told, [])

    def test_only_its_client_can_cancel(self):
        self.learn(GAIN)
        self.session.ws_midi_learn_cancel(GAIN, self.other)
        self.session.ws_midi_learn_cancel(MIX, self.pedal)
        self.modhost.move(20)
        self.assertEqual(self.cc(GAIN), 20)

    def test_closed_socket_cancels_its_own(self):
        session = self.session
        session.websockets = [self.pedal, self.other, Client()]
        self.assign(GAIN, 20)
        self.learn(GAIN)
        session.websocket_closed(self.other, lambda ok: None)
        self.assertIsNotNone(self.host.midi_learn)
        session.websocket_closed(self.pedal, lambda ok: None)
        self.assertIsNone(self.host.midi_learn)

    def test_second_learn_ends_the_first(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        self.learn(MIX, self.other)
        self.assertEqual(self.pedal.told, ["midi_learn_ended " + GAIN])
        self.modhost.move(30)
        self.assertEqual((self.cc(GAIN), self.cc(MIX)), (20, 30))

    def test_late_report_of_an_ended_learn_is_ignored(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        late = []
        self.modhost.report = late.append
        self.modhost.move(30)
        self.session.ws_midi_learn_cancel(GAIN, self.pedal)
        self.host.process_read_message_body(late[0])
        self.assertEqual(self.cc(GAIN), 20)

    def test_removed_plugin_ends_the_learn(self):
        self.learn(MIX)
        with mock.patch.object(H, "get_plugin_info", side_effect=RuntimeError):
            self.host.remove_plugin("/graph/delay", mock.Mock()).exception()
        self.assertEqual(self.pedal.told, ["midi_learn_ended " + MIX])
        self.modhost.midi_unmap(self.host.mapper.get_id("/graph/delay"), "mix")

    def test_closed_client_does_not_break_the_caller(self):
        self.pedal.write_message = mock.Mock(side_effect=H.WebSocketClosedError)
        self.learn(GAIN)
        self.learn(MIX, self.other)
        self.modhost.move(20)
        self.assertEqual(self.cc(MIX), 20)

    # assigning

    def test_assign_moves_no_value(self):
        self.assign(GAIN, 7)
        self.assertEqual([m.split(" ")[0] for m in self.modhost.received], ["midi_map"])
        self.assertEqual(self.maps(), ["/graph/amp gain 0 7 0.000000 1.000000"])

    def test_takeover_releases_first(self):
        self.assign(MIX, 7)
        del self.modhost.received[:]
        del self.sent[:]
        self.learn(GAIN)
        self.modhost.move(7)
        self.assign(GAIN, 7, owner=MIX)
        self.assertEqual(self.maps(), ["/graph/delay mix -1 -1 0.0 1.0", "/graph/amp gain 0 7 0.000000 1.000000"])
        self.assertEqual([m.split(" ")[0] for m in self.modhost.received],
                         ["midi_learn", "midi_unmap", "midi_unmap", "midi_map"])
        self.assertEqual(self.pedal.told, ["midi_learn_in_use /graph/delay/mix 0 7"])
        self.assertEqual(self.saved(MIX), (-1, -1, 0.0, 1.0))

    def test_stale_owner_is_refused_and_the_learn_goes_on(self):
        self.assign(MIX, 7)
        self.learn(GAIN)
        for cc, owner in ((7, "-"), (7, TONE), (8, MIX)):
            self.assign(GAIN, cc, owner=owner)
        self.assertEqual(self.pedal.told, ["midi_assign_refused " + GAIN] * 3)
        self.assertEqual(self.cc(MIX), 7)
        self.modhost.move(20)
        self.assertEqual(self.cc(GAIN), 20)

    def test_range_change(self):
        for port in (GAIN, BYPASS):
            self.assign(port, 7)
            self.assign(port, 7, minimum=0.2, maximum=0.8)
            self.session.ws_midi_unassign(port, self.pedal)
            self.assertIsNone(self.cc(port))
        self.assertEqual(self.pedal.told, [])

    def test_invalid_cc_or_range_is_refused(self):
        self.assign(GAIN, 128)
        self.assign(GAIN, 7, channel=16)
        self.assign(GAIN, 7, minimum=1.0, maximum=0.0)
        self.assertEqual(len(self.pedal.told), 3)

    def test_mapping_refused_by_mod_host_is_forgotten(self):
        self.modhost.full = True
        self.assign(GAIN, 7)
        self.assertEqual(self.pedal.told, ["midi_assign_refused " + GAIN])
        self.assertIsNone(self.cc(GAIN))

    def test_unassign_ends_a_learn_on_the_same_port(self):
        self.assign(GAIN, 7)
        self.learn(GAIN)
        self.session.ws_midi_unassign(GAIN, self.pedal)
        self.assertIsNone(self.cc(GAIN))

    # sharing with address(), which the web page uses

    def test_browser_learn_ends_ours(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        self.address(MIX, H.kMidiLearnURI)
        self.assertEqual(self.pedal.told, ["midi_learn_ended " + GAIN])
        self.modhost.move(30)
        self.assertEqual((self.cc(GAIN), self.cc(MIX)), (20, 30))

    def test_browser_learn_on_the_port_we_are_learning(self):
        self.assign(GAIN, 20)
        self.learn(GAIN)
        self.address(GAIN, H.kMidiLearnURI)
        self.modhost.move(30)
        self.assertEqual(self.cc(GAIN), 30)

    def test_ours_ends_a_browser_learn(self):
        self.address(MIX, H.kMidiLearnURI)
        self.learn(GAIN)
        self.modhost.move(30)
        self.assertEqual((self.cc(GAIN), self.cc(MIX)), (30, None))

    def test_browser_unlearn_while_learning(self):
        for start in (lambda: self.learn(GAIN), lambda: self.address(GAIN, H.kMidiLearnURI)):
            self.assign(GAIN, 20)
            start()
            self.address(GAIN, H.kMidiUnlearnURI)
            self.assertIsNone(self.cc(GAIN))

    def test_browser_learn_never_gets_offers(self):
        self.assign(MIX, 7)
        self.address(GAIN, H.kMidiLearnURI)
        self.modhost.move(7)
        self.modhost.move(20)
        self.assertEqual(self.cc(GAIN), 20)

    def test_pitch_bend_range_change(self):
        self.assign(GAIN, MIDI_PITCHBEND_AS_CC)
        self.address(GAIN, "/midi-custom_Ch.1_Pbend")
        self.assertEqual(self.cc(GAIN), MIDI_PITCHBEND_AS_CC)


if __name__ == "__main__":
    unittest.main()
