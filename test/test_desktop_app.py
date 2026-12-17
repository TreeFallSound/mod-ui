#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The MOD Desktop seam, Python side.

Two things are pinned here:

1. mod.settings.TONE3000_CLIENT_ID precedence. A frozen MOD Desktop build has
   no shell environment when launched from Finder/Explorer, so cx_Freeze bakes
   the id in as BUILD_CONSTANTS.MOD_TONE3000_CLIENT_ID (fed from the
   environment at freeze time, never committed). The environment still wins
   when it is set, and a device -- no BUILD_CONSTANTS at all -- is unchanged.

2. html/index.html rendered with desktop_app off carries nothing of the seam:
   no js/desktop-app.js, no css/desktop-app.css, no DesktopApp call, no
   desktop_app_templates cache key. Rendered with it on, it carries all four.
   This renders the template directly with tornado, the way TemplateHandler
   does; it needs tornado importable and is skipped otherwise.

Run with:  python3 -m unittest discover -s test -p 'test_*.py'
"""

import importlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_DIR = os.path.join(REPO_ROOT, 'html')

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


class TestTone3000ClientIdPrecedence(unittest.TestCase):

    def setUp(self):
        self._environ = dict(os.environ)
        self._modules = {k: v for k, v in sys.modules.items()
                         if k in ('BUILD_CONSTANTS', 'mod.settings')}
        # Keep the import side effects (key paths, data dirs) inside a sandbox
        # whatever this machine's environment says.
        os.environ['MOD_DATA_DIR'] = os.path.join(REPO_ROOT, 'test', '.tmp-data')

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._environ)
        for name in ('BUILD_CONSTANTS', 'mod.settings'):
            sys.modules.pop(name, None)
        sys.modules.update(self._modules)

    def _settings(self, env, frozen):
        """Import mod.settings afresh with MOD_TONE3000_CLIENT_ID = `env` (None
        = unset) and BUILD_CONSTANTS.MOD_TONE3000_CLIENT_ID = `frozen` (None =
        no BUILD_CONSTANTS module, i.e. a device or a source checkout)."""
        os.environ.pop('MOD_TONE3000_CLIENT_ID', None)
        if env is not None:
            os.environ['MOD_TONE3000_CLIENT_ID'] = env

        sys.modules.pop('BUILD_CONSTANTS', None)
        if frozen is not None:
            constants = types.ModuleType('BUILD_CONSTANTS')
            constants.MOD_TONE3000_CLIENT_ID = frozen
            sys.modules['BUILD_CONSTANTS'] = constants

        sys.modules.pop('mod.settings', None)
        return importlib.import_module('mod.settings')

    def test_device_without_build_constants_reads_the_environment(self):
        self.assertEqual(self._settings('t3k_pub_env', None).TONE3000_CLIENT_ID, 't3k_pub_env')

    def test_device_without_anything_has_no_id(self):
        self.assertIsNone(self._settings(None, None).TONE3000_CLIENT_ID)

    def test_frozen_build_falls_back_to_the_build_constant(self):
        self.assertEqual(self._settings(None, 't3k_pub_frozen').TONE3000_CLIENT_ID, 't3k_pub_frozen')

    def test_environment_wins_over_the_build_constant(self):
        self.assertEqual(self._settings('t3k_pub_env', 't3k_pub_frozen').TONE3000_CLIENT_ID, 't3k_pub_env')

    def test_an_empty_environment_value_does_not_shadow_the_build_constant(self):
        self.assertEqual(self._settings('', 't3k_pub_frozen').TONE3000_CLIENT_ID, 't3k_pub_frozen')

    def test_the_environment_variable_is_consumed(self):
        # As before: popped, so no child process inherits it.
        self._settings('t3k_pub_env', None)
        self.assertNotIn('MOD_TONE3000_CLIENT_ID', os.environ)


try:
    import tornado.template
except ImportError:  # pragma: no cover - depends on the host
    tornado = None


@unittest.skipIf(tornado is None, 'tornado is not importable here')
class TestIndexTemplateKeepsTheSeamOffDevices(unittest.TestCase):

    SEAM = ('js/desktop-app.js', 'css/desktop-app.css', 'DesktopApp', 'desktop_app_templates=1')

    def _render(self, desktop, blokas=False):
        with open(os.path.join(HTML_DIR, 'index.html'), 'r') as fh:
            source = fh.read()

        # Every name the page substitutes or branches on, as TemplateHandler.index()
        # would hand them over; the values do not matter here, only the branches.
        # {% if %} is included because a name can be used only in a branch (the
        # pi-Stomp switches are, now that their JS form reads BLOKAS_ENABLED).
        names = re.findall(r'\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}', source)
        names += re.findall(r'\{%\s*if\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*%\}', source)
        context = dict.fromkeys(names, '')
        # Names that the page writes straight into a JS expression. The fixture's ''
        # would leave 'var SAMPLERATE = ' (a syntax error) or a string where a bool
        # belongs, and the parse check below would then fail for the wrong reason.
        context.update({
            'sampleRate': '48000',
            'bufferSize': '256',
            'hardware_profile': 'e30=',
            'desktop_update_check': 'true' if desktop else 'false',
            'version': '1',
            'using_desktop': 'true' if desktop else 'false',
            'using_mod': 'false' if desktop else 'true',
            'desktop_app': desktop,
            # A real bool, as webserver.py supplies it. The pi-Stomp branch is a
            # separate rendering: it replaces the Terms block and hides the MOD UI.
            'blokas_enabled': blokas,
            'factory_pedalboards': False,
            'codec_truebypass': 'false',
            # index.html also interpolates these into `if (!{{...}})`, so an empty string
            # renders `if (!)`, which is a syntax error. The page derives its own JS
            # globals from them, so these are the template forms, not the JS ones.
            'patchstorage_enabled': False,
            'preferences': '{}',
            'favorites': '[]',
            'addressing_pages': '[]',
        })
        template = tornado.template.Template(source, name='index.html', autoescape=None)
        return template.generate(**context).decode('utf-8')

    def test_device_page_carries_nothing_of_the_seam(self):
        page = self._render(desktop=False)
        for needle in self.SEAM:
            self.assertNotIn(needle, page)
        self.assertIn('js/templates.js?v=1"', page)
        self.assertIn("enable_dev_mode(true)", page)

    def test_desktop_page_carries_all_of_it(self):
        page = self._render(desktop=True)
        for needle in self.SEAM:
            self.assertIn(needle, page)
        self.assertIn('DesktopApp.setup(desktop)', page)
        self.assertIn('js/templates.js?v=1&desktop_app_templates=1"', page)
        self.assertNotIn("enable_dev_mode(true)", page)

    # Anchors that exist only in the page's main inline script. Picking by length is
    # not enough: most <script> elements are empty src= tags, and a truncated block
    # would be checked instead of the whole one.
    SCRIPT_ANCHOR = 'desktop.setupMatomo'

    def _inline_script(self, desktop, blokas=False):
        """The page's own <script> body, with the template already rendered."""
        page = self._render(desktop, blokas)
        for block in re.findall(r'<script[^>]*>(.*?)</script>', page, re.S):
            if self.SCRIPT_ANCHOR in block:
                return block
        self.fail('%s not found in any inline script' % self.SCRIPT_ANCHOR)

    @unittest.skipIf(shutil.which('node') is None, 'node is not installed')
    def test_the_pi_stomp_branch_parses(self):
        # A statement that ends without ';' directly before a line that starts with
        # '(' is parsed as a call, so `desktop.setupMatomo = function () {}` followed
        # by the mobile-check IIFE threw "(intermediate value)(...) is not a function"
        # on the device. The MOD branch has a 'var' between them and never showed it,
        # so the pi-Stomp rendering is the one that must be parsed.
        for desktop, blokas in ((False, False), (True, False), (False, True)):
            script = self._inline_script(desktop, blokas)
            with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as fh:
                fh.write(script)
                path = fh.name
            try:
                result = subprocess.run(['node', '--check', path],
                                        capture_output=True, text=True)
            finally:
                os.unlink(path)
            self.assertEqual(result.returncode, 0,
                             'desktop=%s blokas=%s: %s' % (desktop, blokas, result.stderr.strip()))

    def test_no_python_bool_reaches_the_script(self):
        # {{name}} is substituted as text, so a Python bool renders True/False and the
        # page dies with a ReferenceError partway through -- taking every statement after
        # it with it, including the pi-Stomp hide block. The template has to branch with
        # {% if %} or read one of the page's own string globals instead. Caught twice in
        # production (blokas_enabled, then patchstorage_enabled), so pin the class.
        for desktop, blokas in ((False, False), (True, False), (False, True)):
            script = self._inline_script(desktop, blokas)
            offenders = []
            for i, line in enumerate(script.split('\n')):
                code = line.split('//')[0]
                if re.search(r'(?<![\w.$])(True|False|None)(?![\w$])', code):
                    offenders.append('%d: %s' % (i + 1, line.strip()))
            self.assertEqual(offenders, [], 'a Python literal reached the rendered script')

    def test_no_statement_is_continued_by_a_paren(self):
        # The class of mistake node --check cannot see: `a = function () {}` then
        # `(function () {})()` on a later line is valid syntax but a runtime
        # TypeError, because ASI keeps the second line as a call of the first.
        # Comments and blank lines do not break that chain, so strip them first.
        for desktop, blokas in ((False, False), (True, False), (False, True)):
            script = self._inline_script(desktop, blokas)
            script = re.sub(r'/\*.*?\*/', '', script, flags=re.S)
            code = []
            for line in script.split('\n'):
                line = line.split('//')[0].rstrip() if not line.strip().startswith('//') else ''
                if line.strip():
                    code.append(line.strip())
            offenders = []
            for i in range(len(code) - 1):
                here, nxt = code[i], code[i + 1]
                if not nxt.startswith('('):
                    continue
                # Skip only lines that cannot be the left side of the call: a ';' or
                # ',' already ends the statement, '}' alone closes a block, and the
                # keywords below open a block of their own. 'var x = 1' and
                # 'x = function () {}' both stay in, because both are exactly the bug.
                if here.endswith((';', '{', ',', '&&', '||', '=', '+', '\\')) or here == '}':
                    continue
                if re.match(r'^(if|for|while|switch|function|return|else)\b', here):
                    continue
                offenders.append('desktop=%s blokas=%s: %s -> %s' % (desktop, blokas, here, nxt))
            self.assertEqual(offenders, [], 'a line starting with "(" calls the line above it')

if __name__ == '__main__':
    unittest.main()
