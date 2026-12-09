"""Pytest configuration for src/tests.

Excludes non-test functions from collection.
"""

import pytest

# Exclude test_connection_profile from client.py from pytest collection
# (it's a real function, not a test)
collect_ignore_glob = ["*/client.py"]