# Add opt-in, receiver-only PSKReporter spotting

## Summary

Adds opt-in, receiver-only PSKReporter reception reporting to `ohf-modemd`, `ohf-app`, `ohf-gui`, and `ohf-tui`:

- **`ohf-modemd` (`native/crates/ohf-modemd/src/pskreporter.rs`, `main.rs`):** Pure-Rust UDP IPFIX (RFC 5101) encoder, spot filtering, per-spot mode reporting (`OHF2800` wide / `OHF500` narrow, falling back to `OHF2800` when absent), narrow-mode SNR normalization (`-7.8 dB` via `ohf_l2::engine::NARROW_SNR_OFFSET_DB`), `(base_call, band)` deduplication, cached collector DNS resolution, bounded shutdown (~2 s max wait before detaching a blocked worker), simulated-UDP live-reporting guard, receiver callsign validation, and a background reporter thread wired to `ohf-modemd` CLI flags (`--pskreporter`, `--no-pskreporter`, `--pskreporter-host`, `--pskreporter-port`, `--pskreporter-mode`, `--pskreporter-antenna`, `--pskreporter-rig`, `--pskreporter-include-hdr-only`). The `--pskreporter-include-hdr-only` help text notes that L1 headers use a 16-bit CRC and can occasionally false-decode on noise at low SNR.
- **`ohf-app` (`config.rs`, `supervisor.rs`, `parity.rs`):** Persistent `client.toml` settings (`pskreporter_*`, defaulting to disabled, with `pskreporter_mode` defaulting to empty as an optional override), antenna/rig fallbacks (`pskreporter_antenna` → `qsl_ant`; `pskreporter_rig` → selected managed-`rigctld` radio preset display name → `qsl_rig`), managed-daemon argument passing (skipping live `report.pskreporter.info:4739` reporting when `audio_backend == "udp"` and logging a notice to the shared daemon log buffer), and the new `UiFeature::PskReporterSpotting` parity contract variant. A preset counts only when PTT is managed `rigctld` and the model, path, and baud match. Default model numbers on a VOX config do not fill in a rig name.
- **`ohf-gui` (`ui.rs`) & `ohf-tui` (`app.rs`):** Setup & Calibration opt-in checkbox and optional Antenna/Rig fields in `ohf-gui` (with missing callsign/grid/frequency notices), and matching **PSKReporter Spotting** toggle and **Antenna** / **Rig** fields in `ohf-tui`'s **Setup** tab.
- **Docs & packaging (`docs/16-gui-operator-guide.md`, `docs/08-operator-setup-guide.md`, `packaging/linux/modemd.env.example`):** Operator documentation for GUI, TUI, and headless/systemd monitors.

## Privacy

- **Opt-in (off by default):** `pskreporter_enabled` defaults to `false` in `ClientConfig`, and `--pskreporter` is off by default in `ohf-modemd`.
- **Nothing sent while disabled:** When disabled, `PskReporter::start` returns `None` immediately — no background thread is spawned and no UDP socket is opened.
- **Receiver-only:** The feature never triggers RF transmission. Spots decoded while `tx_active` is true and self-spots (matching the local callsign or `rx_call`, ignoring SSID) are filtered out.
- **Receiver callsign validation:** Invalid callsigns and the placeholder `N0CALL` pause reporting with a log line.
- **Simulated UDP backend guard:** When the backend is `udp`, live reporting to `report.pskreporter.info:4739` is skipped in both the supervisor and `ohf-modemd` with a notice logged; loopback/custom test hosts and other ports (such as `14739`) remain allowed for testing.
- **What is sent and when:** Only when enabled with both a valid non-placeholder callsign and a valid 4- or 6-character Maidenhead grid, `ohf-modemd` sends UDP IPFIX datagrams roughly every 5 minutes (+ up to 60 s jitter) containing:
  - Receiver info: your callsign, Maidenhead grid, decoder software string (`open-hf-2800 <version>`), and optional antenna and rig descriptions.
  - Decoded spots (when heard with a valid RF frequency from CAT or manual dial frequency): sender callsign, RF frequency (Hz), SNR (dB), mode string (`OHF2800` or `OHF500` from `SPOT_RX`, falling back to `OHF2800` when absent, unless overridden by `--pskreporter-mode` / `pskreporter_mode`), sender grid (if present), information source (`1` = automatic), and UTC timestamp (`flowStartSeconds`).

## Protocol

- **Transport & format:** UDP IPFIX (RFC 5101, version `0x000A`) over IPv4 to `report.pskreporter.info:4739` by default, using PSKReporter's IANA Private Enterprise Number `30351` (`0x0000_768F`) and a `1400`-byte datagram ceiling (`MAX_DATAGRAM_BYTES`). Collector DNS is resolved once and cached (and re-resolved on send error), and shutdown (`PskReporter::stop`) is fully bounded (~2 s max wait before logging a notice and detaching a worker still blocked in slow DNS or send).
- **Mode & SNR:**
  - Spots are reported with their own mode from `SPOT_RX`: `OHF2800` (wide) or `OHF500` (narrow), falling back to `OHF2800` (`DEFAULT_MODE`) when absent. `--pskreporter-mode` / `pskreporter_mode` is an optional override only.
  - Narrow-mode (`OHF500`) spot SNR is reduced by `ohf_l2::engine::NARROW_SNR_OFFSET_DB` (`7.8 dB`) before rounding/clamping to `i8`, referencing ~2500 Hz.
- **Template IDs:**
  - `RECEIVER_TEMPLATE_ID = 0x9A92` (Options Template Set, Set ID `0x0003`, 5 fields, 1 scope field):
    - `receiverCallsign` (`0x8002`, 30351.2, variable-length string)
    - `receiverLocator` (`0x8004`, 30351.4, variable-length string)
    - `decoderSoftware` (`0x8008`, 30351.8, variable-length string)
    - `antennaInformation` (`0x8009`, 30351.9, variable-length string)
    - `rigInformation` (`0x800D`, 30351.13, variable-length string)
  - `SENDER_TEMPLATE_ID = 0x9A93` (Template Set, Set ID `0x0002`, 7 fields):
    - `senderCallsign` (`0x8001`, 30351.1, variable-length string)
    - `frequency` (`0x8005`, 30351.5, 5-byte unsigned integer, Hz)
    - `sNR` (`0x8006`, 30351.6, 1-byte signed integer, dB)
    - `mode` (`0x800A`, 30351.10, variable-length string)
    - `senderLocator` (`0x8003`, 30351.3, variable-length string)
    - `informationSource` (`0x800B`, 30351.11, 1-byte integer, `0x01` automatic)
    - `flowStartSeconds` (`0x0096`, IANA IE 150, 4-byte `uint32` Unix epoch seconds)
- **Template schedule:** Both templates are included in the first `3` datagrams (`INITIAL_TEMPLATE_PACKETS = 3`) and at least once per hour thereafter (`TEMPLATE_REFRESH_INTERVAL = 3600 s`).
- **Timing:** Flushes every `300 s` (`SEND_INTERVAL_BASE`) plus `0..=60 s` (`SEND_JITTER_MAX_SECS`) of random jitter.
- **Deduplication:** Keyed by `(base_call, band)`:
  - Minimum interval between reports: `300 s` (5 minutes, `DEDUPE_MIN_INTERVAL`).
  - Re-report interval when frequency and mode are unchanged: `3600 s` (1 hour, `DEDUPE_UNCHANGED_INTERVAL`).
  - Earlier re-report (after the 5-minute minimum) if the mode changes or the frequency shifts by `>= 500 Hz` (`DEDUPE_FREQ_CHANGE_HZ = 500`).
  - Within a pending batch, the highest-SNR spot for a given `(base_call, band)` is kept (preserving a known sender grid if the higher-SNR spot omits it).

## Credits

WSJT-X was consulted only as a reference for the PSKReporter IPFIX protocol; no WSJT-X code is included (WSJT-X is GPL-3 licensed).

## Field test

On 2026-12-15 a datagram from receiver **K5PO / EM26vl** sent to test port **14739** was parsed cleanly by pskreporter.info's packet analysis (`psk-analysis`): both templates OK, 0 spots. The live map did not list the station as a monitor because, as Jason (NT7S) explained, port `14739` is PSKReporter's diagnostic parser (`psk-analysis`) and intentionally never writes to the live map database.

## Resolved questions

1. **Monitor listing on port 14739 (resolved):** Port `14739` is PSKReporter's diagnostic parser (`psk-analysis`) and intentionally does not write to the live map database, which explains why the 2026-12-15 test did not appear on the live map despite both templates parsing cleanly.
2. **Mode string (resolved):** Spots now report their own mode from `SPOT_RX` (`OHF2800` for wide, `OHF500` for narrow, falling back to `OHF2800` when absent); `--pskreporter-mode` / `pskreporter_mode` is an optional override only.
3. **SNR reference bandwidth (resolved):** `OHF500` spot SNR is reduced by `ohf_l2::engine::NARROW_SNR_OFFSET_DB` (`7.8 dB`) before rounding/clamping so narrow-mode reports reference ~2500 Hz.

## How to test

1. **Unit tests (offline, zero network I/O):**
   ```bash
   cargo test --workspace
   ```
2. **Enable in GUI or TUI Setup:**
   - **GUI:** Open **Setup & Calibration**, set your callsign, Maidenhead grid, and CAT (or a manual dial frequency), check **Report stations I decode to PSKReporter (and show this station as a monitor)**, and click **Save & Start / Restart Modem**.
   - **TUI:** Open the **Setup** tab, toggle **PSKReporter Spotting (Enter=toggle)**, optionally set **PSKReporter Antenna** / **PSKReporter Rig**, and save/restart.
3. **Inspect packets against a local UDP listener or the PSKReporter diagnostic port:** Launch `ohf-modemd` with `--pskreporter --pskreporter-host 127.0.0.1 --pskreporter-port <local_port>` (for a local UDP listener) or `--pskreporter --pskreporter-port 14739` (PSKReporter's diagnostic `psk-analysis` port).
4. **Check daemon logs:** Open the **Daemon Log** drawer via the **`Logs`** toggle. The lines below are written to `ohf-modemd` stderr, so the drawer prefixes them with `[stderr]`. They are not copied into the JSONL session log. A terminal launch shows the same text on stderr (and systemd monitors show them in `journalctl -u ohf-modemd -f`):
   - `[ohf-modemd] PSKReporter: started <CALL>/<GRID> -> <host>:<port> (mode <mode>, rig <rig>)` (`<mode>` is `per-spot` unless `--pskreporter-mode` is set; unset callsign/grid show `(unset)`, unset rig shows `(none)`)
   - `[ohf-modemd] PSKReporter: sent N spot(s) to <host>:<port> (receiver-only)` when N is 0, and without ` (receiver-only)` when N is greater than 0.
   - If the receiver callsign is `N0CALL` or invalid: `[ohf-modemd] PSKReporter enabled (<host>:<port> (<mode>)) but paused: receiver callsign "<CALL>" is not a valid station callsign.`
   - If `--backend udp` targets `report.pskreporter.info:4739`: `[ohf-modemd] PSKReporter: skipped because --backend udp is a simulated link; live reporting to report.pskreporter.info is disabled (use a loopback or custom test host to test)` (when launched via the supervisor, the supervisor also logs `[supervisor] PSKReporter: live reporting skipped on simulated UDP backend; use a loopback/custom host to test` into the shared daemon log buffer shown in the GUI Logs drawer and TUI).
5. **Confirm disabled behavior:** Uncheck the option (or omit `--pskreporter`), restart the daemon, and confirm no PSKReporter startup line appears and no UDP packets are sent.
