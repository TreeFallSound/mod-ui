#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The edited flags: pedalboard_edited and snapshot_edited.

A change a client made as an edit sets them. A performance (feedback from mod-host,
transport) sets only pedalboard_modified. The native utils library is stubbed.
"""

import os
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
from mod.session import Session

INSTANCE = "/graph/amp"


class HostEditedTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        h = self.host = H.Host.__new__(H.Host)
        h.msg_callback = self.sent.append
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = False
        h.mapper = H.InstanceIdMapper()
        self.instance_id = h.mapper.get_id(INSTANCE)
        h.plugins = {self.instance_id: {'ports': {}, 'midiCCs': {}, 'addressings': {}, 'bypassed': False}}
        h.addressings = mock.MagicMock()

        s = self.session = Session.__new__(Session)
        s.host = h
        s.msg_callback_broadcast = lambda *a: None
        s.screenshot_needed = False
        h.param_set = h.bypass = h.set_position = lambda *a: None
        h.patch_set = lambda *a: True

    def broadcasts(self, name):
        return [m for m in self.sent if m.startswith(name + " ")]

    def test_setters_broadcast_only_on_change(self):
        self.host.pedalboard_edited = True
        self.host.pedalboard_edited = True
        self.host.pedalboard_edited = False
        self.host.snapshot_edited = False
        self.host.pedalboard_modified = True
        self.assertEqual(self.broadcasts("pedalboard_edited"), ["pedalboard_edited 1", "pedalboard_edited 0"])
        self.assertEqual(self.broadcasts("snapshot_edited"), [])
        self.assertEqual(self.broadcasts("pedalboard_modified"), ["pedalboard_modified 1"])

    def test_client_param_and_bypass_edit_board_and_snapshot(self):
        for port in (INSTANCE + "/gain", INSTANCE + "/:bypass"):
            self.host.clear_edited()
            self.session.ws_parameter_set(port, 1.0, None)
            self.assertTrue(self.host.pedalboard_edited, port)
            self.assertTrue(self.host.snapshot_edited, port)

    def test_client_patch_set_edits_board_and_snapshot(self):
        self.session.ws_patch_set(INSTANCE, "urn:model", "p", "/x.nam", None)
        self.assertTrue(self.host.pedalboard_edited)
        self.assertTrue(self.host.snapshot_edited)

    def test_client_perform_is_not_an_edit(self):
        self.session.ws_parameter_perform(INSTANCE + "/gain", 1.0, None)
        self.assertFalse(self.host.pedalboard_edited)
        self.assertFalse(self.host.snapshot_edited)

    def test_plugin_move_edits_board_only(self):
        self.session.ws_plugin_position(INSTANCE, 10, 20, None)
        self.assertTrue(self.host.pedalboard_edited)
        self.assertFalse(self.host.snapshot_edited)

    def test_feedback_param_set_is_a_performance(self):
        for port in ("gain", ":bypass"):
            self.host.process_read_message_body("param_set %d %s 1.0" % (self.instance_id, port))
        self.assertTrue(self.host.pedalboard_modified)
        self.assertFalse(self.host.pedalboard_edited)
        self.assertFalse(self.host.snapshot_edited)

    def test_midi_learn_edits_board(self):
        self.host.process_read_message_body("midi_mapped %d gain 0 7 0.5 0.0 1.0" % self.instance_id)
        self.assertTrue(self.host.pedalboard_edited)
        self.assertFalse(self.host.snapshot_edited)

    def test_save_captures_current_snapshot_and_clears(self):
        h = self.host
        h.pedalboard_snapshots = [{'name': 'A', 'data': 'stored'}, {'name': 'B', 'data': 'stored'}]
        h.current_pedalboard_snapshot_id = 1
        h.snapshot_make = lambda name: {'name': name, 'data': 'live'}
        h.save_state_to_ttl = h.send_notmodified = lambda *a, **k: None
        h.mark_edited(True)

        with tempfile.TemporaryDirectory() as root, \
             mock.patch.multiple(H, LV2_PEDALBOARDS_DIR=root,
                                 get_all_user_pedalboard_names=lambda: [],
                                 save_last_bank_and_pedalboard=lambda *a: None):
            h.pedalboard_path = ""
            h.save("Board", False, lambda *a: None)

        self.assertEqual(h.pedalboard_snapshots[0]['data'], 'stored')
        self.assertEqual(h.pedalboard_snapshots[1], {'name': 'B', 'data': 'live'})
        self.assertFalse(h.pedalboard_edited)
        self.assertFalse(h.snapshot_edited)


if __name__ == "__main__":
    unittest.main()
