"""Smoke-test built Windows x64 portable ZIP and Inno Setup installer in isolation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import zipfile


def run_checked(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    print(f"+ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.stdout:
        print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n", flush=True)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="" if proc.stderr.endswith("\n") else "\n", flush=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {proc.returncode}: {' '.join(cmd)}")
    return proc


def check_required_files(app_dir: Path, extra: tuple[str, ...] = ()) -> None:
    required = (
        "ohf-gui.exe",
        "ohf-daemon.exe",
        "hamlib/rigctld.exe",
        "hamlib/rigctl.exe",
        "hamlib/libhamlib-4.dll",
        "LICENSE",
        "THIRD_PARTY_NOTICES.txt",
        "WINDOWS.md",
        "licenses/hamlib/COPYING.txt",
        "licenses/hamlib/COPYING.LIB.txt",
        "licenses/hamlib/LICENSE.txt",
        "licenses/python/LICENSE.txt",
        "licenses/openssl/LICENSE.txt",
        "licenses/openssl/NOTICE.txt",
        "licenses/portaudio/LICENSE.txt",
        "licenses/libffi/LICENSE",
        "licenses/pyserial/LICENSE.txt",
        "licenses/gcc-runtime/COPYING.RUNTIME",
        "licenses/winpthreads/COPYING",
        "licenses/libusb/COPYING",
        "licenses/rust/CRATES.txt",
    ) + extra
    for rel in required:
        p = app_dir / rel
        if not p.is_file():
            raise FileNotFoundError(f"Missing expected file in bundle: {p}")


def smoke_test_daemon_and_hamlib(app_dir: Path, run_supervised: bool = True) -> None:
    daemon = app_dir / "ohf-daemon.exe"
    rigctld = app_dir / "hamlib" / "rigctld.exe"

    print("=== ohf-daemon.exe --help ===", flush=True)
    help_res = run_checked([str(daemon), "--help"], cwd=app_dir)
    if "--list-audio" not in help_res.stdout:
        raise RuntimeError("ohf-daemon --help output missing expected options")

    print("=== ohf-daemon.exe --list-audio ===", flush=True)
    run_checked([str(daemon), "--list-audio"], cwd=app_dir)

    print("=== ohf-daemon.exe --list-devices-json ===", flush=True)
    dev_res = run_checked([str(daemon), "--list-devices-json"], cwd=app_dir)
    parsed = json.loads(dev_res.stdout)
    for key in ("inputs", "outputs", "ports"):
        if key not in parsed or not isinstance(parsed[key], list):
            raise RuntimeError(f"Unexpected --list-devices-json schema: {parsed}")
    print(
        f"Device probe JSON OK: inputs={len(parsed['inputs'])} "
        f"outputs={len(parsed['outputs'])} ports={len(parsed['ports'])}",
        flush=True,
    )

    print("=== hamlib/rigctld.exe --version ===", flush=True)
    ver_res = run_checked([str(rigctld), "--version"], cwd=app_dir)
    if "Hamlib 4.7.2" not in ver_res.stdout:
        raise RuntimeError(f"Unexpected rigctld --version output: {ver_res.stdout!r}")

    if run_supervised:
        print("=== ohf-daemon.exe --supervised handshake (UDP loopback, no RF) ===", flush=True)
        proc = subprocess.Popen(
            [
                str(daemon),
                "--supervised",
                "--callsign",
                "N0CALL",
                "--backend",
                "udp",
                "--api-port",
                "0",
                "--telemetry-port",
                "0",
                "--tnc-ctrl-port",
                "0",
                "--rx-dir",
                "",
            ],
            cwd=app_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        ready_line = None
        deadline = time.monotonic() + 20.0
        for line in proc.stdout:
            print(line, end="", flush=True)
            if line.startswith("OHF_READY "):
                ready_line = line
                break
            if time.monotonic() > deadline:
                break
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        stderr_out = proc.stderr.read()
        if stderr_out:
            print(stderr_out, file=sys.stderr, flush=True)
        if not ready_line:
            raise RuntimeError("ohf-daemon --supervised did not emit OHF_READY")
        ready = json.loads(ready_line.split(" ", 1)[1])
        if not (ready.get("api_port", 0) > 0 and ready.get("telemetry_port", 0) > 0):
            raise RuntimeError(f"Unexpected OHF_READY payload: {ready}")
        if rc != 0:
            raise RuntimeError(f"ohf-daemon --supervised exited with non-zero code {rc}")
        print(f"Supervised handshake and stdin-EOF shutdown verified: {ready}", flush=True)


def assert_portaudio_is_windows_x64_only(app_dir: Path) -> None:
    names = [path.name.lower() for path in app_dir.rglob("*") if "portaudio" in path.name.lower()]
    if "libportaudio64bit.dll" not in names:
        raise RuntimeError(f"Windows x64 PortAudio DLL missing: {names}")
    bad = [
        name
        for name in names
        if "asio" in name or "32bit" in name or "arm64" in name or name.endswith(".dylib")
    ]
    if bad:
        raise RuntimeError(f"unexpected PortAudio binaries in the Windows x64 bundle: {bad}")


def assert_license_texts(app_dir: Path) -> None:
    python_license = (app_dir / "licenses" / "python" / "LICENSE.txt").read_text(encoding="utf-8", errors="replace")
    if "Python Software Foundation" not in python_license:
        raise RuntimeError("bundled Python license is not the PSF license")
    crates = (app_dir / "licenses" / "rust" / "CRATES.txt").read_text(encoding="utf-8", errors="replace")
    if "option-ext" not in crates or "MPL-2.0" not in crates:
        raise RuntimeError("Rust license inventory is missing the MPL option-ext crate")
    font_dirs = list((app_dir / "licenses" / "rust").glob("epaint_default_fonts-*"))
    if len(font_dirs) != 1:
        raise RuntimeError(f"expected one epaint font license directory, found {font_dirs}")
    for name in ("OFL.txt", "UFL.txt", "Hack-Regular.txt", "emoji-icon-font-mit-license.txt"):
        if not (font_dirs[0] / "fonts" / name).is_file():
            raise RuntimeError(f"missing egui font license {name}")
    for folder in ("numpy", "sounddevice", "cffi"):
        if not any((app_dir / "licenses" / folder).rglob("*")):
            raise RuntimeError(f"missing harvested license files for {folder}")


def _daemon_image_running() -> bool:
    proc = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq ohf-daemon.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return "ohf-daemon.exe" in proc.stdout.lower()


def assert_no_daemon_process() -> None:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if not _daemon_image_running():
            return
        time.sleep(0.25)
    raise RuntimeError("ohf-daemon.exe is still running after the parent exited")


def smoke_test_parent_kill_reaps_daemon(app_dir: Path) -> None:
    """Killing the parent must close the daemon stdin pipe so the modem unkeys and exits.

    Uses the UDP loopback backend and does not open a sound device or PTT port.
    """
    helper = textwrap.dedent(
        r"""
        import subprocess
        import sys
        import threading

        daemon, app = sys.argv[1], sys.argv[2]
        proc = subprocess.Popen(
            [
                daemon,
                "--supervised",
                "--callsign",
                "N0CALL",
                "--backend",
                "udp",
                "--api-port",
                "0",
                "--telemetry-port",
                "0",
                "--tnc-ctrl-port",
                "0",
                "--rx-dir",
                "",
            ],
            cwd=app,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        ready = threading.Event()

        def drain() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith(b"OHF_READY "):
                    ready.set()

        threading.Thread(target=drain, daemon=True).start()
        if not ready.wait(30):
            proc.kill()
            sys.exit(2)
        print(proc.pid, flush=True)
        threading.Event().wait()
        """
    ).strip()
    proc = subprocess.Popen(
        [sys.executable, "-c", helper, str(app_dir / "ohf-daemon.exe"), str(app_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    line = ""
    deadline = time.monotonic() + 40.0
    while time.monotonic() < deadline and not line:
        if proc.poll() is not None:
            err = proc.stderr.read() if proc.stderr is not None else ""
            raise RuntimeError(f"parent-kill helper exited early ({proc.returncode}): {err}")
        chunk = proc.stdout.readline()
        if chunk:
            line = chunk.strip()
            break
        time.sleep(0.05)
    if not line.isdigit():
        proc.kill()
        raise RuntimeError(f"parent-kill helper did not report a daemon pid: {line!r}")
    daemon_pid = int(line)
    proc.kill()
    proc.wait(timeout=10)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["tasklist", "/FI", f"PID eq {daemon_pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if str(daemon_pid) not in probe.stdout:
            print(f"Daemon pid {daemon_pid} exited after its parent was killed.", flush=True)
            return
        time.sleep(0.25)
    subprocess.run(["taskkill", "/F", "/PID", str(daemon_pid)], check=False)
    raise RuntimeError(f"ohf-daemon pid {daemon_pid} kept running after its parent was killed")


def smoke_test_gui_launch(app_dir: Path) -> None:
    gui = app_dir / "ohf-gui.exe"
    print("=== ohf-gui.exe launch-without-crash check ===", flush=True)
    proc = subprocess.Popen([str(gui)], cwd=app_dir)
    try:
        time.sleep(3.0)
        rc = proc.poll()
        if rc is None:
            print(f"ohf-gui.exe launched and remained running for 3s (PID={proc.pid}); terminating cleanly.", flush=True)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        else:
            unsigned = rc & 0xFFFFFFFF
            print(f"ohf-gui.exe exited early with code {rc} (0x{unsigned:08X})", flush=True)
            if (unsigned & 0xC0000000) == 0xC0000000:
                raise RuntimeError(f"ohf-gui.exe crashed with Windows NTSTATUS 0x{unsigned:08X}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_portable_zip(zip_path: Path, bundle_stem: str) -> None:
    temp_root = Path(tempfile.mkdtemp(prefix="ohf-portable-smoke-"))
    try:
        print(f"Extracting {zip_path} -> {temp_root}", flush=True)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(temp_root)
        app_dir = temp_root / bundle_stem
        check_required_files(app_dir)
        assert_portaudio_is_windows_x64_only(app_dir)
        assert_license_texts(app_dir)
        spaced = temp_root / "path with spaces"
        shutil.copytree(app_dir, spaced)
        smoke_test_daemon_and_hamlib(spaced, run_supervised=True)
        smoke_test_parent_kill_reaps_daemon(spaced)
        smoke_test_gui_launch(spaced)
        assert_no_daemon_process()
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def test_installer(setup_exe: Path) -> None:
    install_root = Path(tempfile.mkdtemp(prefix="ohf-install-smoke-"))
    install_dir = install_root / "Program Files"
    try:
        print(f"Running silent per-user install -> {install_dir}", flush=True)
        run_checked(
            [
                str(setup_exe),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                f"/DIR={install_dir}",
            ]
        )
        check_required_files(install_dir, extra=("unins000.exe",))
        assert_portaudio_is_windows_x64_only(install_dir)
        smoke_test_daemon_and_hamlib(install_dir, run_supervised=False)

        print("Running silent uninstaller...", flush=True)
        run_checked(
            [
                str(install_dir / "unins000.exe"),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
            ]
        )
        time.sleep(2.0)
        for leftover in ("ohf-gui.exe", "ohf-daemon.exe", "hamlib/rigctld.exe", "_internal"):
            if (install_dir / leftover).exists():
                raise RuntimeError(f"{leftover} still present after uninstall")
        assert_no_daemon_process()
        print("Silent per-user install, smoke check, and uninstall passed.", flush=True)
    finally:
        shutil.rmtree(install_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test built Windows release artifacts")
    parser.add_argument("--version", required=True, help="Built release version string")
    parser.add_argument("--release-dir", default="dist/windows/release", help="Directory containing release artifacts")
    args = parser.parse_args(argv)

    version = args.version.strip().lstrip("v")
    release_dir = Path(args.release_dir).resolve()
    bundle_stem = f"open-hf-2800-{version}-windows-x64"
    zip_path = release_dir / f"{bundle_stem}-portable.zip"
    setup_exe = release_dir / f"{bundle_stem}-setup.exe"

    if not zip_path.is_file():
        raise FileNotFoundError(f"Portable zip not found: {zip_path}")
    if not setup_exe.is_file():
        raise FileNotFoundError(f"Setup installer not found: {setup_exe}")

    test_portable_zip(zip_path, bundle_stem)
    test_installer(setup_exe)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
