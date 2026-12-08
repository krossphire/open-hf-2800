# open-hf-2800 for Windows (x64)

This guide covers installing and running the standalone Windows 10/11 (64-bit) build of **`open-hf-2800`** — no Python, Rust, or Visual C++ toolchain required.

`open-hf-2800` is created by **Jason Milldrum (NT7S)** under the MIT License ([NT7S/open-hf-2800](https://github.com/NT7S/open-hf-2800)). This Windows package bundles:

- **`ohf-gui.exe`** — the native desktop operator interface (live GPU waterfall, constellation, Chat & Files, 4-Slot Rapid QSO, Winlink/Pat bridge, and Setup Wizard)
- **`ohf-daemon.exe`** — the bundled modem daemon (launched and supervised automatically by `ohf-gui.exe`)
- **`hamlib\rigctld.exe` & `hamlib\rigctl.exe`** — official [Hamlib](https://hamlib.github.io/) 4.7.2 CAT/PTT utilities so you can key 250+ transceivers without a separate Hamlib install (see [Licenses & Credits](#licenses--credits) below)

---

## 1. Download & Install

Download the latest release from the **[Releases page](https://github.com/krossphire/open-hf-2800/releases)**. Two Windows x64 packages are provided:

| Package | File Name | Best For |
| :--- | :--- | :--- |
| **Per-User Installer** *(Recommended)* | `open-hf-2800-<version>-windows-x64-setup.exe` | Most operators. Installs into `%LOCALAPPDATA%\Programs\open-hf-2800` with **no Administrator rights required**, adds Start Menu shortcuts, and registers a standard Windows uninstaller. |
| **Portable ZIP** | `open-hf-2800-<version>-windows-x64-portable.zip` | Field laptops, USB sticks, or operators who prefer no installer. Extract anywhere and run `ohf-gui.exe`. |

### Windows SmartScreen Warning (Unsigned Open-Source Build)

These community builds are **not Authenticode code-signed**, so Windows Defender SmartScreen will usually display **"Windows protected your PC"** the first time you run the installer or `ohf-gui.exe`:

1. Click **More info** in the SmartScreen dialog.
2. Verify the filename matches the release you downloaded (and optionally verify its SHA-256 hash against `SHA256SUMS-windows-x64.txt` in PowerShell: `Get-FileHash .\open-hf-2800-*.exe -Algorithm SHA256`).
3. Click **Run anyway**.

---

## 2. Prepare Your Transceiver

Before launching the modem, configure your transceiver for clean linear SSB data audio:

1. **Mode:** `USB-DATA` (`DATA-U` / `DIGU`) on **all HF bands** (including 80 m and 40 m).
2. **Filter width:** `2.8 – 3.0 kHz` (e.g., Icom `FIL1` 3.0 kHz, TX bandwidth `100–2900 Hz` or `200–2800 Hz`). Narrower `2.4 kHz` filters work up to `G4`/`G5`, while `G6`/`G7` use the full 2.8 kHz passband.
3. **Turn OFF all rig DSP/processing:** Noise Blanker (**NB**), Noise Reduction (**NR / DNR**), Speech Processor / Compressor (**COMP**), Auto-Notch (**ANF**), and set **TX EQ** flat.
4. **RX AGC:** `AGC-SLOW` (or `AGC-MID`). Avoid `AGC-FAST`.
5. **Rig Time-Out Timer (TOT):** Enable your transceiver's built-in TOT (e.g., 3 minutes) as an independent hardware backstop in addition to the modem's built-in 15-second software PTT watchdog.

---

## 3. First-Run Setup in `ohf-gui`

Launch **open-hf-2800** from the Start Menu (or double-click `ohf-gui.exe` in the portable folder). On first launch, the **Setup** tab opens automatically.

### Step 1 — Station Identity & Daemon Mode
- Enter your **Callsign** (with optional `-SSID`) and optional 4- or 6-character **Maidenhead Grid**.
- Leave **Daemon Connection Mode** on **Managed Local (Auto-Start)** and leave **Daemon Binary Override** blank — `ohf-gui.exe` automatically finds and runs the bundled `ohf-daemon.exe` right next to it.

### Step 2 — Selecting RX & TX Audio Devices (Sound Card / USB Codec)

Click **Refresh Devices**, then select your radio's audio input and output from **Pick input...** and **Pick output...** (or type a unique substring of the device name so Windows USB re-indexing won't shift your selection):

- **Built-in transceiver USB codecs** *(Icom IC-7300 / IC-705 / IC-7610, Yaesu FT-710 / FT-DX10 / FT-991A, Kenwood TS-590SG, etc.)*
  - Look for entries such as `Microphone (USB Audio CODEC)` for **RX Audio Input** and `Speakers (USB Audio CODEC)` for **TX Audio Output** (or type `USB Audio CODEC`).
- **External USB sound-card interfaces** *(SignaLink USB, Digirig Mobile, Yaesu SCU-17, RigBlaster)*
  - Pick the interface's USB audio device (e.g., `USB Audio CODEC` for SignaLink, `USB PnP Sound Device` for Digirig) — not your PC's built-in speakers or webcam microphone.
- **Software-defined radio virtual audio** *(FlexRadio SmartSDR DAX, Thetis / VAC, SparkSDR)*
  - For FlexRadio SmartSDR, enable **DAX** on your slice (for example, DAX Channel 1), then pick `DAX Audio RX 1` as **RX Audio Input** and `DAX Audio TX` as **TX Audio Output**.

> **Windows Sound Settings Tip:** Open **Settings → System → Sound → All sound devices**, select your radio's input and output devices, and turn **Audio enhancements** **Off** so Windows does not apply noise suppression or AGC to HF signals.

### Step 3 — Setting Up CAT & PTT

`open-hf-2800` supports all five upstream PTT methods. Pick the one that fits your station in the **PTT Driver** dropdown:

#### Option A — Hamlib `rigctld` (Bundled — 250+ Transceivers)

`rigctld.exe` is bundled in the `hamlib\` folder inside your install directory. It provides both PTT keying and live dial-frequency readout, and allows multiple ham apps to share CAT cleanly.

1. Open **Start Menu → open-hf-2800 → open-hf-2800 Command Prompt (CLI & Hamlib)** (or open PowerShell in your portable folder and prefix commands with `.\hamlib\`).
2. Find your rig's Hamlib model number:
   ```cmd
   rigctld -l | findstr /i "7300"
   ```
   *(Replace `7300` with your radio model, such as `FT-710`, `TS-590`, `Flex`, or `K3`.)*
3. Start `rigctld` for your radio and leave that window open while operating:
   - **Serial / USB CAT transceiver example** (replace `<MODEL>`, `COM3`, and `19200` with your rig's values):
     ```cmd
     rigctld -m <MODEL> -r COM3 -s 19200 -t 4532
     ```
     *(Example for an Icom IC-7300 on COM3 at 19200 baud: `rigctld -m 3073 -r COM3 -s 19200 -t 4532`.)*
   - **Worked example — FlexRadio SmartSDR (DAX + CAT):**
     In **SmartSDR CAT**, note your slice's TCP CAT port (commonly `60000` or your configured port). Start Hamlib using model `2036` (FlexRadio 6xxx/8xxx SmartSDR):
     ```cmd
     rigctld -m 2036 -r 127.0.0.1:60000 -t 4534
     ```
     In `ohf-gui`, select **PTT Driver → Hamlib rigctld**, set Host `127.0.0.1` and Port `4534` (or `4532` if you used `-t 4532`), and select your SmartSDR `DAX Audio RX` / `DAX Audio TX` devices in Step 2.
4. In `ohf-gui`, choose **Hamlib rigctld** and enter the matching host (`127.0.0.1`) and port (default `4532`).

*(Already running `rigctld` via WSJT-X, JTDX, or another logger? Just point `ohf-gui` to its host and port — no need to start a second copy.)*

#### Option B — FLRIG (XML-RPC)
- Start **flrig** as usual (default XML-RPC port `12345`).
- In `ohf-gui`, select **FLRIG (XML-RPC)** with host `127.0.0.1` and port `12345`. Gives both PTT and live dial frequency while sharing CAT cleanly with other digital apps.

#### Option C — Direct Icom CI-V Serial
- Select **Icom CI-V Serial**, pick the radio's COM port from **Detected...**, set baud rate (commonly `19200`), and enter the hex CI-V address (e.g., `0x94` for IC-7300, `0xA4` for IC-705, `0x98` for IC-7610).
- **Important:** Turn **USB SEND** and **USB Keying** **OFF** in your Icom's connector settings so opening the COM port never keys TX unintentionally.

#### Option D — Serial RTS or DTR
- For Digirig, SCU-17, or dedicated serial PTT interfaces, select **Serial RTS** or **Serial DTR** and pick the interface COM port from **Detected...**.

#### Option E — VOX / SignaLink
- Select **VOX / SignaLink** for audio-triggered PTT interfaces such as SignaLink USB. Because VOX has no CAT connection, enter or select your dial frequency in the Top HUD for spot/ADIF logging.

---

## 4. Audio Levels & Zero-ALC Calibration

Clean linear audio is essential for high-order APSK gears (`G5`–`G7`) and keeping your transmitted signal inside the 2.8 kHz passband:

1. Click **Save & Start / Restart Modem** in the Setup tab. The top status pill should turn green (`LOCAL`) and the waterfall should start scrolling.
2. **RX level:** Check the waterfall and bottom **Logs** drawer (`RX Audio Check`). Adjust your radio's USB AF / DAX RX level so band noise sits comfortably above silence without clipping.
3. **Windows TX playback volume:** Keep Windows' playback volume slider for your radio's USB audio device near **100%**. Many USB audio codecs (such as the PCM2901 in common transceivers) implement low OS volume as digital attenuation inside the chip, raising the noise floor.
4. **Calibrate TX drive into a dummy load:**
   - Start with **Digital TX Gain** at **`0.50`** in `ohf-gui`.
   - Click **Test PTT (0.5 s)** to confirm clean key-up and release.
   - Click **Send G4 Calibration Burst** while watching your transceiver's ALC meter.
   - Adjust your **radio's USB MOD / DAX TX / RF POWER** control so ALC stays at **zero or barely tickling the first bar**. Only trim **Digital TX Gain** in `ohf-gui` if the radio's own input gain cannot be lowered enough.

See **[docs/16-gui-operator-guide.md](docs/16-gui-operator-guide.md)** for the full GUI tour (Chat, Resumable Files, 4-Slot Rapid QSO, Winlink/Pat bridge, and `tx_check` EVM verification).

---

## 5. On-Air Licensing & Regulatory Note

As the control operator, you are responsible for ensuring your transmissions comply with the amateur radio regulations of your licensing administration — including permitted frequency subbands, station identification, power limits, and bandwidth / data-emission rules (for example, in the United States, FCC Part 97 rules such as 47 CFR § 97.307(f)(3) for 2.8 kHz data bandwidth, § 97.221 for 500 Hz automatic control subbands, and § 97.119 for station identification).

This guide is operational documentation, not legal advice. Always listen before transmitting, verify clean transmitter linearity into a dummy load before going on the air, and review [docs/01-regulatory-envelope.md](docs/01-regulatory-envelope.md) and [docs/14-part97-spectrum-compliance.md](docs/14-part97-spectrum-compliance.md) for the modem's measured RF characteristics.

---

## 6. Where Config, Data, Logs, and ADIF Live

`open-hf-2800` stores user files in standard per-user Windows AppData folders (separate from the program directory, so upgrades preserve your settings and logs):

| What | Default Windows Path |
| :--- | :--- |
| **Configuration (`client.toml`)** | `%APPDATA%\open-hf-2800\open-hf-2800\config\` |
| **Received files (Inbox)** | `%LOCALAPPDATA%\open-hf-2800\open-hf-2800\data\inbox\` |
| **Session JSONL logs & failed WAVs** | `%LOCALAPPDATA%\open-hf-2800\open-hf-2800\data\logs\` |
| **ADIF QSO log** | `%LOCALAPPDATA%\open-hf-2800\open-hf-2800\data\ohf_qso_log.adi` |
| **Exported diagnostics bundles** | `%LOCALAPPDATA%\open-hf-2800\open-hf-2800\data\reports\` |

*Tip:* Press **Win+R**, paste `%LOCALAPPDATA%\open-hf-2800\open-hf-2800\data` (or `%APPDATA%\open-hf-2800\open-hf-2800\config`), and press Enter to open the folder directly in File Explorer.

If you launch with a named rig profile (`ohf-gui.exe --profile rig2`), it uses `client_rig2.toml`, `inbox_rig2\`, and `logs_rig2\`.

---

## 7. Uninstall

- **Installed via Setup `.exe`:** Open **Windows Settings → Apps → Installed apps**, search for **open-hf-2800**, and click **Uninstall** (or use **Start Menu → open-hf-2800 → Uninstall open-hf-2800**).
  - Uninstalling removes the application files and Start Menu shortcuts, and **leaves your personal config, inbox, logs, and ADIF log intact** in `%APPDATA%\open-hf-2800` and `%LOCALAPPDATA%\open-hf-2800`. Delete those folders manually if you want a complete wipe.
- **Portable `.zip`:** Simply delete the extracted `open-hf-2800-*` folder (and optionally the AppData folders above).

---

## 8. Troubleshooting

- **RX audio is silent even though the right device is selected:**
  - Open **Windows Settings → Privacy & security → Microphone** and verify both **Microphone access** and **Let desktop apps access your microphone** are turned **On**. Windows treats radio USB audio inputs as microphones and silently mutes them if this is off.
- **Audio stops working after plugging/unplugging USB devices:**
  - Numeric PortAudio device indices can shift when USB hardware changes. Instead of a number like `6`, enter a unique substring of the device name (for example `USB Audio CODEC` or `DAX Audio RX 1`) in the Setup tab.
- **`Access Denied` on `COMx`:**
  - Only one Windows application can open a serial COM port at a time. Close any other program using that port, or use **FLRIG** or **Hamlib `rigctld`** so multiple programs can share CAT/PTT.
- **SmartScreen or antivirus blocks `ohf-daemon.exe` or `ohf-gui.exe`:**
  - Unsigned PyInstaller bundles can occasionally trigger heuristic warnings. Confirm the file's SHA-256 matches `SHA256SUMS-windows-x64.txt` from the GitHub Release; if needed, add an exclusion for `%LOCALAPPDATA%\Programs\open-hf-2800` in Windows Security.
- **`ohf-daemon.exe` is still in Task Manager after the window closes:**
  - Closing `ohf-gui` closes the modem's control pipe. The bundled daemon treats that as "unkey and exit." If a copy is still listed, end that task. A transmission already in progress is also forced off by the 15-second PTT watchdog while the daemon process is still alive. `ohf-gui` does not start `rigctld`; a Hamlib window you opened yourself keeps running until you close it.
- **Testing audio devices or Hamlib from the command line:**
  - Open **Start Menu → open-hf-2800 → open-hf-2800 Command Prompt (CLI & Hamlib)** and run:
    ```cmd
    ohf-daemon --list-audio
    rigctld --version
    ```
- **GUI fails to start over Remote Desktop or on older GPUs:**
  - `ohf-gui` renders its waterfall with `wgpu` (DirectX 12 / Vulkan). Make sure your Windows GPU drivers are up to date; over Remote Desktop, ensure hardware acceleration or the Microsoft Basic Render Driver is enabled.
- **Reporting issues:**
  - Click **Report** in the top-right corner of `ohf-gui` to export a privacy-safe diagnostics `.zip` bundle.

---

## 9. Licenses & Credits

- **`open-hf-2800`:** Copyright (c) 2026 Jason Milldrum (NT7S), licensed under the **MIT License** (`LICENSE`). Upstream project: <https://github.com/NT7S/open-hf-2800>.
- **Hamlib 4.7.2 (`hamlib\rigctld.exe`, `hamlib\rigctl.exe`, `hamlib\libhamlib-4.dll`):** Bundled as standalone external executables (not linked into `ohf-gui` or `ohf-daemon`). `libhamlib-4.dll` is licensed under **LGPL-2.1-or-later** (`licenses\hamlib\COPYING.LIB.txt`); `rigctld.exe` and `rigctl.exe` are licensed under **GPL-2.0-or-later** (`licenses\hamlib\COPYING.txt`). Official source code: <https://github.com/Hamlib/Hamlib/releases/tag/4.7.2>.
- **Other bundled components** (CPython, OpenSSL, libffi, NumPy, PortAudio, pyserial, and the Rust crates and fonts inside `ohf-gui.exe`) have their license texts under `licenses\` and are summarized in **`THIRD_PARTY_NOTICES.txt`**.
