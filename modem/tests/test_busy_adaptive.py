"""Adaptive tonal/peak BUSY thresholds (fix6).

Andrew's Flex DAX RX on a dummy load read BUSY forever: plain receiver noise put the tonal and
peak-over-median statistics at +8..+11 dB, right on the old fixed +9 / +8 dB thresholds. The detector
now learns each statistic's noise distribution and trips only above that learned baseline.

SNRs for weak signals are per 70 Hz detector sub-band (signal power vs noise power in 70.3 Hz).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from open_hf_l2.rig_io import (  # noqa: E402
    ChannelBusyDetector,
    _StatBaseline,
    busy_levels,
    busy_sensitivity_settings,
    format_busy_levels,
)

FS = 48_000
# Adaptive thresholds need >= 30 s of quiet hops spread over >= 60 s (review of #20), so check after 70 s.
WARMUP_SEC = 70.0


# ---------------------------------------------------------------------------------------------------------------
# Signal generators
# ---------------------------------------------------------------------------------------------------------------


def _white(rng: np.random.Generator, secs: float, dbfs: float = -72.0) -> np.ndarray:
    return rng.normal(0.0, 1.0, int(secs * FS)) * 10 ** (dbfs / 20)


def _colored(rng: np.random.Generator, secs: float, tilt_db_per_oct: float, rolloff: float = 30.0) -> np.ndarray:
    """Noise with an SSB-filter-like 300-2700 Hz passband, skirts, and a spectral tilt (pink-ish if negative)."""
    n = int(secs * FS)
    X = np.fft.rfft(rng.normal(0.0, 1.0, n))
    f = np.maximum(np.fft.rfftfreq(n, 1 / FS), 1.0)
    g = 10 ** (tilt_db_per_oct * np.log2(f / 1500.0) / 20)
    lo, hi = 300.0, 2700.0
    g[f < lo] *= 10 ** (-rolloff * np.log2(lo / f[f < lo]) / 20)
    g[f > hi] *= 10 ** (-rolloff * np.log2(f[f > hi] / hi) / 20)
    y = np.fft.irfft(X * g, n)
    return y * 10 ** (-72.0 / 20) / np.std(y)


def _lumpy(rng: np.random.Generator, secs: float, sigma_db: float, corr_sec: float = 0.4) -> np.ndarray:
    """Gaussian noise whose spectrum fluctuates slowly (log-normal per-bin gain, ~0.4 s, ~70 Hz correlation).

    With sigma_db ~3 the detector statistics match the fix5 dummy-load log from Andrew's DAX RX 1:
    tonal ~+9..+11 dB and peak ~+8..+9 dB at trip time, while in-band power stays at the floor.
    """
    nper = 1024
    hop = nper // 2
    n = int(secs * FS)
    x = rng.normal(0.0, 1.0, n + nper)
    win = np.sqrt(np.hanning(nper + 1)[:-1])
    nb = nper // 2 + 1
    a = np.exp(-hop / FS / corr_sec)
    z = rng.normal(0.0, 1.0, nb)
    y = np.zeros(n + nper)
    for s in range(0, n, hop):
        z = a * z + np.sqrt(1 - a * a) * rng.normal(0.0, 1.0, nb)
        g = 10 ** (sigma_db * np.convolve(z, np.ones(3) / np.sqrt(3), mode="same") / 20)
        y[s : s + nper] += np.fft.irfft(np.fft.rfft(x[s : s + nper] * win) * g, nper) * win
    y = y[:n]
    return y * 10 ** (-72.0 / 20) / np.std(y)


def _amp(noise: np.ndarray, snr_db: float) -> float:
    """Tone amplitude for `snr_db` against white-ish noise power in one 70.3 Hz sub-band."""
    density = float(np.var(noise)) / (FS / 2)
    return float(np.sqrt(2 * density * 70.3 * 10 ** (snr_db / 10)))


def _signal(kind: str, n: int, amp: float, rng: np.random.Generator) -> np.ndarray:
    t = np.arange(n) / FS
    if kind == "tone":
        return amp * np.sin(2 * np.pi * 1234.0 * t)
    if kind == "ft8":  # 8-GFSK-like: 6.25 Hz tone steps, 0.16 s symbols, inside one sub-band
        sym = int(0.16 * FS)
        f = np.repeat(1200.0 + 6.25 * rng.integers(0, 8, n // sym + 1), sym)[:n]
        return amp * np.sin(2 * np.pi * np.cumsum(f) / FS)
    if kind == "ofdm":  # 8 PSK-keyed carriers, one per sub-band, each at `amp`
        sym = int(0.1 * FS)
        y = np.zeros(n)
        for k in range(8):
            ph = np.repeat(rng.uniform(0, 2 * np.pi, n // sym + 1), sym)[:n]
            y += np.sin(2 * np.pi * (800.0 + 70.3 * k) * t + ph)
        return amp * y
    raise ValueError(kind)


def _run(x: np.ndarray, **kw) -> tuple[np.ndarray, ChannelBusyDetector]:
    d = ChannelBusyDetector(fs_audio=FS, **kw)
    busy = np.zeros(len(x) // d.hop, dtype=bool)
    for j in range(len(busy)):
        d.push(x[j * d.hop : (j + 1) * d.hop])
        busy[j] = d.is_busy
    return busy, d


def _after_warmup(busy: np.ndarray, d: ChannelBusyDetector) -> np.ndarray:
    return busy[int(WARMUP_SEC / d.hop_sec) :]


# ---------------------------------------------------------------------------------------------------------------
# Noise must read CLEAR
# ---------------------------------------------------------------------------------------------------------------


def test_white_and_colored_noise_read_clear_at_several_fft_sizes() -> None:
    rng = np.random.default_rng(601)
    for n_fft in (1024, 2048, 4096):
        for name, x in (
            ("white", _white(rng, 160)),
            ("colored flat", _colored(rng, 160, 0.0)),
            ("colored -3 dB/oct", _colored(rng, 160, -3.0)),
        ):
            busy, d = _run(x, n_fft=n_fft)
            frac = float(np.mean(_after_warmup(busy, d)))
            assert frac <= 0.01, f"{name} n_fft={n_fft}: busy {frac:.3%}"
            assert d.adapt_ready


def test_long_white_noise_run_is_clear_over_99_percent() -> None:
    busy, d = _run(_white(np.random.default_rng(602), 600))
    assert float(np.mean(_after_warmup(busy, d))) <= 0.01


def test_low_sensitivity_and_averaging_settings_also_clear() -> None:
    rng = np.random.default_rng(603)
    s = busy_sensitivity_settings("low")
    for kw in (
        dict(threshold_offset_db=s["offset_db"], votes_needed=s["votes_needed"], votes_window=s["votes_window"]),
        dict(votes_needed=3, votes_window=5),  # lighter persistence
        dict(subband_bins=2),  # finer sub-bands (more, noisier maxima)
        dict(subband_bins=5),
    ):
        busy, d = _run(_lumpy(rng, 160, 2.0), **kw)
        frac = float(np.mean(_after_warmup(busy, d)))
        assert frac <= 0.01, f"{kw}: busy {frac:.3%}"


def test_replay_of_dax_dummy_load_noise_distribution_now_clears() -> None:
    """fix5 log, 12:25-12:32Z: in-band ~-72 dBFS at the floor, tonal +9.4..+11.3 dB and peak ~+8.6 dB at trips,
    votes mostly >= 5/7, BUSY held 100-355 s and never cleared. Lumpy noise with sigma 3 dB reproduces that."""
    x = _lumpy(np.random.default_rng(604), 240, 3.0)

    old_busy, old = _run(x, adaptive=False)
    new_busy, new = _run(x)

    # 1. The replay really has the logged shape: statistics near the old thresholds, power at the floor.
    tonal, peak = [], []
    d = ChannelBusyDetector(fs_audio=FS, adaptive=False)
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
        if j * d.hop_sec > WARMUP_SEC:
            tonal.append(d.last_tonal_db)
            peak.append(d.last_peak_db)
    assert 9.0 <= np.percentile(tonal, 90) <= 11.5
    assert 7.0 <= np.percentile(peak, 95) <= 9.5

    # 2. Old fixed thresholds: BUSY a large share of the time (the bug). New: clear >= 99 %.
    assert float(np.mean(_after_warmup(old_busy, old))) >= 0.2
    assert float(np.mean(_after_warmup(new_busy, new))) <= 0.01

    # 3. The learned thresholds sit above the logged trip values.
    assert new.adapt_ready
    assert new.tonal_thresh_db > 11.3
    assert new.peak_thresh_db > 8.6


def test_warmup_uses_fixed_thresholds_until_enough_noise_is_learned() -> None:
    d = ChannelBusyDetector(fs_audio=FS)
    assert (d.tonal_thresh_db, d.peak_thresh_db) == (9.0, 8.0) and not d.adapt_ready
    x = _white(np.random.default_rng(605), 3.0)
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert not d.adapt_ready and (d.tonal_thresh_db, d.peak_thresh_db) == (9.0, 8.0)
    x = _white(np.random.default_rng(606), 40.0)  # 43 s: enough hops, not yet spread over 60 s
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert not d.adapt_ready and (d.tonal_thresh_db, d.peak_thresh_db) == (9.0, 8.0)
    x = _white(np.random.default_rng(607), 25.0)
    for j in range(len(x) // d.hop):
        d.push(x[j * d.hop : (j + 1) * d.hop])
    assert d.adapt_ready
    d.reset()
    assert not d.adapt_ready and (d.tonal_thresh_db, d.peak_thresh_db) == (9.0, 8.0)


# ---------------------------------------------------------------------------------------------------------------
# Real signals must still read BUSY
# ---------------------------------------------------------------------------------------------------------------


def _detect(noise: np.ndarray, kind: str, snr_db: float, rng: np.random.Generator, **kw) -> tuple[float | None, float]:
    """Insert a 12.6 s signal at t=75 s (after learning); return (seconds to first BUSY, share of the signal time BUSY)."""
    x = noise.copy()
    i, m = int(75 * FS), int(12.6 * FS)
    x[i : i + m] += _signal(kind, m, _amp(noise, snr_db), rng)
    busy, d = _run(x, **kw)
    seg = busy[int(75 / d.hop_sec) : int(87.6 / d.hop_sec)]
    first = float(np.argmax(seg) * d.hop_sec) if seg.any() else None
    return first, float(seg.mean())


def test_weak_tone_ft8_and_ofdm_6_to_10_db_read_busy_within_persistence_window() -> None:
    rng = np.random.default_rng(607)
    noise = _white(rng, 95)
    for kind in ("tone", "ft8", "ofdm"):
        for snr in (6.0, 8.0, 10.0):
            first, share = _detect(noise, kind, snr, rng)
            # fix11: the learned tonal/peak thresholds may no longer drop below the fixed 9/8 dB defaults (Andrew's
            # lower guardrail), so +6 dB signals on a clean white floor are now caught by the slow-contrast
            # branch, which needs up to ~1 s; +8 and +10 dB keep the 0.5 s bound.
            limit = 1.0 if snr < 8.0 else 0.5
            assert first is not None and first <= limit, f"{kind} +{snr} dB: first BUSY after {first} s"
            assert share >= 0.9, f"{kind} +{snr} dB: BUSY only {share:.0%} of the transmission"


def test_on_lumpy_floor_10_db_signals_still_read_busy() -> None:
    rng = np.random.default_rng(608)
    noise = _lumpy(rng, 95, 2.0)
    for kind in ("tone", "ofdm"):
        first, share = _detect(noise, kind, 10.0, rng)
        assert first is not None and first <= 1.0, f"{kind}: first BUSY after {first} s"
        assert share >= 0.8, f"{kind}: BUSY only {share:.0%}"


def test_max_clamp_keeps_strong_signals_busy_on_the_worst_floor() -> None:
    rng = np.random.default_rng(609)
    noise = _lumpy(rng, 95, 4.0)
    first, share = _detect(noise, "tone", 16.0, rng)
    _, d = _run(noise[: int(70 * FS)])
    assert d.tonal_thresh_db <= d.tonal_max_db and d.peak_thresh_db <= d.peak_max_db
    assert first is not None and first <= 0.5 and share >= 0.95


def test_qrn_crashes_do_not_trip_the_lower_peak_threshold() -> None:
    for seed in range(4):
        rng = np.random.default_rng(700 + seed)
        x = _colored(rng, 90, 0.0)
        for t0 in np.arange(20.0, 89.0, 3.0):  # 50 ms crashes, +25 dB, every 3 s
            i, m = int(t0 * FS), int(0.05 * FS)
            x[i : i + m] += rng.normal(0, 1, m) * np.exp(-np.linspace(0, 3, m)) * 10 ** ((-72 + 25) / 20)
        busy, d = _run(x)
        assert float(np.mean(_after_warmup(busy, d))) == 0.0, f"seed {seed}"


# ---------------------------------------------------------------------------------------------------------------
# Baseline estimator and logging
# ---------------------------------------------------------------------------------------------------------------


def test_stat_baseline_ignores_traffic_present_part_of_the_time() -> None:
    rng = np.random.default_rng(610)
    clean = _StatBaseline(4000, 100, 2.6)
    dirty = _StatBaseline(4000, 100, 2.6)
    for _ in range(4000):
        v = float(rng.gumbel(6.0, 0.8))
        clean.add(v)
        dirty.add(v + 12.0 if rng.random() < 0.25 else v)  # a +12 dB signal 25 % of the time
    assert clean.recompute() is not None and dirty.recompute() is not None
    assert dirty.baseline_db - clean.baseline_db < 2.0  # type: ignore[operator]


def test_stat_baseline_needs_min_samples_and_skips_nan() -> None:
    b = _StatBaseline(100, 20, 2.6)
    for _ in range(19):
        b.add(5.0)
    b.add(float("nan"))
    assert b.recompute() is None and b.count == 19
    b.add(5.0)
    assert b.recompute() is not None


def test_learned_baselines_are_logged() -> None:
    _, d = _run(_white(np.random.default_rng(611), 70))
    levels = busy_levels(SimpleNamespace(_detector=SimpleNamespace(busy_detector=d)))
    for key in (
        "adapt_ready",
        "tonal_db",
        "peak_stat_db",
        "tonal_learned_db",
        "peak_learned_db",
        "tonal_noise_p50_db",
        "peak_noise_p50_db",
        "tonal_base_db",
        "peak_base_db",
        "learned_hops",
    ):
        assert key in levels, key
    assert levels["adapt_ready"] is True
    assert levels["tonal_thresh_db"] == round(d.tonal_thresh_db, 1)
    assert "learned noise baseline" in format_busy_levels(levels)
