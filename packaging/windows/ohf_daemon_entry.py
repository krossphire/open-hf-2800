"""PyInstaller entrypoint for the bundled Windows `ohf-daemon.exe`."""

from __future__ import annotations

import multiprocessing
import sys


def main() -> int:
    multiprocessing.freeze_support()

    # Upstream help/log output includes UTF-8 symbols (e.g. section sign, em-dash).
    # Reconfigure stdio so redirected pipes and non-UTF-8 Windows consoles never fail.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    if len(sys.argv) > 1 and sys.argv[1] == "--busy-replay":
        # fix11 test aid: offline WAV replay through the BUSY detector (receive only, no radio access).
        from open_hf_l2.busy_replay import main as busy_replay_main

        return busy_replay_main(sys.argv[2:])

    from open_hf_l2.cli import cli_daemon

    return cli_daemon()


if __name__ == "__main__":
    raise SystemExit(main())
