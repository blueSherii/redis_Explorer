"""Top-level pytest configuration for redis_Explorer.

Registers shared fixture modules as pytest plugins so cross-module fixtures
(e.g. the session-scoped ``tk_root`` offscreen Tk root and the themed fake
app from ``src.tests.test_theme``) are available to every test module
*without* re-exporting their names — importing a fixture name into a test
module and then using it as a parameter trips ruff/pyflakes F811.

See https://docs.pytest.org/en/stable/reference/reference.html#pytest_plugins
(plugins may only be declared in the top-level conftest).
"""

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

pytest_plugins = ("src.tests.test_theme",)
