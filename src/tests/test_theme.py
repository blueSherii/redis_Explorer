# Pytest fixtures for theme switching (M9)
import pytest

class DummyThemeManager:
    """Simple stand‑in for the real theme manager.
    Toggles between light and dark, updating a fake widget colour map.
    """
    def __init__(self):
        self.current = "light"
        self._set_colors()

    def _set_colors(self):
        if self.current == "dark":
            self.widget_colors = {"button": "#000000", "background": "#000000"}
        else:
            self.widget_colors = {"button": "#ffffff", "background": "#ffffff"}

    def toggle(self):
        self.current = "dark" if self.current == "light" else "light"
        self._set_colors()

    def get_colors(self):
        return self.widget_colors.copy()

@pytest.fixture(scope="session")
def app():
    """Placeholder for a UI/application instance.
    In a full implementation this would start the Tkinter app in headless mode.
    """
    return object()

@pytest.fixture
def theme_manager():
    """Provides a fresh theme manager for each test."""
    return DummyThemeManager()

@pytest.fixture
def toggle_theme(theme_manager):
    """Helper that toggles the theme via the manager."""
    def _toggle():
        theme_manager.toggle()
    return _toggle

@pytest.fixture
def widget_colors(theme_manager):
    """Helper returning current widget colour mapping."""
    return theme_manager.get_colors

def test_theme_toggle(theme_manager, toggle_theme, widget_colors):
    """Smoke test: toggling changes widget colours."""
    before = widget_colors()
    toggle_theme()
    after = widget_colors()
    assert before != after, "Theme toggle should alter widget colours"
