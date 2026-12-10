"""Adaptive BUSY must not learn a real signal as noise (review of #20, PR 4).

Tuning onto a channel that is already in use (CW or FT8 at +12 to +15 dB in one sub-band) only lifts the
2.4 kHz in-band power by ~2 dB, so a power-only admission gate let the signal into the learned baseline and
pushed the thresholds up until BUSY dropped mid-transmission. These tests start the detector on an occupied
channel, run it long enough that the old code had desensitized, and check BUSY holds the whole time.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_busy_adaptive import FS, _amp, _lumpy, _run, _signal, _white  # noqa: E402

from open_hf_l2.rig_io import ChannelBusyDetector, busy_levels  # noqa: E402


def _cw(n: int, amp: float, rng: np.random.Generator, wpm: float = 20.0) -> np.ndarray:
    """Hand-keyed-looking CW at 1234 Hz: random ~55 % key-down elements of one dit each."""
    el = int(1.2 / wpm * FS)
    keys = rng.random(n // el + 2) < 0.55
    k = np.repeat(keys, el)[:n].astype(float)
    return amp * k * np.sin(2 * np.pi * 1234.0 * np.arange(n) / FS)


def _ft8_every_cycle(n: int, amp: float, rng: np.random.Generator) -> np.ndarray:
    """A station on every 15 s FT8 cycle (12.6 s on, 2.4 s off), starting before we tune in."""
    y = np.zeros(n)
    cyc, m, lead = int(15 * FS), int(12.6 * FS), int(0.5 * FS)
    for s in range(0, n, cyc):
        mm = min(m, n - s - lead)
        if mm > 0:
            y[s + lead : s + lead + mm] += _signal("ft8", mm, amp, rng)
    return y


def _on_air(kind: str, t: np.ndarray) -> np.ndarray:
    if kind == "cw":
        return np.ones_like(t, dtype=bool)
    ph = t % 15.0
    return (ph > 1.0) & (ph < 13.0)  # inside the FT8 transmission, 0.5 s clear of its edges


def test_tuning_onto_occupied_channel_never_desensitizes() -> None:
    secs = 100.0
    for noise_kind in ("white", "lumpy"):
        for kind in ("cw", "ft8"):
            for snr in (12.0, 15.0):
                rng = np.random.default_rng(int(snr) * 10 + (kind == "ft8") + 2 * (noise_kind == "lumpy"))
                noise = _white(rng, secs) if noise_kind == "white" else _lumpy(rng, secs, 2.0)
                a = _amp(noise, snr)
                sig = _cw(len(noise), a, rng) if kind == "cw" else _ft8_every_cycle(len(noise), a, rng)
                busy, d = _run(noise + sig)
                t = (np.arange(len(busy)) + 1) * d.hop_sec
                on = _on_air(kind, t) & (t > 2.0)
                late = on & (t > 60.0)  # after the old 8 s / 240 s learning would have absorbed it
                share, late_share = float(busy[on].mean()), float(busy[late].mean())
                tag = f"{kind} +{snr:.0f} dB on {noise_kind} noise"
                assert share >= 0.95, f"{tag}: BUSY only {share:.0%} of the time it was on the air"
                assert late_share >= 0.95, f"{tag}: BUSY only {late_share:.0%} after 60 s (desensitized)"
                assert d.tonal_thresh_db <= d.tonal_base_db + 1e-6 and d.peak_thresh_db <= d.peak_base_db + 1e-6, (
                    f"{tag}: thresholds rose to tonal {d.tonal_thresh_db:.1f} / peak {d.peak_thresh_db:.1f} "
                    "while the channel was occupied"
                )


def test_signal_arriving_after_learning_is_not_learned_away() -> None:
    rng = np.random.default_rng(901)
    noise = _white(rng, 150.0)
    a = _amp(noise, 12.0)
    i = int(75 * FS)
    x = noise.copy()
    x[i:] += _cw(len(x) - i, a, rng)
    busy, d = _run(x)
    t = (np.arange(len(busy)) + 1) * d.hop_sec
    assert d.adapt_ready
    assert float(busy[(t > 76.0)].mean()) >= 0.95
    assert float(busy[(t > 130.0)].mean()) >= 0.95, "a 75 s CW over was learned as noise"


def test_learned_threshold_rise_is_capped_above_fixed_defaults() -> None:
    """fix10: the ceiling is the lower of fixed + 10 dB and noise median + 8 dB (never below fixed)."""
    _, d = _run(_lumpy(np.random.default_rng(902), 90.0, 4.0))  # worst floor: learned baseline wants > +14 dB
    assert d.adapt_ready
    assert d.max_rise_db <= 10.0 and d.max_over_median_db <= 8.0
    for thr, base, stat in (
        (d.tonal_thresh_db, d.tonal_base_db, d._tonal_stat),
        (d.peak_thresh_db, d.peak_base_db, d._peak_stat),
    ):
        ceiling = max(base, min(base + d.max_rise_db, stat.p50_db + d.max_over_median_db))
        assert thr <= ceiling + 1e-6


def test_learning_needs_30_s_spread_over_60_s() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    x = _white(np.random.default_rng(903), 50.0)
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert d._tonal_stat.count * d.hop_sec >= 30.0, "plenty of quiet hops already"
    assert not d.adapt_ready, "but they only span 50 s: keep the fixed thresholds"


def test_adaptive_reset_falls_back_to_fixed_thresholds_and_relearns() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    x = _lumpy(np.random.default_rng(904), 150.0, 3.0)
    half = int(70 * FS) // d.hop
    for j in range(half):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert d.adapt_ready and d.tonal_thresh_db > d.tonal_base_db
    d.request_adaptive_reset()  # QSY: may be called from another thread; applied on the next hop
    d.push(x[half * d.hop : (half + 1) * d.hop])
    assert not d.adapt_ready
    assert (d.tonal_thresh_db, d.peak_thresh_db) == (d.tonal_base_db, d.peak_base_db)
    assert d._tonal_stat.count <= 1
    for j in range(half + 1, len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert d.adapt_ready, "relearned on the new channel"


class _ResetBackend:
    def __init__(self) -> None:
        self.simulated_cat_freq_hz = 14_074_000.0
        self.resets = 0

    def reset_busy_baseline(self) -> None:
        self.resets += 1


def test_engine_resets_busy_baseline_on_qsy_and_mode_change() -> None:
    from open_hf_l2.link_engine import OpenHFLinkEngine
    from open_hf_l2.rig_io import HFChannelConditions, SimHFChannelHub

    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=4)
    eng = OpenHFLinkEngine("N0CALL", hub.register("N0CALL"), initial_gear="G4")
    b = _ResetBackend()
    eng.backend = b
    eng._check_busy_context()
    assert b.resets == 0
    b.simulated_cat_freq_hz += 60.0  # small tweak: keep the baseline
    eng._check_busy_context()
    assert b.resets == 0
    b.simulated_cat_freq_hz += 60.0  # 120 Hz from where it was learned
    eng._check_busy_context()
    assert b.resets == 1
    b.simulated_cat_freq_hz = 7_074_000.0  # band change
    eng._check_busy_context()
    assert b.resets == 2
    eng.narrow_only = not eng.narrow_only  # wide/narrow mode change
    eng._check_busy_context()
    assert b.resets == 3


def test_busy_levels_logs_peak_statistic_not_tonal() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    d.last_tonal_db, d.last_peak_db = 9.7, 4.2
    levels = busy_levels(SimpleNamespace(_detector=SimpleNamespace(busy_detector=d)))
    assert levels["peak_db"] == 4.2 and levels["tonal_db"] == 9.7


# --- static narrow spur in the floor (Jason's note on #28) ---------------------------------------------------


def _with_spur(noise: np.ndarray, spur_db: float, freq_hz: float = 1850.0) -> np.ndarray:
    return noise + _amp(noise, spur_db) * np.sin(2 * np.pi * freq_hz * np.arange(len(noise)) / FS)


def test_static_spur_blocks_learning_but_only_ever_keeps_the_fixed_thresholds() -> None:
    """A spur that sits in one sub-band all the time looks like a signal to `_signal_evidence`.

    Until `_background_db` has seen it for `background_sec` (240 s by default) nothing is learned: the
    thresholds stay at the fixed defaults, the safe direction. It never desensitizes and never raises BUSY
    by itself when it is below the fixed thresholds.
    """
    for noise_kind in ("white", "lumpy"):
        rng = np.random.default_rng(910 + (noise_kind == "lumpy"))
        noise = _white(rng, 120.0) if noise_kind == "white" else _lumpy(rng, 120.0, 2.0)
        busy, d = _run(_with_spur(noise, 6.5))
        t = (np.arange(len(busy)) + 1) * d.hop_sec
        assert not d.adapt_ready and d.last_signal_evidence, noise_kind
        assert (d.tonal_thresh_db, d.peak_thresh_db) == (d.tonal_base_db, d.peak_base_db), noise_kind
        if noise_kind == "white":
            assert float(busy[t > 20.0].mean()) <= 0.10, "a +6.5 dB spur is under the fixed thresholds"


def test_static_spur_becomes_background_and_learning_then_proceeds_without_missing_real_signals() -> None:
    """Once the spur has been there for the whole background window it is background: evidence clears, the
    baseline learns, and a real CW signal on another frequency still reads BUSY (no weakening)."""
    for noise_kind in ("white", "lumpy"):
        rng = np.random.default_rng(920 + (noise_kind == "lumpy"))
        secs = 160.0
        noise = _white(rng, secs) if noise_kind == "white" else _lumpy(rng, secs, 2.0)
        x = _with_spur(noise, 7.0)
        a = _amp(noise, 12.0)
        i = int(125 * FS)
        x[i:] += _cw(len(x) - i, a, rng)  # CW at 1234 Hz, the spur is at 1850 Hz
        busy, d = _run(x, background_sec=40.0)  # shortened from 240 s so the test stays quick
        t = (np.arange(len(busy)) + 1) * d.hop_sec
        assert d.adapt_ready, f"{noise_kind}: spur never became background; learning stayed blocked"
        assert d.tonal_thresh_db <= d.tonal_base_db + d.max_rise_db + 1e-6, noise_kind
        assert d.peak_thresh_db <= d.peak_base_db + d.max_rise_db + 1e-6, noise_kind
        before = (t > 100.0) & (t < 124.0)  # spur only, learned
        assert float(busy[before].mean()) <= 0.05, f"{noise_kind}: spur alone reads BUSY {busy[before].mean():.0%}"
        cw_on = t > 127.0
        assert float(busy[cw_on].mean()) >= 0.95, f"{noise_kind}: CW over the spur read BUSY {busy[cw_on].mean():.0%}"


def test_adaptive_levels_count_only_slots_that_have_enough_hops() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    need = max(1, int(round(1.0 / d.hop_sec)))
    d._adapt_slots = {0: need, 1: need - 1, 2: 1, 3: need + 5}
    assert d.adaptive_levels()["learned_slots"] == 2
    assert not d.adaptive_levels()["adapt_ready"]  # nowhere near 12 slots


def test_thresholds_are_only_refit_every_12_hops() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    calls: list[int] = []
    orig = d._update_adaptive_thresholds
    d._update_adaptive_thresholds = lambda: (calls.append(d._hop_count), orig())  # type: ignore[method-assign]
    x = _white(np.random.default_rng(930), 20.0)
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    hops = len(x) // d.hop
    assert not d.adapt_ready  # the whole run is warmup: the old `or not adapt_ready` refit every hop
    assert len(calls) <= hops // 12 + 1, (len(calls), hops)
    assert calls and all(c % 12 == 0 for c in calls)
