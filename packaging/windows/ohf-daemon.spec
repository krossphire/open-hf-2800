# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for freezing `ohf-daemon` on Windows x64."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]

datas = []
binaries = []
hiddenimports = []

for pkg in ("open_hf_l2", "open_hf_bench", "open_hf_sim"):
    hiddenimports += collect_submodules(pkg)

for pkg in ("sounddevice", "_sounddevice_data"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    except Exception:
        pass

hiddenimports += collect_submodules("serial")

a = Analysis(
    [str(SPEC_DIR / "ohf_daemon_entry.py")],
    pathex=[
        str(REPO_ROOT),
        str(REPO_ROOT / "modem"),
        str(REPO_ROOT / "bench"),
        str(REPO_ROOT / "sim"),
    ],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "tkinter",
        "PIL",
        "pytest",
        "IPython",
        "scipy",
        "pandas",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ohf-daemon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ohf-daemon",
    contents_directory="_internal",
)
