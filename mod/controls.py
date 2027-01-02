#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 pi-Stomp
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Passes the Controls page's requests to pi-Stomp, and its answers back.

pi-Stomp owns device.yml and pedalboard.yml: it reads, checks and writes them,
and decides what the page can offer. Nothing here looks inside a request.
"""

import json
import logging
import os

from tornado.concurrent import Future
from tornado.ioloop import IOLoop

TIMEOUT_S = 2.0


class ControlsError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status


class ControlsRelay(object):
    def __init__(self, call_later=None, cancel=None):
        self._call_later = call_later or (lambda s, fn: IOLoop.current().call_later(s, fn))
        self._cancel = cancel or (lambda handle: IOLoop.current().remove_timeout(handle))
        self._ws = None
        self._next_id = 0
        self._waiting = {}  # request id -> (future, timeout handle)

    def connected(self, ws):
        "pi-Stomp said hello on this socket."
        if self._ws is not None and self._ws is not ws:
            self._fail_all("pi-Stomp restarted")
        self._ws = ws

    def closed(self, ws):
        if ws is self._ws:
            self._ws = None
            self._fail_all("pi-Stomp is not running")

    def request(self, body):
        "A future for pi-Stomp's reply, as a dict. It raises ControlsError."
        future = Future()
        if self._ws is None:
            future.set_exception(ControlsError(503, "pi-Stomp is not running"))
            return future

        self._next_id += 1
        request_id = str(self._next_id)
        handle = self._call_later(TIMEOUT_S, lambda: self._fail(request_id, 504, "pi-Stomp did not answer"))
        self._waiting[request_id] = (future, handle)
        try:
            self._ws.write_message("controls_request %s %s" % (request_id, json.dumps(body)))
        except Exception:
            logging.exception("[controls] cannot write to pi-Stomp")
            self._fail(request_id, 503, "pi-Stomp is not running")
        return future

    def replied(self, ws, data):
        "controls_reply <id> <json>. A reply after the time limit has nobody to go to."
        request_id, _, text = data.partition(" ")
        if ws is not self._ws or request_id not in self._waiting:
            return
        try:
            reply = json.loads(text)
        except ValueError:
            self._fail(request_id, 502, "pi-Stomp sent something unreadable")
            return
        if reply.get('error'):
            self._fail(request_id, 400, reply['error'])
            return
        self._take(request_id).set_result(reply)

    def is_pistomp(self, ws):
        return ws is not None and ws is self._ws

    def _take(self, request_id):
        future, handle = self._waiting.pop(request_id)
        self._cancel(handle)
        return future

    def _fail(self, request_id, status, message):
        if request_id in self._waiting:
            self._take(request_id).set_exception(ControlsError(status, message))

    def _fail_all(self, message):
        for request_id in list(self._waiting):
            self._fail(request_id, 503, message)


def board_path(bundlepath, directory):
    "The bundle, if it is a user's pedalboard in `directory`. Factory pedalboards cannot be edited."
    bundlepath = os.path.abspath(bundlepath)
    if os.path.dirname(bundlepath) != os.path.abspath(directory) or not os.path.isdir(bundlepath):
        raise ControlsError(404, "Pedalboard not found")
    return bundlepath


def board_paths(directory):
    directory = os.path.abspath(directory)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [os.path.join(directory, n) for n in names if n.endswith(".pedalboard")]
