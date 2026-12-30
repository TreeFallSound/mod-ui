#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The MIDI mappings a connecting client is told about, after a range change.

Runs the real Host.address against the real Addressings. The native utils
library is stubbed, and nothing is sent to mod-host.
"""

import sys
import types
import unittest
from unittest import mock

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

import mod.host as H
from mod.addressings import Addressings

INSTANCE = "/graph/amp"
CC = "/midi-custom_Ch.1_CC#7"


class HostMidiMappingsTest(unittest.TestCase):
    def setUp(self):
        h = self.host = H.Host.__new__(H.Host)
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = False
        h.msg_callback = lambda msg: None
        h.send_modified = lambda msg, callback, datatype: callback(True)
        h.midi_learn = None
        h.mapper = H.InstanceIdMapper()
        h.addressings = Addressings()
        self.instance_id = h.mapper.get_id(INSTANCE)
        h.plugins = {self.instance_id: {
            'uri': "urn:amp", 'bypassCC': (-1, -1), 'bypassed': False,
            'ports': {'gain': 0.5}, 'midiCCs': {'gain': (-1, -1, 0.0, 1.0)}, 'addressings': {},
        }}
        patcher = mock.patch.object(H, "is_plugin_bypassable", lambda uri: True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def learn(self, port):
        self.host.midi_learn = H.MidiLearn(self.instance_id, INSTANCE, port, None)
        self.host.process_read_message_body("midi_mapped %d %s 0 7 0.5 0.0 1.0" % (self.instance_id, port))

    def address(self, port, actuator_uri, minimum=0.0, maximum=1.0):
        done = mock.Mock()
        self.host.address(INSTANCE, port, actuator_uri, "", minimum, maximum, 0.5, 0, {}, done)
        done.assert_called_once_with(True)

    def reported(self):
        msgs = []
        self.host.addressings.registerMappings(msgs.append, {self.instance_id: INSTANCE})
        return [m for m in msgs if m.startswith("midi_map ")]

    def test_range_change_replaces_the_mapping(self):
        self.learn("gain")
        self.address("gain", CC, 0.2, 0.8)
        self.assertEqual(self.reported(), ["midi_map /graph/amp gain 0 7 0.200000 0.800000"])

    def test_unlearn_after_range_changes_leaves_nothing(self):
        for port in ("gain", ":bypass"):
            self.learn(port)
            self.address(port, CC, 0.2, 0.8)
            self.address(port, CC, 0.0, 1.0)
            self.address(port, H.kMidiUnlearnURI)
            self.assertEqual(self.reported(), [], port)

    def test_range_change_keeps_other_parameters_on_the_same_cc(self):
        self.learn("gain")
        self.learn(":bypass")
        self.address("gain", CC, 0.2, 0.8)
        self.assertEqual(self.reported(), ["midi_map /graph/amp :bypass 0 7 0.000000 1.000000",
                                           "midi_map /graph/amp gain 0 7 0.200000 0.800000"])


if __name__ == "__main__":
    unittest.main()
