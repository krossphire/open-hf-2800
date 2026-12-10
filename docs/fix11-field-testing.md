# fix10 / fix11 field testing at K5PO

## Station
- FlexRadio Flex 8600, SmartSDR 4.3.16. RX audio from DAX RX 1 at 48 kHz. CAT through SmartSDR CAT with a managed rigctld (127.0.0.1:4532). USB-DATA (PKTUSB), filter 2000 Hz.
- Antenna for 80/40 m: DX Engineering 8040VA-1 full-size quarter-wave vertical (low angle, not an NVIS antenna). Routing for 30/20/10 m was not confirmed; the same feed is assumed.
- Bella Vista, AR (EM26). Windows 11 PC.
- All the audio work below is receive only. The sweep changed frequency with `rigctl F` and touched no other radio setting. There was no PTT.

## 1. beta.6 evening on-air test, 40 m (Dec 9, 19:57–20:45 CT, 47.5 min)
- 7.088 MHz, 9 transmissions. BUSY read 63.1% of the time in 930 stretches (median 1.03 s busy / 1.02 s clear, longest clear 6.2 s). 4 TX holds were logged.
- The learned baselines were about +17.7/+17.1 dB, but the +3 dB rise cap held the thresholds at 12/11 dB, with the tonal noise median at +10.4 dB. That was the fix10 trigger.
- There is a log only for this test, no audio. The fix10 log replay (conservative) gave 35.0% BUSY in 147 stretches. All the strong real-signal episodes still tripped: 20:01 (+19.8 dB) 3/3, 20:23 2/2, 20:37 2/2, 20:44 (+14 dB) 8/8.

## 2. fix10 morning test, 40 m (Dec 10, from 05:56:45 CT, about 36 min, audio recorded)
- 7.088 MHz, DAX RX audio recorded alongside the session log. A ground truth comes from band power, with a 1.5 s hold.
- Periods: quiet A 05:58–06:06; CW activity 06:06–06:10:30; quiet B 06:11–06:20:25; a neighbour's FT8 06:20:25–06:32:30.
- The neighbour's FT8 ended the planned on-air TX test early. That period became the "real activity" benchmark.

## 3. 10 m night floor (Dec 10, before sunrise, about 06:35–06:54 CT)
- A dead band, recorded as a false-BUSY sanity floor. The DAX level there is about 11 dB above 40 m and flat across the passband. That is most likely SmartSDR AGC/DAX gain on a dead band (unverified). This set was used as a floor check only, not for tuning.

## 4. Receive-only band sweep, fix10 build (Dec 10)
| # | Band | Dial | Start CT | Length | Notes |
|---|---|---|---|---|---|
| 1 | 40 m | 7.088 | 07:09:56 | 3:51 (cut short) | |
| 2 | 80 m | 3.581 | 07:14:02 | 19:00 | pre-sunrise / grey line (sunrise about 07:15) |
| 3 | 40 m | 7.088 | 07:33:27 | 19:00 | weak FT8-like activity |
| 4 | 30 m | 10.133 | 07:52:50 | 19:00 | |
| 5 | 20 m | 14.115 | 08:12:26 | 19:00 | |
| 6 | 10 m | 28.110 | 08:31:54 | 19:00 | |
| 7 | 80 m | 3.581 | 08:51:20 | 19:00 | after sunrise |
| 8 | 40 m | 7.088 | 09:10:47 | 11:12 (cut short) | |

fix10 as logged (first 90 s after each QSY excluded; the figure in brackets includes the relearn period):
| Band | BUSY % | flips/min | floor dBFS | learned tonal/peak thr (defaults 9/8) | wideband thr |
|---|---|---|---|---|---|
| 40 m (07:09) | 41.9 (55.1) | 9.4 | −65.7 | 18.7 / 16.2 | 6.0 |
| 80 m pass 1 | 45.2 (47.8) | 9.0 | −51.6 | 13.9 / 11.8 | 6.0 |
| 40 m (07:33) | 27.5 (33.2) | 7.5 | −65.8 | 18.4 / 15.4 | 6.0 |
| 30 m | 4.2 (11.7) | 1.8 | −66.0 | 18.2 / 14.3 | 6.0 |
| 20 m | 9.7 (15.4) | 2.1 | −74.4 | 19.0 / 15.3 | 6.0 |
| 10 m | 0.3 (7.8) | 0.1 | −55.1 | 19.0 / 14.1 | 6.0 |
| 80 m pass 2 | 33.2 (34.5) | 10.2 | −51.4 | 13.2 / 10.7 | 6.0 |
| 40 m (09:10) | 11.6 (19.6) | 1.9 | −66.5 | 18.0 / 14.6 | 6.0 |

**80 m crash analysis.** Spectrograms (10 ms hop) and a broadband-frame classifier were used.
- Crash frames take up about 20–22% of the time on both passes. On pass 2, 48 of 49 branch-labelled BUSY snapshots were wideband-only; on pass 1 it was 28 of 43.
- With a rolling 30th-percentile floor, power sat over floor + 6 dB for 18.8% / 19.1% of the time on 80 m. The other bands were at 0.0–8.8%.
- The wideband threshold was a fixed 6.0 dB, never learned, and the 1.5 s hold stretched each crash.
- The only real 80 m signal was a ~1250–1750 Hz data signal from 07:19:52 to 07:22:40 on pass 1. It held BUSY as one solid stretch, and that behaviour had to be kept.
- Every QSY reset the learner, so the first 30–60 s after a QSY ran on the fixed 9/8 dB thresholds.
- External `rigctl F` QSYs were not logged.

## 5. Offline replay (all numbers in the before/after table)
- The real `ChannelBusyDetector` code was run hop by hop over the recorded WAVs: fix10 = `9ef256a` vs fix11.
- **Injected signals:** calibrated FT8, a steady tone and keyed CW at +6/+8 dB (excess over neighbour bands) into quiet real 40 m audio, 6 × 12.6 s each.
- **SSB voice:** a synthetic harmonic voice (120 Hz pitch with vibrato, formant emphasis, syllables 80–300 ms with pauses) at +6/+10/+20 dB reads BUSY 100% (a unit test asserts > 90%). A 0.3 s +20 dB data burst is caught 19/19.
- **Level invariance:** the same audio at −20/−10/+10/+20 dB gives identical decisions on every hop. At +12 dB over full scale (clipped) there are no NaN thresholds, no crash, and BUSY still asserts.
- **QSY round trip:** 10 m 300 s → 40 m 300 s → back to 10 m, using the sweep audio.
- **Synthetic 80 m floors:** heavy QRN at night (crashes plus storms), and a dusk floor with +8 dB drift and 20 crashes/s, each with FT8/CW/OFDM at +6/+8 dB.

## 6. Code review
- An independent review of the fix11 diff raised 13 items. These were fixed:
  - a lock on the period counters;
  - a weak signal present at start no longer gets masked as a spur;
  - the crest gate no longer gates SSB voice or short data bursts (sustained-energy exemption, tonal gated only when ≥ 85% of the passband is up);
  - per-band memory now includes the slow statistics and has a 2 h age limit;
  - the starting band is recorded when CAT is late;
  - off-band dials no longer reuse a band's memory;
  - crest/slow state is reset on QSY;
  - live settings reach the detector under the lock;
  - client.toml is saved off the UI thread, and the offset applies on Enter or release instead of per keystroke;
  - offset-aware slow clamp;
  - the status banner waits for the first status frame;
  - WAV input guards.

