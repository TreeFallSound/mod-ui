#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 pi-Stomp
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Controls page's requests, against a stand-in for pi-Stomp's socket."""

import json
import os
import shutil
import tempfile
import unittest

from mod.controls import ControlsError, ControlsRelay, board_path, board_paths


class FakeSocket(object):
    def __init__(self, broken=False):
        self.sent = []
        self.broken = broken

    def write_message(self, msg):
        if self.broken:
            raise IOError("closed")
        self.sent.append(msg)

    def last(self):
        cmd, request_id, body = self.sent[-1].split(" ", 2)
        assert cmd == "controls_request"
        return request_id, json.loads(body)


class ControlsRelayTest(unittest.TestCase):
    def setUp(self):
        self.timers = {}
        self.relay = ControlsRelay(self.call_later, self.timers.pop)
        self.pistomp = FakeSocket()

    def call_later(self, _seconds, fn):
        handle = object()
        self.timers[handle] = fn
        return handle

    def assertFails(self, future, status):
        self.assertTrue(future.done())
        with self.assertRaises(ControlsError) as caught:
            future.result()
        self.assertEqual(caught.exception.status, status)

    def test_a_request_gets_its_own_reply(self):
        self.relay.connected(self.pistomp)
        first = self.relay.request({'op': "get"})
        first_id, body = self.pistomp.last()
        second = self.relay.request({'op': "summary"})
        second_id, _ = self.pistomp.last()
        self.assertEqual(body, {'op': "get"})

        self.relay.replied(self.pistomp, second_id + ' {"counts": {}}')
        self.assertFalse(first.done())
        self.relay.replied(self.pistomp, first_id + ' {"text": "two words"}')
        self.assertEqual(first.result(), {'text': "two words"})
        self.assertEqual(second.result(), {'counts': {}})
        self.assertEqual(self.timers, {})

    def test_no_pistomp_fails_at_once(self):
        self.assertFails(self.relay.request({}), 503)

    def test_silence_fails_after_the_time_limit(self):
        self.relay.connected(self.pistomp)
        future = self.relay.request({})
        request_id, _ = self.pistomp.last()
        list(self.timers.values())[0]()
        self.assertFails(future, 504)
        self.relay.replied(self.pistomp, request_id + " {}")  # too late, and harmless

    def test_a_refusal_carries_the_message(self):
        self.relay.connected(self.pistomp)
        future = self.relay.request({})
        self.relay.replied(self.pistomp, self.pistomp.last()[0] + ' {"error": "No such control"}')
        self.assertFails(future, 400)
        self.assertEqual(str(future.exception()), "No such control")

    def test_unreadable_reply(self):
        self.relay.connected(self.pistomp)
        future = self.relay.request({})
        self.relay.replied(self.pistomp, self.pistomp.last()[0] + " {")
        self.assertFails(future, 502)

    def test_pistomp_goes_away_and_comes_back(self):
        self.relay.connected(self.pistomp)
        waiting = self.relay.request({})
        self.relay.closed(FakeSocket())  # a browser
        self.assertFalse(waiting.done())
        self.relay.closed(self.pistomp)
        self.assertFails(waiting, 503)

        again = FakeSocket()
        self.relay.connected(again)
        future = self.relay.request({})
        self.relay.replied(again, again.last()[0] + ' {"text": ""}')
        self.assertEqual(future.result(), {'text': ""})

    def test_only_pistomp_can_reply(self):
        self.relay.connected(self.pistomp)
        future = self.relay.request({})
        self.relay.replied(FakeSocket(), self.pistomp.last()[0] + " {}")
        self.assertFalse(future.done())

    def test_a_broken_socket(self):
        self.relay.connected(FakeSocket(broken=True))
        self.assertFails(self.relay.request({}), 503)


class BoardPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.boards = os.path.join(self.tmp, "boards")
        self.rig = os.path.join(self.boards, "Rig.pedalboard")
        os.makedirs(self.rig)
        os.makedirs(os.path.join(self.tmp, "factory", "Stock.pedalboard"))

    def test_a_user_board(self):
        self.assertEqual(board_path(self.rig + "/", self.boards + "/"), self.rig)
        self.assertEqual(board_paths(self.boards + "/"), [self.rig])
        self.assertEqual(board_paths(os.path.join(self.tmp, "none")), [])

    def test_anything_else_is_not_found(self):
        for path in ("", "/etc", self.boards, os.path.join(self.boards, "Gone.pedalboard"),
                     os.path.join(self.boards, "..", "factory", "Stock.pedalboard")):
            with self.assertRaises(ControlsError):
                board_path(path, self.boards)


if __name__ == '__main__':
    unittest.main()
