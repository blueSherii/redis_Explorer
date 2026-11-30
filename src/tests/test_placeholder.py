"""M1-Gate placeholder suite.

Proves the uv-managed environment is wired correctly: pytest runs and the
M1 baseline dependencies (MANIFEST §1) are importable. Real tests arrive
with M2+ (per-milestone suites live alongside this file).
"""

import sys


def test_python_meets_minimum():
    assert sys.version_info >= (3, 11)


def test_baseline_dependencies_importable():
    import matplotlib
    import redis

    assert redis.__version__
    assert matplotlib.__version__
