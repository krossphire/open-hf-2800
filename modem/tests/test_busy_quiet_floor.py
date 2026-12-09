"""A quiet receiver (flat noise floor, as from DAX into a dummy load) must not read as a busy channel."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / "modem", _ROOT / "bench", _ROOT / "sim"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from open_hf_bench.audio_io import AUDIO_FS_HZ
from open_hf_l2.rig_io import ChannelBusyDetector, StreamingBurstDetector

FS = int(AUDIO_FS_HZ)
CHUNK = FS // 20  # 50 ms
SECONDS = 30


def _floor(dbfs: float, resample_from: int | None, seed: int = 7) -> np.ndarray:
    """White noise at `dbfs` RMS, 16-bit quantized; optionally made at `resample_from` Hz and resampled to 48 kHz."""
    rng = np.random.default_rng(seed)
    rms = 10 ** (dbfs / 20)
    src_fs = resample_from or FS
    x = rng.normal(0.0, rms, SECONDS * src_fs)
    if resample_from:
        # Linear interpolation, like a cheap OS sample-rate converter (Windows MME/shared mode).
        n = SECONDS * FS
        x = np.interp(np.arange(n) * (src_fs / FS), np.arange(len(x)), x)
    return np.round(x * 32768.0) / 32768.0


def _busy_share(det, x: np.ndarray, attr: str) -> float:
    states = []
    for i in range(0, len(x) - CHUNK + 1, CHUNK):
        out = det.push(x[i : i + CHUNK])
        if not isinstance(out, bool):
            list(out or ())
        states.append(bool(getattr(det, attr)))
    return float(np.mean(states))


@pytest.mark.parametrize("dbfs", [-60.0, -40.0])
@pytest.mark.parametrize("resample_from", [None, 44100])
def test_flat_floor_reads_clear(dbfs: float, resample_from: int | None) -> None:
    x = _floor(dbfs, resample_from)
    cbd = _busy_share(ChannelBusyDetector(fs_audio=FS), x, "is_busy")
    sbd = _busy_share(StreamingBurstDetector(fs_audio=FS), x, "is_channel_busy")
    label = f"{dbfs:.0f} dBFS{' (44.1k->48k)' if resample_from else ''}"
    print(f"  {label:22s} ChannelBusyDetector busy {cbd:4.0%}, StreamingBurstDetector busy {sbd:4.0%}")
    assert cbd == 0.0, f"ChannelBusyDetector read busy {cbd:.0%} of a flat {label} floor"
    assert sbd == 0.0, f"StreamingBurstDetector read busy {sbd:.0%} of a flat {label} floor"
