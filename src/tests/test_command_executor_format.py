"""Type-rendering tests for :func:`format_reply` (t_219c613d coverage gate).

The M4 executor suite (test_command_executor_history.py) exercises the
common reply shapes; this file closes the remaining branch gaps in
``_format_element`` / ``format_reply``: nil, booleans and numbers *inside*
arrays, ``set`` and ``dict`` nesting (RESP2 map transport), exotic element
fallbacks, and the top-level ``set`` / unknown-object fallbacks. Pure
rendering — no Tkinter, no redis-py, no live server.
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.command_runner import CommandRunner, format_reply  # noqa: E402


class _Weird:
    """Reply element with no dedicated rendering: falls back to ``str()``."""

    def __str__(self) -> str:  # pragma: no cover - trivial by design
        return "weird-str"


class _FakeClient:
    """Duck-typed redis-py client returning a fixed reply."""

    def __init__(self, reply):
        self._reply = reply
        self.calls: list[tuple] = []

    def execute_command(self, verb, *args):
        self.calls.append((verb, *args))
        return self._reply


# ---------------------------------------------------------------------------
# _format_element branches (values nested inside an array)
# ---------------------------------------------------------------------------


def test_array_elements_render_nil_bool_and_numbers_unquoted() -> None:
    assert format_reply([None]) == "1) (nil)"
    assert format_reply([True, False]) == "1) True\n2) False"
    assert format_reply([3, 2.5]) == "1) 3\n2) 2.5"


def test_nested_array_mixes_types_per_element() -> None:
    assert format_reply([[b"x", None]]) == '1) 1) "x"\n   2) (nil)'


def test_set_element_is_sorted_for_stable_presentation() -> None:
    # RESP has no native set; presentation sorts by repr.
    assert format_reply([{b"b", b"a"}]) == '1) 1) "a"\n   2) "b"'


def test_dict_element_flattens_to_resp2_map_pairs() -> None:
    # RESP2 transports maps as flat field, value, field...
    assert (
        format_reply([{"f": b"v", "n": 1}])
        == '1) 1) "f"\n   2) "v"\n   3) "n"\n   4) 1'
    )


def test_unknown_element_falls_back_to_escaped_str() -> None:
    assert format_reply([_Weird()]) == '1) "weird-str"'


# ---------------------------------------------------------------------------
# format_reply top-level fallbacks
# ---------------------------------------------------------------------------


def test_top_level_set_renders_as_sorted_array() -> None:
    assert format_reply({2, 1}) == "1) 1\n2) 2"


def test_top_level_unknown_object_stringifies_raw() -> None:
    assert format_reply(_Weird()) == "weird-str"


# ---------------------------------------------------------------------------
# End-to-end through CommandRunner.execute (reply reaches output text)
# ---------------------------------------------------------------------------


def test_runner_survives_exotic_reply_shapes() -> None:
    for reply in ({b"b", b"a"}, {"f": b"v"}, [None, True, 3], _Weird()):
        runner = CommandRunner(lambda: _FakeClient(reply))
        result = runner.execute("SMEMBERS k")
        assert result.ok, result.error
        assert result.reply is reply
    # Spot-check the map shape reaches output as flat numbered pairs.
    result = CommandRunner(lambda: _FakeClient({"f": b"v"})).execute("HGETALL h")
    assert result.output == '1) "f"\n2) "v"'
