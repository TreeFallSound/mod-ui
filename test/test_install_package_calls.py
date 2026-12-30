#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 pi-Stomp
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Every way to install a plugin goes through install_package(), and must pass it a file name.

Reads webserver.py instead of importing it, which needs the compiled utils library.
"""

import ast
import inspect
import os
import unittest

WEBSERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'mod', 'webserver.py')


def is_name(node, name):
    return isinstance(node, ast.Name) and node.id == name


class InstallPackageCallsTest(unittest.TestCase):
    def test_every_caller_fits_the_signature(self):
        with open(WEBSERVER) as fh:
            tree = ast.parse(fh.read())

        definition = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'install_package']
        namespace = {}
        exec(compile(ast.Module(body=definition, type_ignores=[]), WEBSERVER, 'exec'), namespace)
        signature = inspect.signature(namespace['install_package'])

        found = 0
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            args, kwargs = call.args, {k.arg: k.value for k in call.keywords}
            if args and is_name(args[0], 'install_package'):
                # gen.Task(function, *args) adds callback= itself
                args, kwargs = args[1:], dict(kwargs, callback=None)
            elif not is_name(call.func, 'install_package'):
                continue

            found += 1
            with self.subTest(line=call.lineno):
                bound = signature.bind(*args, **kwargs)
                self.assertNotIsInstance(bound.arguments['filename'], ast.Dict)

        self.assertGreaterEqual(found, 3)


if __name__ == '__main__':
    unittest.main()
