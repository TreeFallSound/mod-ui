#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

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


class HostSaveAsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.board = os.path.join(self.root, "Lead.pedalboard")
        os.makedirs(os.path.join(self.board, "effect-1"))
        for name in ("config.yml", "pedalboard.yml", "Lead.ttl", "effect-1/state.yml"):
            with open(os.path.join(self.board, name), "w") as fh:
                fh.write(name)

        h = self.host = H.Host.__new__(H.Host)
        h.msg_callback = lambda msg: None
        h._pedalboard_modified = h._pedalboard_edited = h._snapshot_edited = h._mainfile_stale = False
        h.pedalboard_path = self.board
        h.snapshot_save = h.save_state_to_ttl = h.send_notmodified = lambda *a, **k: None

        # pi-Stomp loads the board when this is called, so the files must be there already.
        self.at_load = None

        def record(bank_id, bundlepath):
            self.at_load = sorted(os.listdir(bundlepath))

        for name, value in (
            ("LV2_PEDALBOARDS_DIR", self.root + os.sep),
            ("get_all_user_pedalboard_names", lambda: []),
            ("get_unique_name", lambda name, names: None),
            ("symbolify", lambda title: title),
            ("save_last_bank_and_pedalboard", record),
        ):
            patch = mock.patch.object(H, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_save_as_copies_only_top_level_yml(self):
        bundlepath, _ = self.host.save("Solo", True, None)
        self.assertNotEqual(bundlepath, self.board)
        self.assertEqual(self.at_load, ["config.yml", "pedalboard.yml"])
        with open(os.path.join(bundlepath, "pedalboard.yml")) as fh:
            self.assertEqual(fh.read(), "pedalboard.yml")


if __name__ == "__main__":
    unittest.main()
