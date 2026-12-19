#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""MIDI Program Change navigation defaults on pi-Stomp (BLOKAS_ENABLED).

pi-Stomp has no HMI, so fresh profiles default to pedalboard channel 15 and
snapshot channel 16; an untouched existing 0/0 profile is migrated once while
user-set channels and an explicit later disable survive. A connected web
session must not turn pedalboard monitoring off or drop the bank caches on
pi-Stomp, while stock MOD behavior stays unchanged.
"""

import json
import os
import sys
import tempfile
import types
import unittest
from concurrent.futures import Future
from unittest import mock

from tornado.ioloop import IOLoop

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

import mod.host as H
import mod.profile as P


def _run_coroutine(host, msg):
    IOLoop.clear_current()
    ioloop = IOLoop()
    ioloop.make_current()
    try:
        with mock.patch.object(H.gen, 'Task', side_effect=_task, create=True):
            return ioloop.run_sync(lambda: host.process_read_message_body(msg))
    finally:
        ioloop.close(all_fds=True)
        IOLoop.clear_current()


def _task(func, *args, **kwargs):
    # tornado 4.3 has gen.Task; the test runner's tornado 6 does not.
    future = Future()

    def callback(result=True):
        if not future.done():
            future.set_result(result)

    try:
        func(*(args + (callback,)), **kwargs)
    except Exception as e:
        future.set_exception(e)
    return future


class ProfileDefaultsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, 'profile5.json')
        self._old_intermediate = P.Profile.INTERMEDIATE_PROFILE_PATH
        self._old_blokas = P.BLOKAS_ENABLED
        P.Profile.INTERMEDIATE_PROFILE_PATH = self.path

    def tearDown(self):
        P.Profile.INTERMEDIATE_PROFILE_PATH = self._old_intermediate
        P.BLOKAS_ENABLED = self._old_blokas

    def _profile(self):
        with mock.patch.object(P.IOLoop, 'instance'):
            return P.Profile(lambda values, isIntermediate: None, {})

    def _write(self, values):
        with open(self.path, 'w') as fh:
            json.dump(values, fh)

    def test_fresh_pi_stomp_profile_gets_pc_channels(self):
        P.BLOKAS_ENABLED = True
        with mock.patch.object(P.IOLoop, 'instance'):
            profile = P.Profile(lambda values, isIntermediate: None, {})
        self.assertEqual(profile.get_midi_prgch_channels(), (15, 16))

    def test_upstream_profile_keeps_channels_off(self):
        P.BLOKAS_ENABLED = False
        with mock.patch.object(P.IOLoop, 'instance'):
            profile = P.Profile(lambda values, isIntermediate: None, {})
        self.assertEqual(profile.get_midi_prgch_channels(), (0, 0))

    def test_existing_untouched_profile_is_migrated_once(self):
        P.BLOKAS_ENABLED = True
        self._write({'midiChannelForPedalboardsNavigation': 0,
                     'midiChannelForSnapshotsNavigation': 0})
        self.assertEqual(self._profile().get_midi_prgch_channels(), (15, 16))

        # A later explicit disable must survive the next boot.
        with open(self.path) as fh:
            stored = json.load(fh)
        stored['midiChannelForPedalboardsNavigation'] = 0
        stored['midiChannelForSnapshotsNavigation'] = 0
        self._write(stored)
        self.assertEqual(self._profile().get_midi_prgch_channels(), (0, 0))

    def test_existing_user_channels_are_preserved(self):
        P.BLOKAS_ENABLED = True
        self._write({'midiChannelForPedalboardsNavigation': 5,
                     'midiChannelForSnapshotsNavigation': 6})
        self.assertEqual(self._profile().get_midi_prgch_channels(), (5, 6))


class SessionMonitoringTest(unittest.TestCase):
    def setUp(self):
        h = self.host = H.Host.__new__(H.Host)
        h.profile = mock.Mock()
        h.profile.get_midi_prgch_channel.return_value = 15
        h.profile.get_midi_prgch_channels.return_value = (15, 16)
        h.hmi = mock.Mock()
        h.hmi.initialized = False
        h.web_connected = False
        h.web_data_ready_counter = 0
        h.web_data_ready_ok = True
        h.alluserpedalboards = ['keep']
        h.userbanks = ['keep']
        h.sent = []
        h.send_notmodified = lambda msg, *a, **k: h.sent.append(msg)
        h.send_output_data_ready = lambda *a, **k: None
        self._old_blokas = H.BLOKAS_ENABLED

    def tearDown(self):
        H.BLOKAS_ENABLED = self._old_blokas

    def test_pi_stomp_session_keeps_monitoring_and_banks(self):
        H.BLOKAS_ENABLED = True
        called = []
        self.host.start_session(called.append)
        self.assertEqual(called, [True])
        self.assertFalse(any(m == "monitor_midi_program 14 0" for m in self.host.sent))
        self.assertEqual(self.host.alluserpedalboards, ['keep'])
        self.assertEqual(self.host.userbanks, ['keep'])

    def test_upstream_session_disables_monitoring_and_clears_banks(self):
        H.BLOKAS_ENABLED = False
        called = []
        self.host.start_session(called.append)
        self.assertEqual(called, [True])
        self.assertIn("monitor_midi_program 14 0", self.host.sent)
        self.assertEqual(self.host.alluserpedalboards, [])
        self.assertEqual(self.host.userbanks, [])


if __name__ == '__main__':
    unittest.main()
