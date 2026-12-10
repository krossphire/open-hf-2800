"""fix11: BUSY sensitivity / extra offset and pending-TX auto-expire can be changed on the running daemon.

Before fix11 the Setup tab only changed the in-memory config; the daemon got the values through CLI flags on
"Save & Start / Restart Modem", so clicking Low mid-session did nothing and nothing said so.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_busy_adaptive import FS, _lumpy  # noqa: E402

from open_hf_l2.api_server import L2ApiServer  # noqa: E402
from open_hf_l2.link_engine import OpenHFLinkEngine  # noqa: E402
from open_hf_l2.rig_io import HFChannelConditions, SimHFChannelHub, SimRigBackend  # noqa: E402
from open_hf_l2.rig_io import ChannelBusyDetector  # noqa: E402

LOW = dict(threshold_offset_db=3.0, votes_needed=7, votes_window=9)


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def log_event(self, kind: str, **fields) -> None:
        self.events.append((kind, fields))


def _feed(d: ChannelBusyDetector, x: np.ndarray) -> np.ndarray:
    """Push x hop by hop; returns the BUSY flag per hop."""
    n = len(x) // d.hop
    busy = np.zeros(n, bool)
    for j in range(n):
        d.push(x[j * d.hop : (j + 1) * d.hop])
        busy[j] = d.is_busy
    return busy


def _handle(eng: OpenHFLinkEngine, req: dict) -> dict:
    return L2ApiServer(eng)._handle_cmd(json.dumps(req).encode())


def _sim_engine(**kw) -> OpenHFLinkEngine:
    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=5)
    return OpenHFLinkEngine("N0CALL", SimRigBackend(hub, "N0CALL"), **kw)


def test_live_sensitivity_matches_a_detector_started_with_it_and_keeps_learning() -> None:
    x = _lumpy(np.random.default_rng(1101), 200.0, 5.1, corr_sec=0.2)
    live = ChannelBusyDetector(fs_audio=FS)
    n_switch = int(120.0 * FS) // live.hop * live.hop
    before = _feed(live, x[:n_switch])
    assert live.adapt_ready, "the detector should have learned the floor before the switch"
    learned_before = (live._tonal_stat.p50_db, live._peak_stat.p50_db)

    live.request_sensitivity(3.0, 7, 9)  # Normal -> Low, as SET_BUSY_SETTINGS does
    after = _feed(live, x[n_switch:])
    live_busy = np.concatenate([before, after])

    started_low = ChannelBusyDetector(fs_audio=FS, **LOW)
    low_busy = _feed(started_low, x)

    # Learning kept (same noise statistics, within the drift 80 s of learning adds), and every threshold lands
    # where a Low-from-start detector has it.
    assert abs(live._tonal_stat.p50_db - learned_before[0]) < 0.5
    assert abs(live._peak_stat.p50_db - learned_before[1]) < 0.5
    assert live.adapt_ready
    for attr in ("tonal_thresh_db", "peak_thresh_db", "tonal_base_db", "peak_base_db", "wideband_thresh_db",
                 "tonal_min_db", "peak_min_db", "tonal_max_db", "peak_max_db", "startup_tonal_thresh_db"):
        assert abs(getattr(live, attr) - getattr(started_low, attr)) < 0.5, (
            attr, getattr(live, attr), getattr(started_low, attr))
    assert (live.votes_needed, live.votes_window) == (7, 9)
    t = (np.arange(len(live_busy)) + 1) * live.hop_sec
    seg_low = (t > 123.0) & (t < 199.9)
    assert abs(live_busy[seg_low].mean() - low_busy[seg_low].mean()) < 0.02

    # And back to Normal.
    live.request_sensitivity(0.0, 5, 7)
    _feed(live, x[-live.hop * 3 :])
    normal = ChannelBusyDetector(fs_audio=FS)
    _feed(normal, x)
    assert abs(live.tonal_thresh_db - normal.tonal_thresh_db) < 0.5
    assert abs(live.peak_thresh_db - normal.peak_thresh_db) < 0.5
    assert (live.votes_needed, live.votes_window) == (5, 7)


def test_api_set_busy_settings_updates_engine_and_logs_old_new() -> None:
    eng = _sim_engine()
    log = _Log()
    eng.logger = log
    st = eng.get_status()
    assert st["busy_sensitivity"] == "normal" and st["busy_threshold_offset_db"] == 0.0

    resp = _handle(eng, {"cmd": "SET_BUSY_SETTINGS", "sensitivity": "low"})
    assert resp["ok"] and resp["busy_sensitivity"] == "low" and resp["busy_threshold_offset_db"] == 0.0
    resp = _handle(eng, {"cmd": "SET_BUSY_SETTINGS", "extra_offset_db": 1.5})  # preset kept
    assert resp["ok"] and resp["busy_sensitivity"] == "low" and resp["busy_threshold_offset_db"] == 1.5
    bad = _handle(eng, {"cmd": "SET_BUSY_SETTINGS", "sensitivity": "medium"})
    assert not bad["ok"] and "error" in bad and bad["busy_sensitivity"] == "low"
    bad = _handle(eng, {"cmd": "SET_BUSY_SETTINGS", "extra_offset_db": "nan"})
    assert not bad["ok"]

    changes = [f for k, f in log.events if k == "busy_settings_changed"]
    assert len(changes) == 2
    assert changes[0]["old"] == {"busy_sensitivity": "normal", "busy_threshold_offset_db": 0.0}
    assert changes[0]["new"] == {"busy_sensitivity": "low", "busy_threshold_offset_db": 0.0}
    assert changes[0]["offset_db"] == 3.0 and changes[0]["votes"] == "7-of-9"
    assert changes[1]["new"] == {"busy_sensitivity": "low", "busy_threshold_offset_db": 1.5}


def test_api_set_tx_expire_live_and_logged() -> None:
    eng = _sim_engine(tx_expire_sec=0.0)
    log = _Log()
    eng.logger = log
    assert _handle(eng, {"cmd": "SET_TX_EXPIRE", "tx_expire_sec": 90})["tx_expire_sec"] == 90.0
    assert eng.get_status()["tx_expire_sec"] == 90.0
    assert _handle(eng, {"cmd": "SET_TX_EXPIRE", "tx_expire_sec": None})["tx_expire_sec"] is None
    assert eng.get_status()["tx_expire_sec"] is None
    ev = [f for k, f in log.events if k == "tx_expire_changed"]
    assert [(e["old"], e["new"]) for e in ev] == [(None, 90.0), (90.0, None)]


def test_supervised_daemon_applies_live_settings_and_startup_logs_them(tmp_path: Path) -> None:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(_ROOT / d) for d in ("modem", "bench", "sim")))
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from open_hf_l2.cli import cli_daemon; sys.exit(cli_daemon())",
         "--supervised", "--callsign", "N0CALL", "--backend", "udp", "--api-port", "0", "--telemetry-port", "0",
         "--tnc-ctrl-port", "0", "--rx-dir", "", "--log-dir", str(tmp_path),
         "--busy-sensitivity", "low", "--busy-threshold-offset-db=1.0"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    lines: "queue.Queue[str]" = queue.Queue()
    threading.Thread(target=lambda: [lines.put(ln) for ln in proc.stdout], daemon=True).start()  # type: ignore[union-attr]
    try:
        ready = None
        deadline = time.monotonic() + 30.0
        while ready is None and time.monotonic() < deadline:
            try:
                line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            if line.startswith("OHF_READY "):
                ready = json.loads(line.split(" ", 1)[1])
        assert ready is not None, "daemon never printed OHF_READY"
        with socket.create_connection(("127.0.0.1", ready["api_port"]), timeout=5) as c:
            c.settimeout(5)
            f = c.makefile("rwb")

            def call(req: dict) -> dict:
                f.write((json.dumps(req) + "\n").encode())
                f.flush()
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    raw = f.readline()
                    if not raw:
                        break
                    msg = json.loads(raw)
                    if msg.get("cmd") == req["cmd"] or (req["cmd"] == "STATUS" and msg.get("event") == "LINK_STATUS"):
                        return msg
                raise AssertionError(f"no reply to {req}")

            st = call({"cmd": "STATUS"})
            assert st["busy_sensitivity"] == "low" and st["busy_threshold_offset_db"] == 1.0
            r = call({"cmd": "SET_BUSY_SETTINGS", "sensitivity": "normal", "extra_offset_db": -2.0})
            assert r["ok"] and r["busy_sensitivity"] == "normal" and r["busy_threshold_offset_db"] == -2.0
            r = call({"cmd": "SET_TX_EXPIRE", "tx_expire_sec": 45})
            assert r["ok"] and r["tx_expire_sec"] == 45.0
            st = call({"cmd": "STATUS"})
            assert st["busy_sensitivity"] == "normal" and st["busy_threshold_offset_db"] == -2.0
            assert st["tx_expire_sec"] == 45.0
        proc.stdin.close()  # type: ignore[union-attr]
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    logs = list(tmp_path.glob("ohf_session_*.jsonl"))
    assert len(logs) == 1
    ev = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    startup = ev[0]
    assert startup["kind"] == "startup"
    assert startup["busy_sensitivity"] == "low" and startup["busy_threshold_offset_db"] == 1.0
    changes = [e for e in ev if e["kind"] == "busy_settings_changed"]
    assert len(changes) == 1
    assert changes[0]["old"] == {"busy_sensitivity": "low", "busy_threshold_offset_db": 1.0}
    assert changes[0]["new"] == {"busy_sensitivity": "normal", "busy_threshold_offset_db": -2.0}
    assert [e["new"] for e in ev if e["kind"] == "tx_expire_changed"] == [45.0]
