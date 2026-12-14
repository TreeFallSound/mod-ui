#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Tone3000 switch: T3K_ENABLED, and the page global it drives.

Two things pinned here:

1. mod.settings.T3K_ENABLED reads T3K_ENABLED from the environment and defaults on.
   The server ANDs it with the presence of a publishable key, so a build with no key
   never offers the entry (see TemplateHandler.t3k_available).

2. html/index.html renders that answer as the string 'true'/'false'. It must never be
   substituted as a Python bool: `var T3K_ENABLED = True` is a bare identifier in the
   browser, which throws a ReferenceError and takes every later statement of the page
   script with it. That failure mode has shipped twice on this branch, so it is pinned
   rather than reviewed.

Run with:  python3 -m unittest discover -s test -p 'test_*.py'
"""

import importlib
import os
import re
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_DIR = os.path.join(REPO_ROOT, 'html')

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


class TestT3KEnabledSetting(unittest.TestCase):

    def setUp(self):
        self._environ = dict(os.environ)
        os.environ['MOD_DATA_DIR'] = os.path.join(REPO_ROOT, 'test', '.tmp-data')

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._environ)
        sys.modules.pop('mod.settings', None)

    def _settings(self, value):
        os.environ.pop('T3K_ENABLED', None)
        if value is not None:
            os.environ['T3K_ENABLED'] = value
        sys.modules.pop('mod.settings', None)
        return importlib.import_module('mod.settings')

    def test_defaults_on(self):
        self.assertTrue(self._settings(None).T3K_ENABLED)

    def test_can_be_switched_off(self):
        self.assertFalse(self._settings('0').T3K_ENABLED)

    def test_can_be_switched_on_explicitly(self):
        self.assertTrue(self._settings('1').T3K_ENABLED)


try:
    import tornado.template
except ImportError:  # pragma: no cover - depends on the host
    tornado = None


@unittest.skipIf(tornado is None, 'tornado is not importable here')
class TestIndexRendersT3KAsString(unittest.TestCase):

    def _render(self, enabled):
        with open(os.path.join(HTML_DIR, 'index.html'), 'r') as fh:
            source = fh.read()

        # Every name the template substitutes or branches on, as TemplateHandler.index()
        # hands them over. Only the two Tone3000 names get real values.
        names = re.findall(r'\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}', source)
        names += re.findall(r'\{%\s*if\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*%\}', source)
        context = dict.fromkeys(names, '')
        context.update({
            'sampleRate': '48000',
            'hardware_profile': 'e30=',
            'desktop_update_check': 'false',
            'version': '1',
            'using_desktop': 'false',
            'using_mod': 'true',
            'desktop_app': False,
            'blokas_enabled': True,
            'factory_pedalboards': False,
            'codec_truebypass': 'false',
            'preferences': '{}',
            'favorites': '[]',
            'addressing_pages': '[]',
            't3k_api_key': 't3k_pub_test' if enabled else '',
            't3k_enabled': enabled,
        })
        template = tornado.template.Template(source, name='index.html', autoescape=None)
        return template.generate(**context).decode('utf-8')

    def test_the_flag_is_a_quoted_string(self):
        self.assertIn("var T3K_ENABLED = 'true'", self._render(True))
        self.assertIn("var T3K_ENABLED = 'false'", self._render(False))

    def test_no_python_literal_reaches_the_page(self):
        # The regression: a bool substituted straight into the script renders as True,
        # which the browser reads as an identifier.
        for enabled in (True, False):
            page = self._render(enabled)
            assignment = re.search(r'var T3K_ENABLED = (.*)', page)
            self.assertIsNotNone(assignment)
            value = assignment.group(1).strip()
            self.assertRegex(value, r"^'(true|false)'$")


if __name__ == '__main__':
    unittest.main()
