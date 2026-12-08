# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for freezing `ohf-daemon` on Windows x64."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]

datas = []
binaries = []
hiddenimports = []


def _keep_bundled_file(src):
    """Keep the Windows x64 PortAudio DLL and drop ASIO and other-arch binaries."""
    text = str(src).replace("\\", "/")
    name = text.rsplit("/", 1)[-1].lower()
    if "portaudio-binaries" not in text and "portaudio" not in name:
        return True
    return name == "libportaudio64bit.dll"


for pkg in ("open_hf_l2", "open_hf_bench", "open_hf_sim"):
    hiddenimports += collect_submodules(pkg)

for pkg in ("sounddevice", "_sounddevice_data"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    except Exception as exc:
        raise SystemExit(f"failed to collect {pkg} for the Windows bundle: {exc}") from exc
    datas += [item for item in pkg_datas if _keep_bundled_file(item[0])]
    binaries += [item for item in pkg_binaries if _keep_bundled_file(item[0])]
    hiddenimports += pkg_hidden

if not any(str(item[0]).lower().endswith("libportaudio64bit.dll") for item in (*datas, *binaries)):
    raise SystemExit("libportaudio64bit.dll was not collected; refusing to build a daemon without PortAudio")

serial_modules = collect_submodules("serial")
if "serial.tools.list_ports" not in serial_modules:
    raise SystemExit("pyserial serial.tools.list_ports was not collected")
hiddenimports += serial_modules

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

# sounddevice's PyInstaller hook collects every file under portaudio-binaries,
# including ASIO and other-arch libraries, after the lists above are filtered.
def _keep_toc_entry(entry):
    dest = entry[0]
    src = entry[1] if len(entry) > 1 else ""
    return _keep_bundled_file(dest) and _keep_bundled_file(src)


a.binaries[:] = [entry for entry in a.binaries if _keep_toc_entry(entry)]
a.datas[:] = [entry for entry in a.datas if _keep_toc_entry(entry)]

bundled_names = [
    str(entry[0]).replace("\\", "/").rsplit("/", 1)[-1].lower()
    for entry in (*a.binaries, *a.datas)
]
if "libportaudio64bit.dll" not in bundled_names:
    raise SystemExit("libportaudio64bit.dll was dropped while filtering PortAudio binaries")
unexpected = sorted(name for name in bundled_names if "portaudio" in name and name != "libportaudio64bit.dll")
if unexpected:
    raise SystemExit(f"PortAudio filter left unexpected files: {unexpected}")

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
