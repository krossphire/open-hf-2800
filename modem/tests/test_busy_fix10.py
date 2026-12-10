"""fix10: BUSY on Andrew's Flex DAX floor (beta.6 log, 7.088 MHz, Dec 9 2026), plus the logging fixes.

The beta.6 session log showed BUSY toggling about once a second (63 % busy, 930 busy stretches in 48 min,
longest clear 6.2 s). The learned noise baselines were about +17.7 / +17.1 dB, but the fixed + 3 dB cap held
the thresholds at 12 / 11 dB while the tonal noise median was +10.4 dB, so the threshold rode the noise.
Lumpy noise with sigma 5.1 dB and 0.2 s correlation reproduces that log (tonal median ~+10.4 dB, learned
baselines ~+17.5 dB, BUSY ~55 % with ~1 s busy/clear stretches under the fix9 logic).
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_busy_adaptive import FS, _amp, _lumpy, _run, _signal, _white  # noqa: E402

from open_hf_l2.rig_io import ChannelBusyDetector, RxAudioHealth, _StatBaseline  # noqa: E402

WARMUP_SEC = 70.0
# The fix9 decision logic, reproduced with fix10's knobs: fixed + 3 dB cap, no measured-tail fit, no
# evidence trip, no assert dwell, 0.5 s hang.
FIX9 = dict(
    max_rise_db=3.0,
    max_over_median_db=1e9,
    adapt_tail_margin_db=1e9,
    evidence_trip=False,
    assert_dwell_sec=0.0,
    hang_sec=0.5,
)


def _dax_floor(seed: int, secs: float) -> np.ndarray:
    return _lumpy(np.random.default_rng(seed), secs, 5.1, corr_sec=0.2)


def _stats(busy: np.ndarray, d: ChannelBusyDetector) -> tuple[float, float, float]:
    """(busy share, busy stretches per minute, longest clear in s) after warmup."""
    b = busy[int(WARMUP_SEC / d.hop_sec) :]
    edges = np.flatnonzero(np.diff(b.astype(int)))
    segs = np.split(b, edges + 1)
    n_busy = sum(1 for s in segs if s[0])
    clears = [len(s) * d.hop_sec for s in segs if not s[0]]
    return float(b.mean()), n_busy / (len(b) * d.hop_sec / 60.0), max(clears) if clears else 0.0


def _with_signal(noise: np.ndarray, kind: str, snr_db: float, seed: int, t0: float = 75.0, dur: float = 12.6):
    x = noise.copy()
    i, m = int(t0 * FS), int(dur * FS)
    x[i : i + m] += _signal(kind, m, _amp(noise, snr_db), np.random.default_rng(seed))
    busy, d = _run(x)
    seg = busy[int(t0 / d.hop_sec) : int((t0 + dur) / d.hop_sec)]
    first = float(np.argmax(seg) * d.hop_sec) if seg.any() else None
    return first, float(seg.mean())


def test_dax_floor_from_beta6_log_no_longer_chatters() -> None:
    x = _dax_floor(1001, 170.0)
    old_busy, old = _run(x, **FIX9)
    new_busy, new = _run(x)

    # The synthetic floor has the logged shape: noise medians and learned baselines like Andrew's log.
    lv = new.adaptive_levels()
    assert 9.5 <= lv["tonal_noise_p50_db"] <= 11.5 and 7.0 <= lv["peak_noise_p50_db"] <= 9.0
    assert lv["tonal_learned_db"] >= 16.0 and lv["peak_learned_db"] >= 15.5
    # fix9 logic: pinned at the cap and chattering, like the log.
    o_share, o_rate, o_clear = _stats(old_busy, old)
    assert (old.tonal_thresh_db, old.peak_thresh_db) == (12.0, 11.0)
    assert o_share >= 0.3 and o_rate >= 15.0 and o_clear <= 10.0, (o_share, o_rate, o_clear)
    # fix10: thresholds just above the measured noise, inside the ceiling; clear almost all the time.
    n_share, n_rate, n_clear = _stats(new_busy, new)
    assert new.adapt_ready
    assert new.tonal_thresh_db <= lv["tonal_noise_p50_db"] + new.max_over_median_db + 0.05
    assert new.peak_thresh_db <= lv["peak_noise_p50_db"] + new.max_over_median_db + 0.05
    assert n_share <= 0.05 and n_rate <= 3.0 and n_clear >= 30.0, (n_share, n_rate, n_clear)


def test_weak_steady_signals_on_dax_floor_still_read_busy() -> None:
    """+10 dB per sub-band is below the raised level thresholds; the evidence trip keeps it BUSY."""
    noise = _dax_floor(1002, 95.0)
    for kind in ("tone", "ft8"):
        first, share = _with_signal(noise, kind, 10.0, 1003)
        assert first is not None and first <= 2.0, f"{kind}: first BUSY after {first} s"
        assert share >= 0.8, f"{kind} +10 dB: BUSY only {share:.0%} of the transmission"


def test_strong_signals_on_dax_floor_trip_fast() -> None:
    """The log's real signals were 8-21 dB over the floor; they must trip BUSY within the persistence window."""
    noise = _dax_floor(1004, 95.0)
    for kind, snr in (("tone", 16.0), ("tone", 21.0), ("ft8", 18.0), ("ofdm", 12.0)):
        first, share = _with_signal(noise, kind, snr, 1005)
        assert first is not None and first <= 0.5, f"{kind} +{snr} dB: first BUSY after {first} s"
        assert share >= 0.95, f"{kind} +{snr} dB: BUSY only {share:.0%}"


def _keyed_cw(n: int, amp: float, wpm: float, rng: np.random.Generator, f: float = 900.0) -> np.ndarray:
    """Random dits/dahs at `wpm` (PARIS timing): 1-dit element gaps, some 3-dit letter gaps."""
    dit = 1.2 / wpm
    y = np.zeros(n)
    i = 0
    while i < n:
        m = int(FS * dit * (1 if rng.random() < 0.55 else 3))
        y[i : i + m] = 1.0
        i += m + int(FS * dit * (1 if rng.random() < 0.7 else 3))
    return amp * y * np.sin(2 * np.pi * f * np.arange(n) / FS)


def test_keyed_cw_and_fsk_trip_through_the_dwell() -> None:
    """The dwell counts hops with the vote met and leaks between CW elements / FSK tones instead of restarting."""
    noise = _dax_floor(1010, 95.0)
    t0, dur = 75.0, 12.6
    for label, wpm in (("cw20", 20.0), ("cw25", 25.0), ("cw35", 35.0)):
        x = noise.copy()
        i, m = int(t0 * FS), int(dur * FS)
        x[i : i + m] += _keyed_cw(m, _amp(noise, 16.0), wpm, np.random.default_rng(1011))
        busy, d = _run(x)
        seg = busy[int(t0 / d.hop_sec) : int((t0 + dur) / d.hop_sec)]
        assert seg.any() and np.argmax(seg) * d.hop_sec <= 0.5, f"{label} +16 dB: first BUSY too late"
        assert seg.mean() >= 0.95, f"{label} +16 dB: BUSY only {seg.mean():.0%}"
    # A strong hop asserts without waiting for the dwell; a long dwell does not delay it.
    x = noise.copy()
    i, m = int(t0 * FS), int(dur * FS)
    x[i : i + m] += _signal("tone", m, _amp(noise, 21.0), np.random.default_rng(1012))
    busy, d = _run(x, assert_dwell_sec=1.0)
    seg = busy[int(t0 / d.hop_sec) : int((t0 + dur) / d.hop_sec)]
    assert seg.any() and np.argmax(seg) * d.hop_sec <= 0.3


def test_threshold_offset_shifts_the_learned_threshold() -> None:
    rng = np.random.default_rng(1013)
    st = _StatBaseline(4000, 100, 2.6)
    for _ in range(4000):
        st.add(float(rng.normal(10.4, 2.6)))
    st.recompute()
    d0 = ChannelBusyDetector(fs_audio=FS)
    hi = ChannelBusyDetector(fs_audio=FS, threshold_offset_db=2.0)
    lo = ChannelBusyDetector(fs_audio=FS, threshold_offset_db=-2.0)
    t0 = d0._fit_threshold(st, 9.0, 6.0, 30.0)
    assert abs(hi._fit_threshold(st, 9.0, 6.0, 30.0) - (t0 + 2.0)) < 1e-6
    assert abs(lo._fit_threshold(st, 9.0, 6.0, 30.0) - (t0 - 2.0)) < 1e-6


def test_non_finite_audio_and_statistics_never_set_a_threshold() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    st = _StatBaseline(4000, 100, 2.6)
    st.baseline_db, st.p50_db, st.tail_db = float("nan"), 10.0, 16.0
    assert d._fit_threshold(st, 9.0, 6.0, 19.0) == 9.0
    st.baseline_db, st.p50_db, st.tail_db = 17.0, 10.0, float("inf")
    assert np.isfinite(d._fit_threshold(st, 9.0, 6.0, 19.0))
    # NaN / inf blocks inside a run: no crash, no NaN thresholds, and noise still reads clear afterwards.
    x = _dax_floor(1014, 100.0)
    x[int(80 * FS) : int(80 * FS) + 4096] = np.nan
    x[int(85 * FS) : int(85 * FS) + 4096] = np.inf
    busy, d = _run(x)
    assert np.isfinite(d.tonal_thresh_db) and np.isfinite(d.peak_thresh_db)
    assert busy[int(90.0 / d.hop_sec) :].mean() <= 0.1
    events: list[tuple[str, dict]] = []
    h = RxAudioHealth(lambda k, info: events.append((k, info)), clock=lambda: 1.0)
    h.note_block(float("nan"), False)
    h.note_block(float("inf"), False)
    assert not events


def test_threshold_ceiling_is_relative_to_noise_and_absolute() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    rng = np.random.default_rng(1006)
    # A very lumpy floor: the fit wants > +25 dB, the absolute ceiling (fixed + 10 dB) wins.
    st = _StatBaseline(4000, 100, 2.6)
    for _ in range(4000):
        st.add(float(rng.gumbel(18.0, 2.5)))
    st.recompute()
    assert d._fit_threshold(st, 9.0, 6.0, 9.0 + d.max_rise_db) == 9.0 + d.max_rise_db
    # Andrew's floor: median +10.4, measured 99th percentile ~+16.8 -> about +18.3, under median + 8 dB.
    st = _StatBaseline(4000, 100, 2.6)
    for _ in range(4000):
        st.add(float(rng.normal(10.4, 2.6)))
    st.recompute()
    thr = d._fit_threshold(st, 9.0, 6.0, 19.0)
    assert thr <= st.p50_db + d.max_over_median_db + 1e-6 and thr > st.tail_db  # type: ignore[operator]
    # Clean white noise: well below the ceiling, and never below the fixed default's floor.
    st = _StatBaseline(4000, 100, 2.6)
    for _ in range(4000):
        st.add(float(rng.gumbel(5.7, 0.8)))
    st.recompute()
    assert 6.0 <= d._fit_threshold(st, 9.0, 6.0, 19.0) <= 11.0


def test_clear_hold_bridges_gaps_inside_a_transmission_then_releases() -> None:
    rng = np.random.default_rng(1007)
    x = _white(rng, 100.0)
    a = _amp(x, 25.0)
    t = np.arange(len(x)) / FS
    # A carrier with a 0.8 s gap in the middle (90.0-91.1 s and 91.9-93.0 s).
    for t0, dur in ((90.0, 1.1), (91.9, 1.1)):
        i, m = int(t0 * FS), int(dur * FS)
        x[i : i + m] += a * np.sin(2 * np.pi * 1234.0 * t[i : i + m])
    busy, d = _run(x)
    tt = (np.arange(len(busy)) + 1) * d.hop_sec
    assert not busy[(tt > 75.0) & (tt < 89.9)].any()
    assert busy[(tt > 90.3) & (tt < 93.0)].all(), "BUSY dropped in a 0.8 s gap inside a transmission"
    after = busy[(tt > 93.0) & (tt < 97.0)]
    released = float(np.argmin(after) * d.hop_sec) if not after.all() else None
    assert released is not None and 1.2 <= released <= 2.2, f"released {released} s after the carrier ended"


def test_rx_health_logs_dropout_and_overflow_context() -> None:
    events: list[tuple[str, dict]] = []
    now = {"t": 100.0}
    h = RxAudioHealth(lambda k, info: events.append((k, info)), clock=lambda: now["t"])

    def blocks(rms: float, n: int, tx: bool = False) -> None:
        for _ in range(n):
            now["t"] += 0.05
            h.note_block(rms, tx)

    blocks(1e-3, 10)
    blocks(0.0, 5, tx=True)  # our TX (rig mutes DAX RX)
    blocks(1e-3, 20)
    blocks(0.0, 50)  # 2.5 s of digital silence while receiving
    blocks(1e-3, 2)
    h.note_overflow(1, "input overflow", False, 3)
    kinds = [k for k, _ in events]
    assert kinds == ["rx_dropout", "rx_dropout", "audio_overflow"]
    ongoing, ended = events[0][1], events[1][1]
    assert ongoing["status"] == "ongoing" and ended["status"] == "ended"
    assert 2.4 <= ended["duration_sec"] <= 2.6 and ended["ended_by"] == "audio returned"
    assert ended["level_before_dbfs"] == -60.0 and ended["level_after_dbfs"] == -60.0
    assert 0.9 <= ended["since_tx_end_sec"] <= 1.1
    ov = events[2][1]
    assert ov["count"] == 1 and ov["rx_queue_depth"] == 3 and ov["tx_active"] is False and "uptime_sec" in ov
    # Silence that only spans our own TX is not a dropout.
    events.clear()
    blocks(0.0, 3)
    blocks(0.0, 10, tx=True)
    assert not events


def test_tx_hold_ended_is_logged_when_sending_starts_not_after_air_time() -> None:
    from open_hf_l2.frames import StreamID
    from open_hf_l2.link_engine import OpenHFLinkEngine
    from open_hf_l2.rig_io import HFChannelConditions, SimHFChannelHub

    class _Logger:
        def __init__(self) -> None:
            self.events: list[tuple[float, str, dict]] = []

        def log_event(self, kind: str, **fields) -> None:
            self.events.append((time.monotonic(), kind, fields))

    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=9)
    eng = OpenHFLinkEngine("N0CALL", hub.register("N0CALL"), initial_gear="G4")
    log = _Logger()
    eng.logger = log
    held = {"v": True}
    eng.is_tx_held = lambda: held["v"]  # type: ignore[method-assign]
    air = {"start": None}
    orig_tx = eng.backend.transmit

    def slow_tx(iq, audio):  # 1 s of "air time"
        air["start"] = time.monotonic()
        time.sleep(1.0)
        return orig_tx(iq, audio)

    eng.backend.transmit = slow_tx  # type: ignore[method-assign]
    eng.start()
    try:
        eng.send_datagram("CQ", b"hello", stream_id=int(StreamID.CHAT))
        time.sleep(0.6)
        held["v"] = False
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not any(
            k == "tx_item" and f.get("state") == "sent" for _, k, f in log.events
        ):
            time.sleep(0.05)
    finally:
        eng.stop()
    holds = [(t, f) for t, k, f in log.events if k == "tx_busy_hold"]
    assert [f["what"] for _, f in holds] == ["TX held by BUSY", "TX hold ended (channel clear)"]
    t_end, ended = holds[1]
    assert air["start"] is not None and t_end <= air["start"] + 0.05, "hold end was logged after the air time"
    # Held from the queueing to the release at ~0.6 s; the old code also counted the 1 s of air time (~1.6 s).
    assert 0.3 <= ended["held_sec"] <= 1.3, ended["held_sec"]
