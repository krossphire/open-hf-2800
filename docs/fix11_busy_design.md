# fix11 BUSY detector redesign (open-hf-2800, K5PO Flex 8600 DAX)

Data used: beta.6 evening 40 m log (63.1% BUSY, 930 stretches; log only, no audio), this morning's 40 m quiet and
FT8/CW periods with a band-power ground truth, the 10 m night floor, and the receive-only band sweep
(bandsweep/analysis.md): 80 m pass 1 (07:14, grey line, one real digital signal) and pass 2 (08:51, static only),
40/30/20/10 m, plus calibrated injections into real 40 m audio and synthetic 80 m QRN floors. Every number below is
the real detector code (fix10 = 9ef256a, fix11 = branch head) replayed hop by hop over the audio.

## What the sweep showed
1. 80 m false BUSY is static: crash frames ~20–22% of the time, 48 of 49 branch-labelled BUSY snapshots
   wideband-only. The wideband threshold was a fixed floor + 6 dB, and each crash was stretched by the 1.5 s hold.
2. The real 80 m digital signal held BUSY solidly. That has to stay.
3. Each QSY reset the learner, and (found in replay) the 35 s floor history carried over from the old band:
   40 → 10 m read wideband BUSY for ~30 s (99.9% in the first minute), 10 → 40 m was nearly deaf as long.
4. External rigctl QSYs were not logged.
5. Quiet bands learn tonal/peak thresholds of 18–19 dB (the cap). A +6–8 dB signal can be missed.

## What changed and why
1. **Impulse-robust wideband.** Crest = p95/p20 of 5 ms block energies over 0.5 s (receiver noise, FT8, OFDM,
   a carrier: 4–5 dB; 80 m crashes: 10–14 dB). With crest ≥ 8 dB the wideband vote is dropped, and the tonal/peak
   vote too when ≥ 85% of the passband is up (a crash's flat spectrum). Exemption: if every 5 ms block of the last
   50 ms is ≥ 6 dB over the window's p20 the energy is sustained (an SSB syllable, a data burst, a signal onset), and it
   is never treated as static. Neon's review caught that the first version gated SSB voice and short bursts; with
   the exemption and the 85% rule, harmonic SSB voice at +6/+10/+20 dB reads BUSY 100% (it was 42% at +10 dB before
   the fix), and 0.3 s +20 dB bursts are caught 19/19.
   I tried a learned (median + k·MAD) wideband threshold and a median-of-hops total. Neither beat the crest gate on 80 m,
   because the crashes sit far above any noise quantile. So the wideband *threshold* stays 6 dB, and the time structure does the work.
2. **Limited hold on wideband-only triggers.** A BUSY stretch carried only by impulsive wideband hops releases 0.4 s
   after the last hot hop, not 1.5 s. Any tonal/peak/slow/evidence hop, or a sustained or low-crest wideband hop, in
   the stretch or the vote window before it restores the full 1.5 s.
3. **Two-way guardrail.** Lower: learned tonal/peak thresholds are never below the fixed defaults (9/8 dB + offset).
   Upper: the tonal/peak cap is unchanged (≤ 19 dB on quiet bands, because Andrew's lumpy DAX floor really has
   p99 ≈ 18.9 dB there; lowering it gives 6% false BUSY on 10 m). The weak-signal side is covered by a new
   **slow per-frequency contrast branch**: ~16 Hz bins, 0.3 s average, contrast against the higher one-sided
   neighbour median, threshold = median + 7·MAD of noise-only hops (Andrew's self-optimising model), clamped 5–14 dB
   (+ offset), with spur/birdie exclusion, an impulse freeze and 5-hop confirmation. On real 40 m audio it takes
   injected CW +8 dB from 57.7% to 65.0% and dusk-drift FT8 +6 dB from 19.7% to 59.7%.
4. **Learned state kept through lapses.** Once learned, the thresholds keep refitting from the stored statistics when
   the learning-spread test lapses (fix10 fell back to 9/8 dB inside the noise). That alone cut 40 m CW-activity
   false BUSY from 40% to 3–6%.
5. **Per-band memory.** On a QSY the learned tonal/peak/slow statistics are parked under the band key (e.g.
   "40m|narrow") and restored when you come back (max 12 bands, 2 h max age; off-band keys are not stored).
   On a band change the floor history restarts. Result: QSY back to 10 m, first minute 99.9% → 2.8% BUSY.
6. **QSY logging from any source.** `dial_changed` event (old/new freq, old/new band, reason qsy/mode) for GUI,
   CAT poll and external rigctl alike. The starting band is recorded even if CAT had no dial on the first tick.
7. **Decision logging.** busy_snapshot carries `inputs` (signed margin of every branch: tonal, peak, wideband, slow,
   slow-confirm, crest, impulsive_static, evidence), `assert_inputs` (the hop that asserted BUSY) and
   `release_inputs` (the last hot hop before it cleared). The 30 s periodic snapshot adds `period`: unbiased busy
   share, flips and hot share per branch since the last one. The Logs line shows slow/crest/band and "tripped by".
8. **Offline replay.** `ohf-daemon --busy-replay file.wav [--sensitivity low] [--offset N] [--csv out.csv --every 0.5]`.
9. **Live-apply** of BUSY sensitivity, extra offset and TX expire from Setup (API, saved to client.toml, logged as
   `busy_settings_changed` / `tx_expire_changed`). The startup event has `busy_sensitivity` and `busy_threshold_offset_db`.
   If the running modem didn't take a value, Setup shows it as "not applied".
10. **80 m preset 3.581 MHz** + an 80 m QSY button. regulatory.py was left alone: 3.585–3.600 is the §97.221(b)
   automatic-control segment, and 3.5–3.6 is CW/RTTY/data.

## Before / after (one table, all datasets)
| Dataset (real DAX audio unless marked) | Metric | fix10 | fix11 |
|---|---|---|---|
| 40 m quiet A (05:58–06:06 CT) | false BUSY | 0.67% | 0.67% |
| 40 m quiet B (06:11–06:20 CT) | false BUSY | 0.29% | 0.29% |
| 40 m CW activity | false BUSY / detect | 40.2% / 95.7% | **5.8%** / 93.4% |
| 40 m neighbour FT8 | false BUSY / detect | 13.1% / 97.5% | **7.8%** / 96.5% |
| 40 m + injected FT8 +6 dB | detect (onset) | 54.1% (1.97 s) | **56.1%** (1.87 s) |
| 40 m + injected FT8 +8 dB | detect (onset) | 87.8% (1.49 s) | **89.3%** (1.36 s) |
| 40 m + injected tone +6 dB | detect | 70.7% | **72.4%** |
| 40 m + injected CW +8 dB | detect (onset) | 57.7% (3.88 s) | **65.0%** (3.16 s) |
| 40 m sweep 07:33 (weak FT8 activity) | BUSY | 31.2% | 31.3% |
| 40 m sweep 09:10, after 90 s | BUSY | 11.8% | 11.9% |
| 30 m sweep 07:52 | BUSY | 9.7% | 9.7% |
| 20 m sweep 08:12, after 90 s | BUSY | 9.7% | 9.2% |
| 10 m sweep 08:31, after 90 s | BUSY | 0.44% | 0.44% |
| 10 m night floor (sanity floor) | false BUSY | 0.61% | 0.61% |
| **80 m pass 1** 07:14 (night/grey line), static | false BUSY (flips) | 35.4% (166) | **18.4% (75)** |
| 80 m pass 1, excluding Gaussian +10 dB noise bursts | false BUSY | 28.4% | **9.9%** |
| 80 m pass 1, Gaussian noise bursts (93 s) | BUSY | 95.1% | 89.9% |
| 80 m pass 1, real digital signal 07:19:52–07:22:40 | detect | 99.8% | 99.4% |
| 80 m pass 1, first 150 s (= live 13:14–13:16Z) | BUSY (flips) | 46.4% (35) | **38.2% (29)** |
| **80 m pass 2** 08:51 (post-sunrise, no signal at all) | false BUSY (flips) | 33.5% (198) | **23.0% (122)** |
| 80 m pass 2, excluding Gaussian noise bursts | false BUSY | 23.1% | **10.9%** |
| QSY 10 m → 40 m → back to 10 m, first 60 s | BUSY | 99.9% | **2.8%** |
| same, 60–300 s after the return | BUSY | 11.6% | **0.0%** |
| Synthetic quiet white floor | false / FT8+6 / CW+8 / OFDM+8 | 0 / 100 / 97.2 / 100% | 0 / 100 / 97.6 / 100% |
| Synthetic heavy-QRN 80 m night | false BUSY | 9.5% | **0.55%** (signals all 100%) |
| Synthetic 80 m dusk drift +8 dB | FT8+6 / FT8+8 / CW+8 / OFDM+8 | 19.7 / 69.7 / 49.0 / 99.8% | **59.7 / 74.5 / 81.3** / 99.1% |
| Level ±10 / ±20 dB | hops that differ | 0% | 0% |
| Clipped +12 dB over full scale | BUSY / non-finite | 42.3% / 0 | 34.6% / 0 |

Reading it: quiet bands are unchanged (10 m is the sanity floor, not a tuning target). Every false-BUSY number is
equal or lower. Weak-signal detection is up on every injection. The small detection dips (40 m CW activity −2.3,
neighbour FT8 −1.0, the 80 m signal −0.4 points) are at the tails of real activity, where fix10's extra false BUSY
was also counting as "detect". 40 m flips go up (33 → 46, 55 → 74) because false BUSY no longer bridges the gaps.

## Known limits
- 80 m Gaussian-like noise bursts (+10 dB for 10–20 s, crest 4–6 dB) still read BUSY (90%). By level and time
  structure they look like a wideband data signal, so BUSY is the conservative answer.
- Syllabic *flat* noise (whisper-like, no pitch harmonics) at +10 dB is gated as static. Real SSB voice has
  harmonics and is caught. Watch for this on air.
- A wideband-only signal onset can be delayed up to ~0.4 s while the crest window fills, unless it is sustained 50 ms.
- On a fresh band the floor learns from the first hops. A signal already on frequency at QSY time is partly learned as floor
  (as at startup).
- The 10 m floor is ~11 dB above 40 m and flat. That is most likely SmartSDR AGC/DAX gain on a dead band, unverified.
