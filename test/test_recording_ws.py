#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""WebSocket recording commands and failure replies.

Runs the real Session methods against a fake Recorder, so the test does not
need mod-host, JACK or jack_capture. The native utils library is stubbed.
"""

import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if "modtools.utils" not in sys.modules:
    stub = types.ModuleType("modtools.utils")
    stub.__getattr__ = lambda name: mock.MagicMock(name=name)
    sys.modules["modtools.utils"] = stub

import mod.session as session_module
from mod.session import Session


class FakeRecorder:
    def __init__(self):
        self.recording = False
        self.filename = None
        self.started = []
        self.stopped = 0

    def start(self):
        self.recording = True
        self.filename = "2026-12-21_120000.wav"
        self.started.append(self.filename)
        return self.filename

    def stop(self):
        if not self.recording:
            return None
        self.recording = False
        self.stopped += 1
        return self.filename, 1.5


class FakeSocket:
    def __init__(self):
        self.messages = []
        self.request = types.SimpleNamespace(remote_ip="192.168.1.2")

    def write_message(self, message):
        self.messages.append(message)


class RecordingWsTest(unittest.TestCase):
    def setUp(self):
        self.session = Session.__new__(Session)
        self.session.recorder = FakeRecorder()
        self.broadcasts = []
        self.session.msg_callback = self.broadcasts.append
        self.ws = FakeSocket()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        patches = [
            mock.patch.object(session_module, "RECORDINGS_DIR", self.tmp.name),
            mock.patch.object(session_module.shutil, "disk_usage", return_value=mock.Mock(free=10**12)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_start_success_broadcasts_to_all(self):
        self.session.ws_recording_start(self.ws)
        self.assertEqual(self.ws.messages, [])
        self.assertEqual(self.broadcasts, ["recording start 2026-12-21_120000.wav"])

    def test_start_failure_replies_only_to_requester(self):
        self.session.recorder.recording = True
        self.session.recorder.filename = "already.wav"
        self.session.ws_recording_start(self.ws)
        self.assertEqual(self.ws.messages, ["recording error already recording"])
        self.assertEqual(self.broadcasts, [])

    def test_start_refuses_low_disk_space(self):
        with mock.patch.object(session_module.shutil, "disk_usage", return_value=mock.Mock(free=1)):
            self.session.ws_recording_start(self.ws)
        self.assertEqual(self.ws.messages, ["recording error not enough free disk space"])
        self.assertEqual(self.broadcasts, [])

    def test_stop_success_broadcasts_to_all(self):
        self.session.ws_recording_start(self.ws)
        self.broadcasts.clear()
        self.ws.messages.clear()

        self.session.ws_recording_stop(self.ws)
        self.assertEqual(self.ws.messages, [])
        self.assertEqual(self.broadcasts, ["recording stop 2026-12-21_120000.wav 1.5"])

    def test_stop_failure_replies_only_to_requester(self):
        self.session.ws_recording_stop(self.ws)
        self.assertEqual(self.ws.messages, ["recording error not recording"])
        self.assertEqual(self.broadcasts, [])

    def test_reconnect_replay_includes_elapsed(self):
        self.session.websockets = [FakeSocket()]
        self.session.host = types.SimpleNamespace(
            open_connection_if_needed=lambda ws: None,
            web_data_ready_ok=True,
            web_data_ready_counter=0,
        )
        self.session.recorder.recording = True
        self.session.recorder.filename = "2026-12-21_120000.wav"
        self.session.recorder.tstamp = time.time() - 12.3

        replayed = FakeSocket()
        self.session.websocket_opened(replayed, lambda ok: None)

        self.assertEqual(len(replayed.messages), 1)
        self.assertTrue(replayed.messages[0].startswith("recording start 2026-12-21_120000.wav "))
        self.assertAlmostEqual(float(replayed.messages[0].split()[3]), 12.3, places=0)


if __name__ == "__main__":
    unittest.main()
