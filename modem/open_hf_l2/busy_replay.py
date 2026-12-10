"""Offline replay of a receive WAV through the channel-BUSY detector (fix11 test aid).

    ohf-daemon --busy-replay capture.wav [--sensitivity low] [--offset 1.5] [--csv hops.csv] [--every 1.0]
    python -m open_hf_l2.busy_replay capture.wav ...

Feeds the file through the same ChannelBusyDetector the daemon uses (hop by hop, receive only; nothing is
keyed and no radio is touched) and prints a summary: share of time BUSY, BUSY/clear flips, stretch lengths,
which branch tripped, and the learned thresholds. --csv writes one row per --every seconds (default each hop)
with the decision and the signed margin of every branch. 48 kHz is expected (DAX); other rates are resampled
linearly. Stereo is averaged to mono. PCM 16/24/32-bit and 32-bit float WAV are accepted.
"""

from __future__ import annotations

import argparse
import csv
import math
import struct
import sys
from typing import Any

import numpy as np

from .rig_io import ChannelBusyDetector, busy_sensitivity_settings

FS = 48_000
#: Decision inputs written per row (ChannelBusyDetector.last_inputs; blank before the floor is known).
INPUT_KEYS = (
    "tonal_margin_db",
    "peak_margin_db",
    "wideband_margin_db",
    "slow_margin_db",
    "slow_confirm_db",
    "crest_db",
    "impulsive_static",
    "evidence_hit",
)


def read_wav(path: str) -> tuple[np.ndarray, int]:
    """Mono float32 samples in [-1, 1] and the sample rate. Handles WAVE_FORMAT_PCM and IEEE float."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"{path}: not a RIFF/WAVE file")
    pos, fmt, raw = 12, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos : pos + 4], struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        body = data[pos + 8 : pos + 8 + size]
        if cid == b"fmt ":
            if len(body) < 16:
                raise ValueError(f"{path}: truncated fmt chunk")
            tag, ch, rate, _br, _ba, bits = struct.unpack("<HHIIHH", body[:16])
            if ch == 0 or rate <= 0:
                raise ValueError(f"{path}: bad channel count or sample rate")
            if tag == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE: real tag in the sub-format GUID
                tag = struct.unpack("<H", body[24:26])[0]
            fmt = (tag, ch, rate, bits)
        elif cid == b"data":
            # ffmpeg writing to a pipe leaves size 0 / 0xFFFFFFFF: take the rest of the file
            raw = data[pos + 8 :] if size in (0, 0xFFFFFFFF) or pos + 8 + size > len(data) else body
            break
        pos += 8 + size + (size & 1)
    if fmt is None or raw is None:
        raise ValueError(f"{path}: missing fmt or data chunk")
    tag, ch, rate, bits = fmt
    if tag == 3 and bits == 32:
        x = np.frombuffer(raw[: len(raw) // 4 * 4], "<f4").astype(np.float32)
    elif tag == 1 and bits == 16:
        x = np.frombuffer(raw[: len(raw) // 2 * 2], "<i2").astype(np.float32) / 32768.0
    elif tag == 1 and bits == 24:
        b = np.frombuffer(raw[: len(raw) // 3 * 3], np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = (np.where(v >= 1 << 23, v - (1 << 24), v)).astype(np.float32) / float(1 << 23)
    elif tag == 1 and bits == 32:
        x = np.frombuffer(raw[: len(raw) // 4 * 4], "<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"{path}: unsupported WAV format tag {tag} / {bits} bits")
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    return np.ascontiguousarray(x, dtype=np.float32), int(rate)


def replay(
    x: np.ndarray,
    rate: int = FS,
    sensitivity: str = "normal",
    offset_db: float = 0.0,
    band: str | None = None,
    every_sec: float = 0.0,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run the detector over `x`; returns (summary, rows)."""
    if rate != FS and len(x):
        t_new = np.arange(int(len(x) * FS / rate)) / FS
        x = np.interp(t_new, np.arange(len(x)) / rate, x).astype(np.float32)
    bs = busy_sensitivity_settings(sensitivity, offset_db)
    det = ChannelBusyDetector(
        fs_audio=FS,
        threshold_offset_db=float(bs["offset_db"]),
        votes_needed=int(bs["votes_needed"]),
        votes_window=int(bs["votes_window"]),
    )
    if band:
        det.request_band_context(band, initial=True)
    hop = det.hop
    n = len(x) // hop
    rows: list[dict[str, Any]] = []
    busy = np.zeros(n, dtype=bool)
    hot_by_branch: dict[str, int] = {}
    next_row = 0.0
    for i in range(n):
        det.push(x[i * hop : (i + 1) * hop])
        busy[i] = bool(det.is_busy)
        inp = dict(det.last_inputs or {})
        if inp.get("frame_busy"):
            for b in (det.last_branch or "?").split("+"):
                hot_by_branch[b] = hot_by_branch.get(b, 0) + 1
        t = (i + 1) * hop / FS
        if t + 1e-9 >= next_row:
            next_row = t + max(0.0, every_sec)
            rows.append(
                {
                    "t_sec": round(t, 3),
                    "busy": int(busy[i]),
                    "branch": det.last_branch,
                    "in_band_dbfs": round(float(det.last_total_db), 1),
                    "floor_dbfs": None if det.noise_floor_db is None else round(float(det.noise_floor_db), 1),
                    "tonal_db": round(float(det.last_tonal_db), 1),
                    "tonal_thresh_db": round(float(det.tonal_thresh_db), 1),
                    "peak_db": round(float(det.last_peak_db), 1),
                    "peak_thresh_db": round(float(det.peak_thresh_db), 1),
                    "slow_contrast_db": round(float(det.slow_contrast_db), 1),
                    "slow_thresh_db": round(float(det.slow_thresh_db), 1),
                    **{k: inp.get(k) for k in INPUT_KEYS},
                    "frame_busy": int(bool(inp.get("frame_busy"))),
                }
            )
    flips = int(np.count_nonzero(busy[1:] != busy[:-1])) if n > 1 else 0
    runs: list[tuple[bool, int]] = []
    for v in busy:
        if runs and runs[-1][0] == bool(v):
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((bool(v), 1))
    hop_sec = hop / FS
    busy_runs = [r[1] * hop_sec for r in runs if r[0]]
    clear_runs = [r[1] * hop_sec for r in runs if not r[0]]

    def med(v: list[float]) -> float | None:
        return round(float(np.median(v)), 2) if v else None

    lv = det.adaptive_levels() if hasattr(det, "adaptive_levels") else {}
    summary = {
        "duration_sec": round(n * hop_sec, 1),
        "sensitivity": sensitivity,
        "offset_db": float(bs["offset_db"]),
        "busy_share": round(float(busy.mean()) if n else 0.0, 4),
        "flips": flips,
        "busy_stretches": len(busy_runs),
        "busy_stretch_median_sec": med(busy_runs),
        "clear_stretch_median_sec": med(clear_runs),
        "longest_clear_sec": round(max(clear_runs), 2) if clear_runs else None,
        "hot_share_by_branch": {k: round(v / max(1, n), 4) for k, v in sorted(hot_by_branch.items())},
        "final_tonal_thresh_db": round(float(det.tonal_thresh_db), 1),
        "final_peak_thresh_db": round(float(det.peak_thresh_db), 1),
        "final_slow_thresh_db": round(float(det.slow_thresh_db), 1),
        "adapt_ready": bool(lv.get("adapt_ready")),
        "busy_share_per_minute": [
            round(float(busy[j : j + int(60 / hop_sec)].mean()), 3) for j in range(0, n, max(1, int(60 / hop_sec)))
        ],
    }
    return summary, rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ohf-daemon --busy-replay", description=__doc__.splitlines()[0])
    ap.add_argument("wav")
    ap.add_argument("--sensitivity", default="normal", choices=["normal", "low"])
    ap.add_argument("--offset", type=float, default=0.0, help="extra BUSY threshold offset, dB")
    ap.add_argument("--band", default=None, help='band key for per-band memory, e.g. "40m|narrow" (optional)')
    ap.add_argument("--csv", default=None, help="write per-row decision inputs to this CSV")
    ap.add_argument("--every", type=float, default=0.0, help="CSV row spacing in seconds (0 = every hop)")
    a = ap.parse_args(argv)
    if not math.isfinite(a.offset):
        ap.error("--offset must be a finite number")
    x, rate = read_wav(a.wav)
    if not np.all(np.isfinite(x)):
        x = np.nan_to_num(x, nan=0.0, posinf=1.0, neginf=-1.0)
    summary, rows = replay(x, rate, a.sensitivity, a.offset, a.band, a.every)
    if a.csv and rows:
        keys: list[str] = []
        for r in rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    print(f"file {a.wav}: {summary['duration_sec']} s at {rate} Hz, sensitivity {a.sensitivity} "
          f"(offset {summary['offset_db']:+.1f} dB)")
    print(f"BUSY {100 * summary['busy_share']:.1f}% of the time, {summary['flips']} flips, "
          f"{summary['busy_stretches']} busy stretches (median {summary['busy_stretch_median_sec']} s), "
          f"median clear {summary['clear_stretch_median_sec']} s, longest clear {summary['longest_clear_sec']} s")
    print("hot hops by branch: " + (", ".join(f"{k} {100 * v:.1f}%" for k, v in summary["hot_share_by_branch"].items()) or "none"))
    print(f"final thresholds: tonal +{summary['final_tonal_thresh_db']} dB, peak +{summary['final_peak_thresh_db']} dB, "
          f"slow +{summary['final_slow_thresh_db']} dB (learned: {'yes' if summary['adapt_ready'] else 'no'})")
    print("busy % per minute: " + " ".join(f"{100 * v:.0f}" for v in summary["busy_share_per_minute"]))
    if a.csv:
        print(f"wrote {len(rows)} rows to {a.csv}")
    return 0 if math.isfinite(summary["busy_share"]) else 1


if __name__ == "__main__":
    sys.exit(main())
