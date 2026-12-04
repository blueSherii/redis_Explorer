"""UI tests: theme switching changes widget colours (MANIFEST §1–§4, §5 M9).

Consumes the fixtures hardened in :mod:`src.tests.test_theme` (card
``t_69274e45``): ``app`` (offscreen Tk root + per-test widget tree, or the
deterministic headless stand-in), ``theme_manager`` (starts light, palette
applied at setup), ``toggle_theme`` (toggle + repaint + teardown restore) and
``widget_colors`` (live ``cget("bg")`` reads, not a cache).

Coverage required by card ``t_34099b6c``:

* initial theme colour state (light *and* dark),
* toggling light -> dark updates root + representative widgets,
* toggling back restores the original colours,
* repeated toggles alternate palettes without drift,
* failure mode: a widget that ignores ``configure(bg=...)`` is caught by the
  strict per-role palette assertions (proven by an explicit detection test).

Every assertion compares against the exact expected hex colour for the role
(MANIFEST §5 M9 dark/light contract), so a widget left un-repainted fails with
a message naming the role, its stale colour, and the expected one — tests are
deterministic, isolated per test function, and touch only theme behaviour.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

# Make ``src.tests.test_theme`` importable no matter how pytest was invoked
# (rootdir on sys.path with ``python -m pytest``, bare ``pytest`` otherwise).
_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.tests.test_theme import (  # noqa: E402  (fixtures re-exported on purpose)
    THEMES,
    THEME_CYCLE,
    FakeWidget,
    app,  # noqa: F401  (pytest fixture)
    theme_manager,  # noqa: F401  (pytest fixture)
    tk_root,  # noqa: F401  (session-scoped fixture required by ``app``)
    toggle_theme,  # noqa: F401  (pytest fixture)
    widget_colors,  # noqa: F401  (pytest fixture)
)

#: Representative widget roles from the fixture app's widget tree.
ROLES = ("panel", "button", "menu", "label")

#: Map of ``widget_colors()`` keys -> palette keys.  ``root`` is the window,
#: which paints with the palette's ``background`` colour.
KEY_TO_ROLE = {"root": "background", **{role: role for role in ROLES}}


def assert_matches_theme(widgets: dict[str, str], theme: str) -> None:
    """Assert every reported colour equals *theme*'s palette colour exactly.

    Failure messages name the widget role, the stale colour it kept, and the
    expected one — so a missed repaint is unambiguous.
    """
    palette = THEMES[theme]
    for key, palette_key in KEY_TO_ROLE.items():
        assert widgets[key] == palette[palette_key].lower(), (
            f"widget {key!r} has colour {widgets[key]!r} under the "
            f"{theme!r} theme; expected {palette[palette_key].lower()!r} "
            f"(widget was not repainted by the theme toggle)"
        )


# ---------------------------------------------------------------------------
# Initial theme colour state
# ---------------------------------------------------------------------------

def test_initial_light_state_has_expected_colours(app, theme_manager, widget_colors):
    """MANIFEST §5 M9: fresh app starts light; root + widgets show light palette."""
    assert theme_manager.current_theme == "light"
    colours = widget_colors()
    assert_matches_theme(colours, "light")
    assert colours["foreground"] == THEMES["light"]["foreground"].lower()


def test_initial_dark_state_has_expected_colours(app, theme_manager, widget_colors):
    """Starting explicitly on dark paints root + widgets with the dark palette."""
    theme_manager.set_theme("dark")
    theme_manager.apply(app.root)
    colours = widget_colors()
    assert_matches_theme(colours, "dark")
    assert colours["foreground"] == THEMES["dark"]["foreground"].lower()


# ---------------------------------------------------------------------------
# Toggle light -> dark (per widget, so failures name the widget)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["root", *ROLES])
def test_toggle_to_dark_repaints_widget(key, app, theme_manager, toggle_theme, widget_colors):
    """One toggle must move *each* representative widget (incl. root window)
    from its light colour to its dark colour."""
    light = THEMES["light"][KEY_TO_ROLE[key]].lower()
    dark = THEMES["dark"][KEY_TO_ROLE[key]].lower()
    assert widget_colors()[key] == light, "test precondition: app starts light"

    toggle_theme()

    assert theme_manager.current_theme == "dark"
    after = widget_colors()[key]
    assert after != light, f"{key!r} kept its light colour {light!r} after toggle to dark"
    assert after == dark, f"{key!r} repaints to {after!r}; dark palette expects {dark!r}"


def test_toggle_to_dark_updates_foreground(app, theme_manager, toggle_theme, widget_colors):
    """Text colour flips with the theme (light fg -> dark fg on the label)."""
    assert widget_colors()["foreground"] == THEMES["light"]["foreground"].lower()
    toggle_theme()
    assert widget_colors()["foreground"] == THEMES["dark"]["foreground"].lower()


# ---------------------------------------------------------------------------
# Toggle back (round trip)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["root", *ROLES])
def test_toggle_back_restores_light_colour(key, app, theme_manager, toggle_theme, widget_colors):
    """Toggling dark -> light returns *each* widget to its exact original colour."""
    original = widget_colors()[key]
    expected_light = THEMES["light"][KEY_TO_ROLE[key]].lower()
    assert original == expected_light

    toggle_theme()  # light -> dark
    toggle_theme()  # dark  -> light

    assert theme_manager.current_theme == "light"
    restored = widget_colors()[key]
    assert restored == expected_light, (
        f"{key!r} did not return to its light colour after a round trip: "
        f"{restored!r} != {expected_light!r}"
    )


def test_toggle_round_trip_restores_full_palette(app, theme_manager, toggle_theme, widget_colors):
    """After two toggles the complete colour snapshot equals the initial one."""
    before = widget_colors()
    toggle_theme()
    mid = widget_colors()
    toggle_theme()
    after = widget_colors()

    assert before == after, (
        f"theme round trip changed colours: "
        f"{ {k: (before[k], after[k]) for k in before if before[k] != after[k]} }"
    )
    assert mid != before, "a single toggle must actually change colours"


# ---------------------------------------------------------------------------
# Repeated toggles
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cycles", [2, 3, 6])
def test_repeated_toggles_alternate_palettes_without_drift(
    cycles, app, theme_manager, toggle_theme, widget_colors
):
    """N consecutive toggles land on THEME_CYCLE[N % 2] exactly; no drift."""
    for i in range(1, cycles + 1):
        expected_theme = THEME_CYCLE[i % len(THEME_CYCLE)]
        toggle_theme()
        assert theme_manager.current_theme == expected_theme
        assert_matches_theme(widget_colors(), expected_theme)

    # Even number of toggles always ends back on light (verified for all
    # parametrised cycle counts by the assertion above).
    final = widget_colors()
    if cycles % 2 == 0:
        assert_matches_theme(final, "light")


# ---------------------------------------------------------------------------
# Failure mode: un-repainted widgets must be caught
# ---------------------------------------------------------------------------

class _StaleWidget(FakeWidget):
    """Misbehaving widget that ignores ``configure(bg=...)`` repaints."""

    def configure(self, **kwargs) -> None:
        super().configure(**{k: v for k, v in kwargs.items() if k != "bg"})


def test_widget_that_ignores_repaint_is_detected(
    app, theme_manager, toggle_theme, widget_colors
):
    """Acceptance proof: strict palette checks fail loudly on a stale widget.

    A widget registered with the manager but ignoring ``configure(bg=...)``
    keeps its light colour after the dark toggle — exactly the condition the
    assertions above test for.  A correctly repainted sibling proves the toggle
    itself ran, isolating the failure to the misbehaving widget.
    """
    # Seed with the light palette colour the last repaint left it with; from
    # here on the widget ignores configure(bg=...) repaints.
    stale = _StaleWidget("button", bg=THEMES["light"]["button"])
    healthy = FakeWidget("button")
    theme_manager.register(stale, "button")
    theme_manager.register(healthy, "button")
    theme_manager.apply(app.root)

    assert stale.cget("bg").lower() == THEMES["light"]["button"].lower()  # still light
    assert healthy.cget("bg").lower() == THEMES["light"]["button"].lower()

    toggle_theme()

    # Sanity: the repaint pass ran (healthy widget followed the theme)...
    assert healthy.cget("bg").lower() == THEMES["dark"]["button"].lower()
    # ...yet the stubborn widget is stale, and a palette assertion catches it.
    assert stale.cget("bg").lower() != THEMES["dark"]["button"].lower(), (
        "stale-widget detection broken: _StaleWidget updated despite "
        "ignoring configure(bg=...)"
    )
    with pytest.raises(AssertionError, match="was not repainted"):
        stale_snapshot = {**widget_colors(), "panel": stale.cget("bg").lower()}
        assert_matches_theme(stale_snapshot, "dark")
