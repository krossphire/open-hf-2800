"""Queued TX held by listen-before-talk must be logged (Logs pane + session JSONL) and reported in status."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from open_hf_l2.frames import StreamID  # noqa: E402
from open_hf_l2.link_engine import OpenHFLinkEngine  # noqa: E402
from open_hf_l2.rig_io import HFChannelConditions, SimHFChannelHub, busy_levels  # noqa: E402


class _Logger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def log_event(self, kind: str, **fields) -> None:
        self.events.append((kind, fields))


def test_busy_hold_is_logged_and_reported() -> None:
    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=9)
    eng = OpenHFLinkEngine("N0CALL", hub.register("N0CALL"), initial_gear="G4")
    log = _Logger()
    eng.logger = log
    traces: list[str] = []
    eng.on_trace = traces.append

    seq = eng.send_datagram("CQ", b"hello", stream_id=int(StreamID.CHAT))
    held = {"v": True}
    eng.is_tx_held = lambda: held["v"]  # type: ignore[method-assign]

    eng._track_busy_hold(100.0, eng.is_tx_held())
    st = eng.get_status()
    assert st["tx_waiting_busy"] is True
    assert f"DGRAM/CHAT seq={seq}" in (st["tx_waiting_desc"] or "")

    eng._track_busy_hold(106.0, True)  # still held: periodic repeat
    held["v"] = False
    eng._track_busy_hold(107.5, False)  # released

    holds = [f for k, f in log.events if k == "tx_busy_hold"]
    assert [h["what"] for h in holds] == [
        "TX held by BUSY",
        "TX still held by BUSY",
        "TX hold ended (channel clear)",
    ]
    assert holds[1]["held_sec"] == 6.0 and holds[2]["held_sec"] == 7.5
    assert any(t.startswith("[BUSY] TX held by BUSY: DGRAM/CHAT") for t in traces)
    assert eng.get_status()["tx_waiting_busy"] is False
    assert isinstance(busy_levels(eng.backend), dict)


def test_no_log_when_nothing_is_queued() -> None:
    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=9)
    eng = OpenHFLinkEngine("N0CALL", hub.register("N0CALL"), initial_gear="G4")
    log = _Logger()
    eng.logger = log
    eng._track_busy_hold(1.0, True)
    eng._track_busy_hold(2.0, False)
    assert not [k for k, _ in log.events if k == "tx_busy_hold"]


def test_status_push_key_changes_every_second_while_waiting_with_no_expiry() -> None:
    """GUI showed "TX waiting: channel busy for 0s" forever: the push key ignored the waited seconds."""
    from open_hf_l2.api_server import L2ApiServer

    def item(held: float) -> dict:
        return {"kind": "DGRAM/CHAT", "seq": 5, "state": "waiting", "held_sec": held, "expires_in_sec": None}

    k = L2ApiServer._pending_status_key
    assert k([item(100.2)]) != k([item(101.1)])
    assert k([item(100.2)]) == k([item(100.7)])
    queued = {"kind": "DGRAM/CHAT", "seq": 5, "state": "queued", "held_sec": 0.0, "expires_in_sec": None}
    assert k([queued]) == k([dict(queued)])
