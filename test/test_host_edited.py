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

from tornado.concurrent import Future
from tornado.ioloop import IOLoop

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

import mod.host as H
from mod.session import Session

INSTANCE = "/graph/amp"


# The pedal's Tornado has gen.Task; newer ones dropped it.
def _task(func, *args):
    future = Future()
    func(*args, callback=future.set_result)
    return future


class HostEditedTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        h = self.host = H.Host.__new__(H.Host)
        h.msg_callback = self.sent.append
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = h._mainfile_stale = False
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

    def _board_with_snapshots(self, gain_b=0.2):
        h = self.host
        h.descriptor = {}
        h._mainfile_stale = False
        plugin = h.plugins[self.instance_id]
        plugin.update(instance=INSTANCE, ports={'gain': 0.1}, parameters={}, preset="", designations=())
        h.plugins[H.PEDALBOARD_INSTANCE_ID] = {'preset': ""}
        h.addressings.was_last_load_current_aborted.return_value = False
        h.transport_bpm = h.transport_bpb = 4.0
        def param_set(port, value, callback):
            plugin['ports'][port.rsplit("/", 1)[1]] = value
            if callback:
                callback(True)
        h.param_set = param_set
        h.paramhmi_set = lambda i, s, v, callback: callback(True)
        def snap(name, gain):
            return {'name': name, 'data': {'amp': {'bypassed': False, 'preset': "", 'parameters': {}, 'ports': {'gain': gain}}}}
        h.pedalboard_snapshots = [snap("A", 0.1), snap("B", gain_b)]
        h.current_pedalboard_snapshot_id = 0

    def _load(self, idx):
        done = []
        with mock.patch.object(H.gen, "Task", _task, create=True):
            IOLoop.current().run_sync(lambda: self.host.snapshot_load(idx, False, {}, done.append))
        self.assertEqual(done, [True])

    def test_leaving_a_snapshot_drops_its_edit_and_the_board_mark(self):
        for gain_b in (0.2, 0.1):
            self._board_with_snapshots(gain_b)
            self.session.ws_parameter_set(INSTANCE + "/gain", 0.9, None)
            self.assertTrue(self.host.pedalboard_edited and self.host.snapshot_edited)
            self._load(1)
            self.assertFalse(self.host.pedalboard_edited or self.host.snapshot_edited)
            self._load(0)
            self.assertEqual(self.host.plugins[self.instance_id]['ports']['gain'], 0.1)
            self.assertFalse(self.host.pedalboard_edited or self.host.snapshot_edited)

    def test_a_board_edit_survives_a_snapshot_load(self):
        self._board_with_snapshots()
        self.session.ws_plugin_position(INSTANCE, 1, 2, None)
        self._load(1)
        self.assertTrue(self.host.pedalboard_edited)

    def test_a_snapshot_saved_alone_leaves_the_board_edited(self):
        self._board_with_snapshots()
        self.session.ws_parameter_set(INSTANCE + "/gain", 0.9, None)
        self.host.snapshot_save()
        self.host.snapshot_edits_saved()
        self._load(1)
        self.assertTrue(self.host.pedalboard_edited)
        self.assertFalse(self.host.snapshot_edited)

    def test_a_port_newer_than_a_snapshot_gets_the_boards_value(self):
        self._board_with_snapshots()
        h = self.host
        h.plugins[self.instance_id]['ports']['quality'] = 1.0
        h.pedalboard_snapshots[0]['data']['amp']['ports']['quality'] = 1.0
        with tempfile.TemporaryDirectory() as bundle:
            with open(os.path.join(bundle, "snapshots.json"), "w") as fh:
                H.json.dump({'current': 0, 'snapshots': h.pedalboard_snapshots}, fh)
            h.load_pb_snapshots(bundle)
        self.session.ws_parameter_set(INSTANCE + "/quality", 0.5, None)
        self._load(1)
        self.assertEqual(h.plugins[self.instance_id]['ports'], {'gain': 0.2, 'quality': 1.0})
        self.assertFalse(h.pedalboard_edited or h.snapshot_edited)

    def test_a_value_the_load_skips_keeps_the_board_edited(self):
        self._board_with_snapshots()
        del self.host.pedalboard_snapshots[1]['data']['amp']['ports']['gain']
        self.session.ws_parameter_set(INSTANCE + "/gain", 0.9, None)
        self._load(1)
        self.assertTrue(self.host.pedalboard_edited)


if __name__ == "__main__":
    unittest.main()
