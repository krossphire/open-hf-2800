### Changes since v0.3.2-beta-win.1

PTT, beacon, and transmit behavior are unchanged. The program still transmits only after an operator starts the modem and sends, beacons, or runs a PTT test. Closing the window still asks the bundled modem to unkey and exit.

- The portable ZIP and installer now include the license texts for CPython, OpenSSL 3.0.16, libffi, PortAudio, pyserial, cffi, NumPy, sounddevice, libusb, MinGW-w64 winpthreads, the GCC Runtime Library Exception, the egui fonts, and the Rust crates linked into `ohf-gui.exe` (including MPL-2.0 source for `option-ext`). Hamlib's LGPL/GPL texts and source pointer were already included.
- The Windows x64 package keeps `libportaudio64bit.dll` (MME, DirectSound, WDM/KS, and WASAPI). ASIO, 32-bit, ARM64, and macOS PortAudio binaries are no longer shipped.
- The release build is pinned to reviewed GitHub Action commits, Rust 1.100.1, `native/Cargo.lock`, and the Python package versions that built v0.3.2-beta-win.1. The freeze fails if PortAudio or pyserial is missing.
- Installer paths are passed in a quoted Inno script. The Windows smoke test now runs from a directory whose name contains spaces, installs into `Program Files`, and checks that killing the parent process reaps `ohf-daemon.exe`.
- The per-user installer's Windows file version for this tag is `0.3.2.2`.
