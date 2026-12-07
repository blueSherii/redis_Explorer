# -*- python -*-
"""PyInstaller spec for the ``redis_explorer`` desktop GUI — owned by packaging.

Contract (MANIFEST §1–§4)
-------------------------
* Executable name: ``redis_explorer`` (one-file).
* Entry point: ``src/packaging/launcher.py`` → hands over to the core GUI at
  ``src/main.py::main`` once it exists (see launcher docstring).
* Version metadata: ``project.version`` from the root ``pyproject.toml`` is the
  single source of truth. This spec reads it **at build time** and embeds it in
  a generated ``_redis_explorer_version`` module, so a frozen
  ``./redis_explorer --version`` always matches the source version. On Windows
  the same values are also written into the exe's VERSIONINFO resource.
* Bundles runtime deps only (redis-py, Matplotlib + TkAgg backend, Tkinter);
  dev-group packages from ``pyproject.toml`` are excluded.

Build (from the repo root, inside the synced environment)::

    pyinstaller --noconfirm src/packaging/pyinstaller.spec

Output lands in ``./dist/redis_explorer[.exe]`` (PyInstaller defaults dist/build
dirs to the invocation cwd; both are git-ignored). Set
``REDIS_EXPLORER_WINDOWED=1`` to build without a console window (macOS/Windows
GUI app); the default keeps the console so ``--version`` output is visible in a
terminal on all platforms.

CI note for t_8d0dee84 (cicd): invoke exactly the command above after
``uv sync`` plus a ``pyinstaller`` install; artifact name should keep the
``redis_explorer`` stem.
"""

import logging
import os
import sys
import tomllib
from pathlib import Path

logger = logging.getLogger("pyinstaller.spec.redis_explorer")


def _warn(message: str) -> None:
    logger.warning(message)
    print(f"WARNING (pyinstaller.spec): {message}")


# --------------------------------------------------------------------------
# Locate the repo and the authoritative version
# --------------------------------------------------------------------------
REPO_ROOT = Path(SPECPATH).resolve().parent.parent  # src/packaging/ -> repo root
PYPROJECT = REPO_ROOT / "pyproject.toml"

if not PYPROJECT.is_file():
    raise SystemExit(
        f"ERROR: pyproject.toml not found at {PYPROJECT} — spec must be built "
        "from the redis_Explorer repository (MANIFEST §3.4)."
    )

_version = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
if not _version:
    raise SystemExit("ERROR: project.version is empty in pyproject.toml.")
_version = str(_version)

# --------------------------------------------------------------------------
# Generate the embedded version module (build-time metadata injection)
# --------------------------------------------------------------------------
_version_dir = os.path.join(workpath, "packaging-version-module")
os.makedirs(_version_dir, exist_ok=True)
with open(os.path.join(_version_dir, "_redis_explorer_version.py"), "w", encoding="utf-8") as fh:
    fh.write(
        '"""Generated at build time by src/packaging/pyinstaller.spec. Do not edit."""\n'
        f"__version__ = {_version!r}\n"
    )

# --------------------------------------------------------------------------
# Windows VERSIONINFO resource (same version string; non-fatal if odd format)
# --------------------------------------------------------------------------
_version_resource = None
if sys.platform == "win32":
    try:
        _numeric = tuple(int(part) for part in _version.split(".")[:4])
        if len(_numeric) != 4:
            _numeric = _numeric + (0,) * (4 - len(_numeric))
        _version_txt = os.path.join(workpath, "redis_explorer-version.txt")
        with open(_version_txt, "w", encoding="utf-8") as fh:
            fh.write(
                "VSVersionInfo(\n"
                f"  ffi=FixedFileInfo(filevers={_numeric!r}, prodvers={_numeric!r},\n"
                "      mask=0x3f, flags=0x0, OS=0x40000, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
                "  kids=[\n"
                "    StringFileInfo([\n"
                "      StringTable('040904B0', [\n"
                "        StringStruct('CompanyName', 'Redis Explorer team'),\n"
                "        StringStruct('FileDescription', 'Redis Explorer — Redis GUI'),\n"
                f"        StringStruct('FileVersion', {_version!r}),\n"
                "        StringStruct('ProductName', 'redis_explorer'),\n"
                f"        StringStruct('ProductVersion', {_version!r}),\n"
                "        StringStruct('LegalCopyright', 'Copyright Redis Explorer team'),\n"
                "      ])]),\n"
                "    VarFileInfo([VarStruct('Translation', [1033, 1200])]),\n"
                "  ],\n"
                ")\n"
            )
        _version_resource = _version_txt
    except Exception as exc:  # odd PEP 440 suffix etc. — embed via module only
        _warn(f"skipping Windows VERSIONINFO generation ({exc}); --version still works.")

# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# Matplotlib resources (matplotlibrc, font metrics) + the TkAgg backend that
# the visualization widgets use. PyInstaller's bundled matplotlib hook covers
# most of it; these are explicit so the app never depends on hook internals.
_datas = collect_data_files("matplotlib")
_hiddenimports = [
    "_redis_explorer_version",          # generated above; read by launcher
    "matplotlib.backends.backend_tkagg",
    "matplotlib.pyplot",                # visualization layer entry point
] + collect_submodules("tkinter") + collect_submodules("redis")
# The core GUI entry (MANIFEST §4 contract; t_26aa883e) is probed dynamically
# via importlib in launcher.launch_gui(), so static analysis cannot see it —
# add it as an explicit root when present. pathex gains the repo root because
# src/main.py imports its packages under the ``src.*`` namespace (the same
# layout pytest resolves via the root conftest).
_MAIN_ENTRY = REPO_ROOT / "src" / "main.py"
if _MAIN_ENTRY.is_file():
    _hiddenimports.append("main")
    a_pathex = [str(REPO_ROOT / "src"), str(REPO_ROOT), _version_dir]
else:
    a_pathex = [str(REPO_ROOT / "src"), _version_dir]

# Dev-group packages from pyproject.toml must never ship in the bundle.
_excludes = [
    "pytest",
    "_pytest",
    "pytest_cov",
    "coverage",
    "tkinter.test",
    "matplotlib.tests",
]

a = Analysis(
    [str(REPO_ROOT / "src" / "packaging" / "launcher.py")],
    pathex=a_pathex,
    binaries=[],
    datas=_datas,
    hiddenimports=_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="redis_explorer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=not bool(os.environ.get("REDIS_EXPLORER_WINDOWED")),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=_version_resource,  # None on non-Windows; harmless
    icon=None,
)
