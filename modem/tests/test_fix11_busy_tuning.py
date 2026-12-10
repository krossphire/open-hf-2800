"""fix11 BUSY tuning: self-optimising noise model, guardrails both ways, 80 m night static, per-band memory,
level invariance and clipping. Synthetic fixtures only (no recorded audio is committed).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_busy_adaptive import FS, _lumpy  # noqa: E402

from open_hf_l2.link_engine import OpenHFLinkEngine, _busy_band_key  # noqa: E402
from open_hf_l2.rig_io import ChannelBusyDetector, HFChannelConditions, SimHFChannelHub, SimRigBackend  # noqa: E402


# ---------------------------------------------------------------------------------------------------------------
# Synthetic floors
# ---------------------------------------------------------------------------------------------------------------


def _bandpass(x: np.ndarray, lo: float = 300.0, hi: float = 2700.0) -> np.ndarray:
    """Brick-wall FFT band-pass (an SSB/DAX passband)."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / FS)
    X[(f < lo) | (f > hi)] = 0.0
    return np.fft.irfft(X, len(x))


def _floor(rng: np.random.Generator, secs: float, dbfs: float = -55.0) -> np.ndarray:
    x = _bandpass(rng.normal(0.0, 1.0, int(secs * FS)))
    return x / np.std(x) * 10 ** (dbfs / 20)


def _crashes(rng: np.random.Generator, n: int, rms: float, rate_hz: float, lo_db=6.0, hi_db=25.0) -> np.ndarray:
    """Static crashes: fast attack, exponential decay (4-40 ms), random level 6-25 dB over the floor."""
    out = np.zeros(n)
    for t0 in rng.integers(0, n, rng.poisson(rate_hz * n / FS)):
        tau = rng.uniform(0.004, 0.04)
        m = int(min(n - t0, 6 * tau * FS))
        if m < 8:
            continue
        out[t0 : t0 + m] += rms * 10 ** (rng.uniform(lo_db, hi_db) / 20) * np.exp(-np.arange(m) / (tau * FS)) * rng.normal(0, 1, m)
    return _bandpass(out)


def _qrn80_night(rng: np.random.Generator, secs: float, storm_at: float | None = None) -> np.ndarray:
    """Heavy 80 m night floor: ~12 crashes/s, plus an optional 12 s static storm (+8 dB, 40 crashes/s)."""
    x = _floor(rng, secs)
    rms = float(np.std(x))
    x += _crashes(rng, len(x), rms, 12.0)
    if storm_at is not None:
        i, m = int(storm_at * FS), int(12 * FS)
        env = np.minimum(1.0, np.minimum(np.arange(m), m - np.arange(m)) / (0.5 * FS))
        x[i : i + m] += env * (_floor(rng, 12, 20 * np.log10(rms) + 8)[:m] + _crashes(rng, m, rms * 2.5, 40.0))
    return x


def _ft8(n: int, amp: float, rng: np.random.Generator, f0: float = 1250.0) -> np.ndarray:
    sym = int(0.16 * FS)
    f = np.repeat(f0 + 6.25 * rng.integers(0, 8, n // sym + 1), sym)[:n]
    return amp * np.sin(2 * np.pi * np.cumsum(f) / FS)


def _sub_amp(noise: np.ndarray, snr_db: float) -> float:
    """Amplitude for `snr_db` in one 70 Hz sub-band over the in-band (300-2700 Hz) noise density."""
    return float(np.sqrt(2 * np.var(noise) / 2400.0 * 70.3 * 10 ** (snr_db / 10)))


def _feed(d: ChannelBusyDetector, x: np.ndarray) -> np.ndarray:
    n = len(x) // d.hop
    busy = np.zeros(n, bool)
    for j in range(n):
        d.push(x[j * d.hop : (j + 1) * d.hop])
        busy[j] = d.is_busy
    return busy


def _t(busy: np.ndarray, d: ChannelBusyDetector) -> np.ndarray:
    return (np.arange(len(busy)) + 1) * d.hop_sec


# ---------------------------------------------------------------------------------------------------------------
# 80 m night static
# ---------------------------------------------------------------------------------------------------------------


def test_80m_night_static_crashes_and_a_storm_mostly_read_clear() -> None:
    """Dense crashes plus a 12 s static storm: before fix11 the wideband branch and the 1.5 s hold turned this
    into long BUSY stretches (43% of a real pre-sunrise 80 m recording). Impulsive static now does not vote."""
    rng = np.random.default_rng(80)
    x = _qrn80_night(rng, 150.0, storm_at=100.0)
    d = ChannelBusyDetector(fs_audio=FS)
    busy = _feed(d, x)
    t = _t(busy, d)
    assert busy[t > 60].mean() <= 0.15, f"80 m night static read BUSY {busy[t > 60].mean():.0%} of the time"


def test_weak_ft8_on_80m_night_static_still_reads_busy() -> None:
    rng = np.random.default_rng(81)
    x = _qrn80_night(rng, 130.0)
    amp = _sub_amp(x[int(10 * FS) : int(60 * FS)], 8.0)
    spans = [(75.0, 87.6), (105.0, 117.6)]
    for a, b in spans:
        i, j = int(a * FS), int(b * FS)
        x[i:j] += _ft8(j - i, amp, rng)
    d = ChannelBusyDetector(fs_audio=FS)
    busy = _feed(d, x)
    t = _t(busy, d)
    for a, b in spans:
        share = busy[(t >= a + 1.0) & (t <= b)].mean()
        assert share >= 0.8, f"+8 dB FT8 at {a:.0f} s on 80 m static: BUSY only {share:.0%}"


# ---------------------------------------------------------------------------------------------------------------
# Guardrails and the noise model
# ---------------------------------------------------------------------------------------------------------------


def test_learned_thresholds_never_drop_below_the_fixed_defaults() -> None:
    rng = np.random.default_rng(82)
    d = ChannelBusyDetector(fs_audio=FS)
    _feed(d, _floor(rng, 90.0, -70.0))  # clean white floor: fix10 learned peak ~5 dB here
    assert d.adapt_ready
    assert d.tonal_thresh_db >= d.tonal_base_db and d.peak_thresh_db >= d.peak_base_db


def test_modest_signal_on_a_lumpy_floor_is_caught_by_the_slow_branch() -> None:
    """On a lumpy DAX-like floor the learned level thresholds sit ~17-19 dB; a +8 dB FT8 never reaches them in
    one hop, but it stays put, and the slow per-frequency contrast catches it (upper guardrail)."""
    rng = np.random.default_rng(83)
    x = _lumpy(rng, 100.0, 3.0)
    i, m = int(80 * FS), int(12.6 * FS)
    x[i : i + m] += _ft8(m, _sub_amp(x[: int(60 * FS)], 8.0), rng)
    d = ChannelBusyDetector(fs_audio=FS)
    busy = _feed(d, x)
    t = _t(busy, d)
    assert busy[(t >= 81.0) & (t <= 92.6)].mean() >= 0.8
    assert busy[(t > 60) & (t < 79)].mean() <= 0.05


def test_learned_thresholds_are_held_while_a_busy_channel_starves_learning() -> None:
    """fix11: sustained activity used to drop the detector back to the fixed 9/8 dB thresholds (inside a lumpy
    DAX floor), holding BUSY on through the gaps. The learned state is now held until a QSY/mode reset."""
    rng = np.random.default_rng(84)
    d = ChannelBusyDetector(fs_audio=FS)
    _feed(d, _lumpy(rng, 80.0, 3.0))
    assert d.adapt_ready
    learned = (d.tonal_thresh_db, d.peak_thresh_db)
    floor = _lumpy(rng, 260.0, 3.0)
    amp = _sub_amp(floor, 20.0)
    m = int(12.6 * FS)
    busy_air = np.concatenate([_ft8(m, amp, rng, f0) for f0 in (900.0, 1500.0, 2100.0) * 7])[: len(floor)]
    _feed(d, floor + busy_air)  # back-to-back FT8 for longer than the 240 s learning window: no noise-only hops
    assert d.adapt_ready
    assert (d.tonal_thresh_db, d.peak_thresh_db) != (d.tonal_base_db, d.peak_base_db)
    # The starved case itself: no admitted noise-only hops in the window (the spread test fails).
    d._adapt_slots.clear()
    d._update_adaptive_thresholds()
    assert d.adapt_ready and d.adapt_held and d.tonal_thresh_db > d.tonal_base_db
    assert abs(d.tonal_thresh_db - learned[0]) < 3.0
    busy = _feed(d, _lumpy(rng, d.hang_sec + 3.0, 3.0))
    assert not busy[-int(1.0 / d.hop_sec) :].any(), "BUSY stuck on after the activity ended"


def test_per_band_memory_restores_the_learned_noise_model_after_a_qsy_back() -> None:
    rng = np.random.default_rng(85)
    d = ChannelBusyDetector(fs_audio=FS)
    d.request_band_context("40m", initial=True)
    _feed(d, _lumpy(rng, 80.0, 3.0))
    assert d.adapt_ready
    on40 = (d.tonal_thresh_db, d.peak_thresh_db)
    d.request_band_context("80m")
    d.request_adaptive_reset()
    _feed(d, _floor(rng, 2.0, -55.0))
    assert not d.adapt_ready and not d.band_restored  # a new band starts from the fixed defaults
    d.request_band_context("40m")
    d.request_adaptive_reset()
    _feed(d, _lumpy(rng, 0.1, 3.0))
    assert d.band_restored and d.adapt_ready
    assert abs(d.tonal_thresh_db - on40[0]) < 1.0 and abs(d.peak_thresh_db - on40[1]) < 1.0


def test_qsy_passes_the_band_to_the_detector_reset() -> None:
    assert _busy_band_key(3_581_000.0, False) == "80m"
    assert _busy_band_key(7_088_000.0, True) == "40m|narrow"
    assert _busy_band_key(None, False) is None
    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=5)
    be = SimRigBackend(hub, "N0CALL")
    eng = OpenHFLinkEngine("N0CALL", be)
    calls: list[str | None] = []
    be.reset_busy_baseline = lambda band=None: calls.append(band)  # type: ignore[method-assign]
    be.simulated_cat_freq_hz = 7_088_000.0
    eng._check_busy_context()
    be.simulated_cat_freq_hz = 3_581_000.0
    eng._check_busy_context()
    assert calls == ["80m"]


def test_external_dial_changes_are_logged_with_bands() -> None:
    """fix11: a sweep's rigctl F (no GUI QSY) only reached the detector reset; now it is a log event too."""
    hub = SimHFChannelHub(HFChannelConditions(channel_name="awgn", snr_db=20.0), seed=5)
    be = SimRigBackend(hub, "N0CALL")
    eng = OpenHFLinkEngine("N0CALL", be)

    class _Log:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict]] = []

        def log_event(self, kind: str, **f) -> None:
            self.events.append((kind, f))

    eng.logger = _Log()  # type: ignore[assignment]
    be.simulated_cat_freq_hz = 7_088_000.0
    eng._check_busy_context()
    be.simulated_cat_freq_hz = 3_581_000.0  # changed outside the app
    eng._check_busy_context()
    ev = [f for k, f in eng.logger.events if k == "dial_changed"]  # type: ignore[attr-defined]
    assert ev == [dict(old_freq_hz=7_088_000.0, new_freq_hz=3_581_000.0, old_band="40m", new_band="80m", reason="qsy")]


# ---------------------------------------------------------------------------------------------------------------
# Level invariance and clipping
# ---------------------------------------------------------------------------------------------------------------


def test_decisions_do_not_depend_on_absolute_level() -> None:
    """Preamps, high-gain antennas and DAX level move noise and signal together: same audio at -20..+20 dB."""
    rng = np.random.default_rng(86)
    x = _qrn80_night(rng, 90.0) * 0.5
    i, m = int(70 * FS), int(12.6 * FS)
    x[i : i + m] += _ft8(m, _sub_amp(x[: int(60 * FS)], 10.0), rng)
    ref = _feed(ChannelBusyDetector(fs_audio=FS), x)
    assert ref.any()
    for g in (-20.0, -10.0, 10.0, 20.0):
        y = np.clip(x * 10 ** (g / 20), -1.0, 1.0)
        b = _feed(ChannelBusyDetector(fs_audio=FS), y)
        assert np.mean(b != ref) <= 0.005, f"{g:+.0f} dB changed {np.mean(b != ref):.2%} of the decisions"


def test_clipped_full_scale_input_reads_busy_and_never_goes_non_finite() -> None:
    rng = np.random.default_rng(87)
    d = ChannelBusyDetector(fs_audio=FS)
    _feed(d, _floor(rng, 40.0, -60.0))
    loud = np.clip(rng.normal(0, 0.6, int(5 * FS)) + 0.9 * np.sin(2 * np.pi * 1000 * np.arange(int(5 * FS)) / FS), -1, 1)
    busy = _feed(d, loud)
    assert busy[int(0.5 / d.hop_sec) :].mean() >= 0.9
    bad = np.full(4096, np.nan)
    bad[::2] = np.inf
    d.push(bad)
    d.push(np.clip(rng.normal(0, 5.0, 4096), -1, 1))
    for v in (d.tonal_thresh_db, d.peak_thresh_db, d.slow_thresh_db, d.slow_contrast_db, d.last_crest_db):
        assert np.isfinite(v)


def test_busy_replay_wav_and_decision_inputs(tmp_path):
    """fix11 test aid: the offline WAV replay reads a 16-bit WAV, reports the BUSY share and writes the
    signed per-branch margins; the detector keeps the inputs of the hop that asserted BUSY."""
    import csv as _csv
    import wave

    from open_hf_l2.busy_replay import main as replay_main, read_wav, replay

    fs = 48_000
    rng = np.random.default_rng(7)
    x = rng.normal(0.0, 0.01, fs * 40)
    t = np.arange(fs * 5) / fs
    x[fs * 30 : fs * 35] += 0.05 * np.sin(2 * np.pi * 1000.0 * t)
    p = tmp_path / "cap.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(fs)
        pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
        w.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())
    y, rate = read_wav(str(p))
    assert rate == fs and len(y) == len(x)
    summary, rows = replay(y, rate, every_sec=1.0)
    assert 0.08 < summary["busy_share"] < 0.25  # the 5 s tone (+1.5 s hang) of 40 s
    assert summary["flips"] == 2
    assert 39 <= len(rows) <= 41 and "slow_margin_db" in rows[0] and "tonal_margin_db" in rows[0]
    out = tmp_path / "hops.csv"
    assert replay_main([str(p), "--csv", str(out), "--every", "0.5"]) == 0
    with open(out, newline="") as f:
        got = list(_csv.DictReader(f))
    assert 78 <= len(got) <= 81 and any(r["busy"] == "1" for r in got)

    det = ChannelBusyDetector(fs_audio=fs)
    for j in range(len(x) // det.hop):
        det.push(x[j * det.hop : (j + 1) * det.hop])
    assert det.last_assert_inputs.get("frame_busy") is True
    assert det.last_assert_inputs["tonal_margin_db"] > 0
    assert det.last_release_inputs.get("frame_busy") is True
    st = det.take_period_stats()
    assert st["flips"] == 2 and 0.08 < st["busy_share"] < 0.25 and abs(st["period_sec"] - 40.0) < 0.1
    assert det.take_period_stats()["flips"] == 0


def test_band_change_restarts_floor_history():
    """fix11: a QSY to a band whose floor is 11 dB higher (40 m -> 10 m on Andrew's DAX) must not read
    wideband BUSY while the 35 s floor history catches up, and a QSY down must not go deaf."""
    fs = 48_000
    rng = np.random.default_rng(21)
    det = ChannelBusyDetector(fs_audio=fs)
    det.request_band_context("40m|narrow", initial=True)
    hop = det.hop
    quiet = rng.normal(0.0, 0.003, fs * 40)
    for j in range(len(quiet) // hop):
        det.push(quiet[j * hop : (j + 1) * hop])
    det.request_band_context("10m|narrow")
    det.request_adaptive_reset()
    loud = rng.normal(0.0, 0.003 * 10 ** (11 / 20), fs * 30)
    busy = []
    for j in range(len(loud) // hop):
        det.push(loud[j * hop : (j + 1) * hop])
        busy.append(bool(det.is_busy))
    assert np.mean(busy[int(2 / det.hop_sec) :]) < 0.05

    # and back down to 40 m: a +10 dB tone 3 s after the QSY is still caught
    det.request_band_context("40m|narrow")
    det.request_adaptive_reset()
    q2 = rng.normal(0.0, 0.003, fs * 12)
    t = np.arange(fs * 6) / fs
    q2[fs * 3 : fs * 9] += 0.003 * 10 ** (10 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 1200.0 * t) * 3
    hits = []
    for j in range(len(q2) // hop):
        det.push(q2[j * hop : (j + 1) * hop])
        if 4.0 <= (j + 1) * det.hop_sec <= 9.0:
            hits.append(bool(det.is_busy))
    assert np.mean(hits) > 0.9


def _harmonic_voice(n, rng, fs=48_000):
    from scipy.signal import butter, sosfilt

    env = np.zeros(n)
    i = 0
    while i < n:
        on = int(rng.uniform(0.08, 0.3) * fs)
        off = int(rng.uniform(0.04, 0.25) * fs)
        if rng.random() < 0.15:
            off = int(rng.uniform(0.3, 0.8) * fs)
        env[i : i + on] = np.hanning(min(on, n - i))
        i += on + off
    f0 = 120.0 * (1 + 0.1 * np.sin(2 * np.pi * 0.7 * np.arange(n) / fs))
    ph = 2 * np.pi * np.cumsum(f0) / fs
    v = sum(np.sin(h * ph) / h**0.7 for h in range(1, 24))
    v = sosfilt(butter(2, [400, 1400], btype="band", fs=fs, output="sos"), v) * 2 + v * 0.5
    v = sosfilt(butter(4, [300, 2700], btype="band", fs=fs, output="sos"), v)
    return v / np.std(v), env


def test_ssb_voice_and_short_bursts_are_not_gated_as_static():
    """fix11 review: syllabic SSB voice (high 0.5 s crest, pauses) and a short strong data burst must still
    read BUSY; the impulsive-static gate is for crashes only."""
    fs = 48_000
    rng = np.random.default_rng(5)
    n = fs * 70
    noise = rng.normal(0.0, 0.003, n)
    v, env = _harmonic_voice(n, rng)
    env[: fs * 40] = 0.0
    for snr in (6.0, 10.0):
        det = ChannelBusyDetector(fs_audio=fs)
        x = noise + v * env * 0.003 * 10 ** (snr / 20)
        busy = []
        for j in range(n // det.hop):
            det.push(x[j * det.hop : (j + 1) * det.hop])
            if (j + 1) * det.hop_sec > 41:
                busy.append(bool(det.is_busy))
        assert np.mean(busy) > 0.9, (snr, np.mean(busy))

    from scipy.signal import butter, sosfilt

    y = noise[: fs * 70].copy()
    spans = []
    for a in range(45, 68, 4):
        i, k = int(a * fs), int(0.3 * fs)
        y[i : i + k] += sosfilt(butter(4, [300, 2700], btype="band", fs=fs, output="sos"), rng.normal(0, 1, k)) / 0.6 * 0.03
        spans.append((a, a + 0.3))
    det = ChannelBusyDetector(fs_audio=fs)
    b = np.zeros(len(y) // det.hop, dtype=bool)
    for j in range(len(b)):
        det.push(y[j * det.hop : (j + 1) * det.hop])
        b[j] = det.is_busy
    t = (np.arange(len(b)) + 1) * det.hop_sec
    assert all(b[(t >= a) & (t <= c + 0.3)].any() for a, c in spans)
