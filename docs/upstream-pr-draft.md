# Add opt-in, receiver-only PSKReporter spotting

## Summary

Adds opt-in, receiver-only PSKReporter reception reporting to `ohf-modemd`, `ohf-app`, and `ohf-gui`:

- **`ohf-modemd` (`native/crates/ohf-modemd/src/pskreporter.rs`, `main.rs`):** Pure-Rust UDP IPFIX (RFC 5101) encoder, spot filtering, `(base_call, band)` deduplication, and a background reporter thread wired to `ohf-modemd` CLI flags (`--pskreporter`, `--no-pskreporter`, `--pskreporter-host`, `--pskreporter-port`, `--pskreporter-mode`, `--pskreporter-antenna`, `--pskreporter-rig`, `--pskreporter-include-hdr-only`).
- **`ohf-app` (`config.rs`, `supervisor.rs`):** Persistent `client.toml` settings (`pskreporter_*`, defaulting to disabled) with antenna/rig fallbacks (`pskreporter_antenna` → `qsl_ant`; `pskreporter_rig` → selected managed-`rigctld` radio preset display name → `qsl_rig`) and managed-daemon argument passing. A preset counts only when PTT is managed `rigctld` and the model, path, and baud match. Default model numbers on a VOX config do not fill in a rig name.
- **`ohf-gui` (`ui.rs`) & docs (`docs/16-gui-operator-guide.md`):** Setup & Calibration opt-in checkbox, optional Antenna/Rig fields, missing callsign/grid/frequency notices, and operator documentation.

## Privacy

- **Opt-in (off by default):** `pskreporter_enabled` defaults to `false` in `ClientConfig`, and `--pskreporter` is off by default in `ohf-modemd`.
- **Nothing sent while disabled:** When disabled, `PskReporter::start` returns `None` immediately — no background thread is spawned and no UDP socket is opened.
- **Receiver-only:** The feature never triggers RF transmission. Spots decoded while `tx_active` is true and self-spots (matching the local callsign or `rx_call`, ignoring SSID) are filtered out.
- **What is sent and when:** Only when enabled with both a valid callsign and a valid 4- or 6-character Maidenhead grid, `ohf-modemd` sends UDP IPFIX datagrams roughly every 5 minutes (+ up to 60 s jitter) containing:
  - Receiver info: your callsign, Maidenhead grid, decoder software string (`open-hf-2800 <version>`), and optional antenna and rig descriptions.
  - Decoded spots (when heard with a valid RF frequency from CAT or manual dial frequency): sender callsign, RF frequency (Hz), SNR (dB), mode string, sender grid (if present), information source (`1` = automatic), and UTC timestamp (`flowStartSeconds`).

## Protocol

- **Transport & format:** UDP IPFIX (RFC 5101, version `0x000A`) over IPv4 to `report.pskreporter.info:4739` by default, using PSKReporter's IANA Private Enterprise Number `30351` (`0x0000_768F`) and a `1400`-byte datagram ceiling (`MAX_DATAGRAM_BYTES`).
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

On 2026-12-15 a datagram from receiver **K5PO / EM26vl** sent to test port **14739** was parsed cleanly by pskreporter.info's packet analysis (`psk-analysis`): both templates OK, 0 spots. The live map did not list the station as a monitor. The likely reason is that the datagram carried 0 spots. That live-map behavior is unverified.

## Open questions

1. **Monitor listing with zero spots:** Whether a receiver-only datagram is enough for the live map to list the station as a monitor. Unverified; the 2026-12-15 test did not appear.
2. **Mode string:** Whether the collector accepts and displays `HF2800` (the default, configurable via `--pskreporter-mode`).
3. **SNR reference bandwidth:** The reporter forwards the decoder's SNR as a signed byte. How that figure relates to a 2500 Hz reference, and whether narrow-mode reports need an offset, is not settled.

## How to test

1. **Unit tests (offline, zero network I/O):**
   ```bash
   cargo test --workspace
   ```
2. **Enable in GUI Setup:** Open **Setup & Calibration**, set your callsign, Maidenhead grid, and CAT (or a manual dial frequency), check **Report stations I decode to PSKReporter (and show this station as a monitor)**, and click **Save & Start / Restart Modem**.
3. **Inspect packets against a local UDP listener or the PSKReporter test port:** Launch `ohf-modemd` with `--pskreporter --pskreporter-host 127.0.0.1 --pskreporter-port <local_port>` (for a local UDP listener) or `--pskreporter --pskreporter-port 14739` (PSKReporter's test collector).
4. **Check daemon logs:** Open the **Daemon Log** drawer via the **`Logs`** toggle. The lines are on `ohf-modemd` stderr, so the drawer prefixes them with `[stderr]`. They are not copied into the JSONL session log. A terminal launch shows the same text on stderr:
   - `[ohf-modemd] PSKReporter: started <CALL>/<GRID> -> <host>:<port> (mode <mode>, rig <rig>)`
   - `[ohf-modemd] PSKReporter: sent N spot(s) to <host>:<port> (receiver-only)` when N is 0, and without the parenthetical when N is greater than 0.
5. **Confirm disabled behavior:** Uncheck the option (or omit `--pskreporter`), restart the daemon, and confirm no PSKReporter startup line appears and no UDP packets are sent.
