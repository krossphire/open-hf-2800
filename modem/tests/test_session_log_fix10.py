"""fix10: the session log names the app version and build, and a normal close is logged (not a crash)."""

from __future__ import annotations

import json
import queue
import threading
import os
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from open_hf_l2.telemetry import FieldTrialLogger  # noqa: E402
from open_hf_l2.version import BUILD_VERSION_FILE, __version__, build_version  # noqa: E402


def _events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_startup_event_carries_app_version(tmp_path: Path) -> None:
    lg = FieldTrialLogger(tmp_path, callsign="n0call")
    lg.log_startup(backend="sim")
    lg.close()
    ev = _events(lg.log_path)[0]
    assert ev["kind"] == "startup" and ev["app_version"] == __version__ and ev["backend"] == "sim"
    assert "build" not in ev  # running from source: no packaged build label


def test_build_label_is_read_from_the_packaged_app_dir(tmp_path: Path) -> None:
    assert build_version(tmp_path) is None
    (tmp_path / BUILD_VERSION_FILE).write_text("0.4.0-beta.6-win.fix10\n", encoding="utf-8")
    assert build_version(tmp_path) == "0.4.0-beta.6-win.fix10"


def test_supervised_daemon_logs_shutdown_when_the_gui_closes(tmp_path: Path) -> None:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(_ROOT / d) for d in ("modem", "bench", "sim")))
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from open_hf_l2.cli import cli_daemon; sys.exit(cli_daemon())",
         "--supervised", "--callsign", "N0CALL", "--backend", "udp", "--api-port", "0", "--telemetry-port", "0",
         "--tnc-ctrl-port", "0", "--rx-dir", "", "--log-dir", str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    lines: "queue.Queue[str]" = queue.Queue()
    threading.Thread(target=lambda: [lines.put(ln) for ln in proc.stdout], daemon=True).start()  # type: ignore[union-attr]
    try:
        deadline = time.monotonic() + 30.0
        ready = None
        while ready is None and time.monotonic() < deadline:
            try:
                line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            if line.startswith("OHF_READY "):
                ready = json.loads(line.split(" ", 1)[1])
        assert ready is not None, "daemon never printed OHF_READY"
        assert ready["version"] == __version__
        proc.stdin.close()  # what the GUI's supervisor does on exit
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    logs = list(tmp_path.glob("ohf_session_*.jsonl"))
    assert len(logs) == 1
    kinds = [e["kind"] for e in _events(logs[0])]
    assert kinds[0] == "startup" and kinds[-1] == "shutdown_complete"
    shut = [e for e in _events(logs[0]) if e["kind"] == "shutdown"]
    assert len(shut) == 1 and shut[0]["reason"] == "GUI closed (stdin EOF)" and "status" in shut[0]
