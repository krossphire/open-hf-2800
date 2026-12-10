"""Layer 2 Link API TCP/IPC Server and Client for open-hf-2800 (JSON-lines over local TCP).

Exposes the three core Layer 2 primitives from docs/06-upper-layers-and-networking.md:
  1. Multiplexed Reliable Streams (`STREAM_OPEN`, `STREAM_DATA`, `STREAM_RESUME`)
  2. Best-Effort FEC-Only Datagrams (`DGRAM_TX`, `DGRAM_RX`)
  3. Live Link Telemetry & Backpressure (`LINK_STATUS`, `STATE`)
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import queue
import socket
import threading
import time
from typing import Any, Callable

from open_hf_bench.framing import GEAR_ID_TO_IDX
from .callsign import CallsignAddress
from .rig_io import busy_levels, format_busy_levels, parse_freq_input_hz
from .file_transfer import AutoFileReceiver, FILE_STREAM_ID
from .link_engine import OpenHFLinkEngine
from .phy_bridge import HARQPhyModem
from .regulatory import evaluate_tx_policy
from .telemetry_stream import OhftTelemetryServer, TAG_BEACON, TAG_CRC_OK, TAG_NARROW, TAG_TO_US


class L2ApiServer:
    """Multi-client local TCP JSON-lines server exposing OpenHFLinkEngine (with optional auto-receive inbox)."""

    def __init__(
        self,
        engine: OpenHFLinkEngine,
        host: str = "127.0.0.1",
        port: int = 7350,
        rx_dir: Path | str | None = None,
        telemetry_server: OhftTelemetryServer | None = None,
        on_shutdown: Callable[[], None] | None = None,
    ) -> None:
        self.engine = engine
        self.host = host
        self.port = int(port)
        self.telemetry_server = telemetry_server
        self._on_shutdown = on_shutdown
        self._srv: socket.socket | None = None
        self._clients: list[socket.socket] = []
        self._clients_lock = threading.Lock()
        self._cal_owner_conn: socket.socket | None = None
        self._running = False
        self._accept_thread: threading.Thread | None = None
        self._status_thread: threading.Thread | None = None
        self._last_status_broadcast_mono: float = 0.0
        self._last_status_key: tuple[Any, ...] | None = None
        self._last_busy: bool | None = None
        self._last_busy_snapshot = time.monotonic()
        self.file_receiver: AutoFileReceiver | None = (
            AutoFileReceiver(Path(rx_dir), on_event=self._broadcast) if rx_dir else None
        )

        # Chain engine callbacks (preserving any existing callbacks, e.g. WinlinkTncShim!)
        self._prev_on_stream_data = engine.on_stream_data
        self._prev_on_dgram_rx_meta = engine.on_dgram_rx_meta
        self._prev_on_dgram_ack = engine.on_dgram_ack
        self._prev_on_beacon_rx = engine.on_beacon_rx
        self._prev_on_spot_rx = engine.on_spot_rx
        self._prev_on_state_change = engine.on_state_change
        self._prev_on_status_update = engine.on_status_update
        self._prev_on_resume_req = engine.on_stream_resume_req

        engine.on_stream_data = self._on_stream_data
        engine.on_dgram_rx_meta = self._on_dgram_rx_meta
        engine.on_dgram_ack = self._on_dgram_ack
        engine.on_beacon_rx = self._on_beacon_rx
        engine.on_spot_rx = self._on_spot_rx
        engine.on_state_change = self._on_state_change
        engine.on_status_update = self._on_status_update
        engine.on_stream_resume_req = self._on_resume_req

    @property
    def bound_port(self) -> int:
        if self._srv is None:
            return self.port
        return int(self._srv.getsockname()[1])

    def start(self) -> None:
        if self._running:
            return
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((self.host, self.port))
        self._srv.listen(8)
        self._srv.settimeout(0.25)
        self._running = True
        self._accept_thread = threading.Thread(target=self._accept_loop, name="ohf-api-accept", daemon=True)
        self._accept_thread.start()
        self._status_thread = threading.Thread(target=self._status_poll_loop, name="ohf-api-status", daemon=True)
        self._status_thread.start()

    @staticmethod
    def _pending_status_key(pending: list[dict[str, Any]]) -> tuple[Any, ...]:
        """Change key for the Pending TX list: state, expiry countdown and whole seconds waited per item."""
        return tuple(
            (
                i["kind"],
                i["seq"],
                i["state"],
                None if i.get("expires_in_sec") is None else int(i["expires_in_sec"]),
                int(i.get("held_sec") or 0.0) if i.get("state") == "waiting" else 0,
            )
            for i in pending
        )

    def _log_busy_snapshot(self, busy: bool, levels: dict[str, Any], reason: str) -> None:
        logger = getattr(self.engine, "logger", None)
        if logger is None:
            return
        try:
            logger.log_event(
                "busy_snapshot",
                reason=reason,
                channel_busy=bool(busy),
                ignore_busy=bool(self.engine.ignore_busy),
                **levels,
            )
        except Exception:
            pass

    def stop(self) -> None:
        self._running = False
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        with self._clients_lock:
            for c in list(self._clients):
                try:
                    c.close()
                except OSError:
                    pass
            self._clients.clear()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=1.5)
        if self._status_thread is not None:
            self._status_thread.join(timeout=1.5)

    def _broadcast(self, msg: dict[str, Any]) -> None:
        raw = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
        dead: list[socket.socket] = []
        with self._clients_lock:
            for c in self._clients:
                try:
                    c.sendall(raw)
                except OSError:
                    dead.append(c)
            for c in dead:
                if c in self._clients:
                    self._clients.remove(c)
                try:
                    c.close()
                except OSError:
                    pass

    def _on_stream_data(self, stream_id: int, offset: int, data: bytes, fin: bool) -> None:
        self._broadcast(
            {
                "event": "STREAM_DATA",
                "stream_id": stream_id,
                "offset": offset,
                "data_b64": base64.b64encode(data).decode("ascii"),
                "fin": fin,
            }
        )
        if stream_id == FILE_STREAM_ID and self.file_receiver is not None:
            peer_s = self.engine.peer_addr.format() if self.engine.peer_addr is not None else None
            self.file_receiver.feed_chunk(offset, data, fin, snr_db=self.engine.last_rx_snr_db, peer=peer_s)
        if self._prev_on_stream_data is not None:
            self._prev_on_stream_data(stream_id, offset, data, fin)

    def _on_dgram_rx_meta(self, meta: dict[str, Any]) -> None:
        payload = meta.get("payload", b"")
        ev = {k: v for k, v in meta.items() if k != "payload"}
        ev["event"] = "DGRAM_RX"
        ev["data_b64"] = base64.b64encode(payload).decode("ascii")
        self._broadcast(ev)
        if self._prev_on_dgram_rx_meta is not None:
            self._prev_on_dgram_rx_meta(meta)

    def _on_dgram_ack(self, ack: dict[str, Any]) -> None:
        self._broadcast({"event": "DGRAM_ACK", **ack})
        if self._prev_on_dgram_ack is not None:
            self._prev_on_dgram_ack(ack)

    def _on_beacon_rx(self, bcn: dict[str, Any]) -> None:
        self._broadcast({"event": "BEACON_RX", **bcn})
        if self._prev_on_beacon_rx is not None:
            self._prev_on_beacon_rx(bcn)

    def _on_spot_rx(self, spot: dict[str, Any]) -> None:
        self._broadcast({"event": "SPOT_RX", **spot})
        if self._prev_on_spot_rx is not None:
            self._prev_on_spot_rx(spot)

    def _on_state_change(self, state: str, peer: str | None) -> None:
        self._broadcast({"event": "STATE", "state": state, "peer": peer})
        # If auto-receive inbox has a partial file on disk from THIS SAME peer when reconnecting, request STREAM_RESUME!
        if (
            state == "CONNECTED"
            and self.file_receiver is not None
            and self.file_receiver.can_resume_from(peer)
        ):
            self.engine.request_stream_resume(FILE_STREAM_ID, self.file_receiver.partial_bytes)
        if self._prev_on_state_change is not None:
            self._prev_on_state_change(state, peer)

    @staticmethod
    def _status_change_key(status: dict[str, Any]) -> tuple[Any, ...]:
        tx_chk = status.get("tx_check") or {}
        return (
            status.get("dial_freq_hz"),
            status.get("channel_busy"),
            status.get("ignore_busy"),
            status.get("monitor_dgrams"),
            status.get("state"),
            status.get("peer"),
            status.get("tx_gear"),
            status.get("tx_bps"),
            status.get("frames_tx"),
            status.get("frames_rx"),
            status.get("pending_dgrams"),
            status.get("pending_beacons"),
            status.get("tx_queue_bytes"),
            status.get("heard_count"),
            status.get("regulatory_blocks"),
            status.get("narrow_only"),
            status.get("narrow_locked"),
            status.get("beacon_enabled"),
            tx_chk.get("state"),
            tx_chk.get("reports"),
            # fix2-fix6: CAT health, TX queue and BUSY-hold state. Whole seconds waited are included so the
            # GUI's "TX waiting: channel busy for N s" keeps counting with no auto-expire (fix5 default).
            status.get("cat_live"),
            status.get("cat_rig_model"),
            status.get("tx_waiting_busy"),
            None if status.get("tx_waiting_sec") is None else int(status["tx_waiting_sec"]),
            L2ApiServer._pending_status_key(status.get("tx_pending") or []),
            status.get("tx_hold"),
            status.get("calibrating_tx"),
            status.get("tx_gain"),
            tuple((h.get("seq"), h.get("state"), h.get("utc")) for h in (status.get("tx_history") or [])[-3:]),
        )

    def _broadcast_status(self, status: dict[str, Any] | None = None) -> None:
        st = self.engine.get_status() if status is None else status
        self._last_status_key = self._status_change_key(st)
        self._last_status_broadcast_mono = time.monotonic()
        self._broadcast({"event": "LINK_STATUS", **st})

    def _watch_busy(self, now: float) -> None:
        """Trace and log BUSY changes (with detector levels and learned baselines), plus a 30 s snapshot."""
        try:
            backend = self.engine.backend
            busy = bool(backend.is_channel_busy())
        except Exception:
            return
        if self._last_busy is not None and busy != self._last_busy:
            levels = busy_levels(backend)
            self.engine._trace(f"[BUSY] Channel {'BUSY' if busy else 'clear'}{format_busy_levels(levels)}")
            self._log_busy_snapshot(busy, levels, "busy_change")
        self._last_busy = busy
        if now - self._last_busy_snapshot >= 30.0:
            self._last_busy_snapshot = now
            levels = busy_levels(backend)
            det = getattr(getattr(backend, "_detector", None), "busy_detector", None)
            take = getattr(det, "take_period_stats", None)
            if callable(take):
                # fix11: unbiased share of time BUSY, flips and hot hops per branch over the last ~30 s
                # (busy_change snapshots alone over-sample the busy side).
                levels["period"] = take()
            self._log_busy_snapshot(busy, levels, "periodic")

    def _status_poll_loop(self) -> None:
        """Periodically refresh CAT dial frequency and dynamic status for connected GUI/CLI clients."""
        last_poll = 0.0
        last_busy_poll = 0.0
        while self._running:
            time.sleep(0.25)
            if not self._running:
                break
            now = time.monotonic()
            if (now - last_busy_poll) >= 0.5:
                last_busy_poll = now
                self._watch_busy(now)
            if (now - last_poll) < 1.0:
                continue
            with self._clients_lock:
                has_clients = bool(self._clients)
            if not has_clients:
                continue
            last_poll = now
            try:
                st = self.engine.get_status()
                key = self._status_change_key(st)
                if key != self._last_status_key or (now - self._last_status_broadcast_mono) >= 2.0:
                    self._broadcast_status(st)
            except Exception:
                pass

    def _on_status_update(self, status: dict[str, Any]) -> None:
        self._broadcast_status(status)
        if self._prev_on_status_update is not None:
            self._prev_on_status_update(status)

    def _on_resume_req(self, stream_id: int, rx_offset: int) -> None:
        self._broadcast({"event": "STREAM_RESUME_REQ", "stream_id": stream_id, "rx_offset": rx_offset})
        if self._prev_on_resume_req is not None:
            self._prev_on_resume_req(stream_id, rx_offset)

    def _accept_loop(self) -> None:
        assert self._srv is not None
        while self._running:
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.5)
            with self._clients_lock:
                self._clients.append(conn)
            # Push initial status snapshot on connect
            try:
                snap = {"event": "LINK_STATUS", **self.engine.get_status()}
                conn.sendall((json.dumps(snap, separators=(",", ":")) + "\n").encode("utf-8"))
            except OSError:
                pass
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    def _client_loop(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            while self._running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf.extend(chunk)
                while b"\n" in buf:
                    idx = buf.index(b"\n")
                    line = bytes(buf[:idx]).strip()
                    del buf[: idx + 1]
                    if not line:
                        continue
                    resp = self._handle_cmd(line, conn=conn)
                    conn.sendall((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            stop_cal = False
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)
                if self._cal_owner_conn is conn or not self._clients:
                    if self._cal_owner_conn is conn:
                        self._cal_owner_conn = None
                    stop_cal = True
            if stop_cal and self.engine.is_calibrating_tx():
                try:
                    self.engine.stop_calibrate_tx()
                except Exception:
                    pass
            try:
                conn.close()
            except OSError:
                pass

    def _handle_cmd(self, line: bytes, conn: socket.socket | None = None) -> dict[str, Any]:
        try:
            req = json.loads(line.decode("utf-8"))
            cmd = str(req.get("cmd", "")).upper()
            if cmd == "STATUS":
                return {"ok": True, "event": "LINK_STATUS", **self.engine.get_status()}
            if cmd == "CONNECT":
                c_hz = float(req["carrier_hz"]) if req.get("carrier_hz") is not None else None
                self.engine.connect(str(req["peer"]), initial_gear=req.get("gear"), carrier_hz=c_hz)
                return {"ok": True, "cmd": cmd}
            if cmd == "DISCONNECT":
                self.engine.disconnect()
                return {"ok": True, "cmd": cmd}
            if cmd == "STREAM_OPEN":
                self.engine.open_stream(
                    stream_id=int(req.get("stream_id", 1)),
                    name=str(req.get("name", "")),
                    compressible=bool(req.get("compressible", True)),
                    urgent=bool(req.get("urgent", False)),
                    resume_offset=int(req.get("resume_offset", 0)),
                )
                return {"ok": True, "cmd": cmd}
            if cmd == "STREAM_DATA":
                raw = base64.b64decode(req["data_b64"])
                q_len = self.engine.send_stream_data(
                    stream_id=int(req.get("stream_id", 1)),
                    data=raw,
                    fin=bool(req.get("fin", False)),
                    urgent=req.get("urgent"),
                    compressible=req.get("compressible"),
                )
                return {"ok": True, "cmd": cmd, "tx_buf_bytes": q_len}
            if cmd == "STREAM_RESUME":
                self.engine.request_stream_resume(int(req.get("stream_id", 1)), int(req.get("rx_offset", 0)))
                return {"ok": True, "cmd": cmd}
            if cmd == "DGRAM_TX":
                raw = base64.b64decode(req["data_b64"])
                seq = self.engine.send_datagram(
                    dst_callsign=str(req.get("dst", "CQ")),
                    payload=raw,
                    gear_id=req.get("gear"),
                    stream_id=int(req.get("stream_id", 0)),
                    seq=int(req["seq"]) if req.get("seq") is not None else None,
                    rv=int(req.get("rv", 0)),
                    ack_req=bool(req.get("ack_req", False)),
                    carrier_hz=float(req["carrier_hz"]) if req.get("carrier_hz") is not None else None,
                    backoff_ms=float(req.get("backoff_ms", 0.0)),
                )
                return {"ok": True, "cmd": cmd, "seq": seq}
            if cmd == "DGRAM_CANCEL":
                n_cancelled = self.engine.cancel_pending_dgrams()
                return {"ok": True, "cmd": cmd, "cancelled": n_cancelled}
            if cmd == "SET_MONITOR":
                enabled = bool(req.get("enabled", True))
                self.engine.set_monitor_dgrams(enabled)
                return {"ok": True, "cmd": cmd, "monitor_dgrams": enabled}
            if cmd == "SET_TX_HOLD":
                hold = self.engine.set_tx_hold(bool(req.get("enabled", True)))
                # Synchronous, in order, through the one status path (no ad-hoc threads racing it).
                self._broadcast_status()
                return {"ok": True, "cmd": cmd, "tx_hold": hold}
            if cmd == "TX_CANCEL":
                seq = req.get("seq")
                kind = req.get("kind")
                n = self.engine.cancel_pending_tx(
                    None if seq is None else int(seq),
                    kind=str(kind) if kind is not None else None,
                )
                self._broadcast_status()
                return {"ok": True, "cmd": cmd, "cancelled": n}
            if cmd == "SET_BUSY_SETTINGS":
                ok, cur, err = self.engine.set_busy_settings(
                    req.get("sensitivity"), req.get("extra_offset_db"), source="api"
                )
                resp = {"ok": ok, "cmd": cmd, **cur}
                if err:
                    resp["error"] = err
                self._broadcast_status()
                return resp
            if cmd == "SET_TX_EXPIRE":
                applied = self.engine.set_tx_expire(req.get("tx_expire_sec"), source="api")
                self._broadcast_status()
                return {"ok": True, "cmd": cmd, "tx_expire_sec": applied}
            if cmd == "SET_IGNORE_BUSY":
                ok = self.engine.set_ignore_busy(bool(req.get("enabled", True)))
                resp = {"ok": ok, "cmd": cmd, "ignore_busy": self.engine.ignore_busy}
                if not ok:
                    resp["error"] = "Busy override is not available in --unattended mode"
                # Push the new state to every client so GUI checkboxes reflect what the daemon did.
                self._broadcast_status()
                return resp
            if cmd == "GET_HEARD":
                max_age = float(req["max_age_sec"]) if req.get("max_age_sec") is not None else None
                return {"ok": True, "cmd": cmd, "heard": self.engine.get_heard(max_age_sec=max_age)}
            if cmd == "BEACON_TX":
                bseq = self.engine.send_beacon_now(
                    grid=req.get("grid"),
                    pwr_dbm=int(req["pwr_dbm"]) if req.get("pwr_dbm") is not None else None,
                    caps=int(req["caps"]) if req.get("caps") is not None else None,
                    narrow_mode=bool(req["narrow"]) if req.get("narrow") is not None else None,
                    carrier_hz=float(req["carrier_hz"]) if req.get("carrier_hz") is not None else None,
                )
                return {"ok": True, "cmd": cmd, "beacon_seq": bseq}
            if cmd == "BEACON_CONFIG":
                cfg = self.engine.configure_beacon(
                    grid=str(req.get("grid", "")),
                    pwr_dbm=int(req.get("pwr_dbm", 37)),
                    interval_sec=float(req.get("interval_sec", 0.0)),
                    caps=int(req.get("caps", 0)),
                    narrow_mode=bool(req.get("narrow", True)),
                    carrier_hz=float(req.get("carrier_hz", 1500.0)),
                )
                self._broadcast_status()
                return {"ok": True, "cmd": cmd, "config": cfg}
            if cmd in ("SET_FREQ", "QSY"):
                raw_hz = req.get("freq_hz")
                raw_mhz = req.get("freq_mhz")
                raw_txt = req.get("freq")
                if cmd == "SET_FREQ" and raw_hz is None and raw_mhz is None and raw_txt is None:
                    self.engine.backend.set_manual_freq_hz(None)
                    st = self.engine.get_status()
                    self._broadcast_status(st)
                    return {"ok": True, "cmd": cmd, "freq_hz": st.get("dial_freq_hz"), "source": "cleared"}
                try:
                    if raw_hz is not None:
                        f_hz = float(raw_hz)
                    elif raw_mhz is not None:
                        f_hz = float(raw_mhz) * 1e6
                    elif raw_txt is not None:
                        f_hz = parse_freq_input_hz(str(raw_txt))
                    else:
                        return {"ok": False, "cmd": cmd, "error": "Missing freq_hz, freq_mhz, or freq"}
                except (TypeError, ValueError) as exc:
                    return {"ok": False, "cmd": cmd, "error": str(exc)}
                ok, detail, actual_hz = self.engine.set_dial_freq_hz(f_hz)
                st = self.engine.get_status()
                self._broadcast_status(st)
                if ok:
                    return {"ok": True, "cmd": cmd, "freq_hz": actual_hz, "source": detail}
                return {"ok": False, "cmd": cmd, "error": detail, "freq_hz": actual_hz}
            if cmd == "ID_NOW":
                self.engine.send_station_id(str(req.get("text", "")))
                return {"ok": True, "cmd": cmd}
            if cmd == "LIST_AUDIO":
                from .audio_devices import probe_audio_devices

                inputs, outputs, err = probe_audio_devices()
                if err is not None:
                    # Surface the failure so Refresh Devices shows why the lists are empty.
                    return {
                        "ok": False,
                        "cmd": cmd,
                        "error": f"Audio device probe failed: {err}",
                        "inputs": [],
                        "outputs": [],
                    }
                return {"ok": True, "cmd": cmd, "inputs": inputs, "outputs": outputs}
            if cmd == "LIST_SERIAL":
                ports: list[dict[str, Any]] = []
                try:
                    from serial.tools import list_ports

                    for p in list_ports.comports():
                        ports.append(
                            {
                                "port": str(p.device),
                                "description": str(p.description or ""),
                                "vid": p.vid,
                                "pid": p.pid,
                            }
                        )
                except Exception:
                    pass
                return {"ok": True, "cmd": cmd, "ports": ports}
            if cmd == "SET_WATERFALL_FPS":
                fps = int(req.get("fps", 60))
                if self.telemetry_server is not None:
                    fps = self.telemetry_server.set_fps(fps)
                return {"ok": True, "cmd": cmd, "fps": fps}
            if cmd == "PTT_TEST":
                if self.engine.unattended:
                    return {"ok": False, "cmd": cmd, "error": "PTT_TEST is disabled in --unattended mode"}
                if self.engine.tx_hold:
                    return {"ok": False, "cmd": cmd, "error": "PTT_TEST is blocked while TX Hold is enabled"}
                if self.engine.backend.is_tx_active():
                    return {"ok": False, "cmd": cmd, "error": "Transmitter is already active"}
                dur_ms = max(100, min(1000, int(req.get("duration_ms", 500))))
                ok = self.engine.backend.test_ptt(dur_ms)
                resp_ptt: dict[str, Any] = {"ok": ok, "cmd": cmd, "duration_ms": dur_ms}
                if not ok:
                    resp_ptt["error"] = "PTT driver did not acknowledge key-up (check CAT/CI-V baud, address, or serial port)"
                return resp_ptt
            if cmd == "SET_TX_GAIN":
                if "gain" not in req:
                    return {"ok": False, "cmd": cmd, "error": "SET_TX_GAIN requires 'gain'"}
                gain_f = float(req["gain"])
                applied = self.engine.set_tx_gain(gain_f)
                self._broadcast_status()
                return {"ok": True, "cmd": cmd, "gain": round(applied, 3)}
            if cmd == "CALIBRATE_TX":
                if self.engine.unattended:
                    return {"ok": False, "cmd": cmd, "error": "CALIBRATE_TX is disabled in --unattended mode"}
                mode = str(req.get("mode", "burst_g4")).lower()
                if mode == "stop":
                    with self._clients_lock:
                        self._cal_owner_conn = None
                    self.engine.stop_calibrate_tx()
                    self._broadcast_status()
                    return {"ok": True, "cmd": cmd, "mode": "stop"}
                dur = float(req["duration_sec"]) if req.get("duration_sec") is not None else None
                gain = float(req["gain"]) if req.get("gain") is not None else None
                ok, info = self.engine.start_calibrate_tx(mode=mode, duration_sec=dur, gain=gain)
                if not ok:
                    return {"ok": False, "cmd": cmd, **info}
                if conn is not None:
                    with self._clients_lock:
                        self._cal_owner_conn = conn
                return {"ok": True, "cmd": cmd, **info}
            if cmd == "SHUTDOWN":
                if self._on_shutdown is not None:
                    threading.Thread(target=self._on_shutdown, daemon=True).start()
                return {"ok": True, "cmd": cmd}
            return {"ok": False, "error": f"Unknown cmd: {cmd}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


class L2ApiClient:
    """Lightweight client for talking to a running L2ApiServer over local TCP."""

    def __init__(self, host: str = "127.0.0.1", port: int = 7350, timeout: float = 3.0) -> None:
        self._sock = socket.create_connection((host, int(port)), timeout=timeout)
        self._sock.settimeout(0.25)
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._resp_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._closed = False
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx_thread.start()

    def _rx_loop(self) -> None:
        buf = bytearray()
        while not self._closed:
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            while b"\n" in buf:
                idx = buf.index(b"\n")
                line = bytes(buf[:idx]).strip()
                del buf[: idx + 1]
                if not line:
                    continue
                try:
                    obj = json.loads(line.decode("utf-8"))
                except Exception:
                    continue
                if "ok" in obj:
                    self._resp_q.put(obj)
                else:
                    self.events.put(obj)

    def send_cmd(self, payload: dict[str, Any], timeout: float = 3.0) -> dict[str, Any]:
        raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._sock.sendall(raw)
        return self._resp_q.get(timeout=timeout)

    def connect_peer(self, peer: str, gear: str | None = None) -> dict[str, Any]:
        req: dict[str, Any] = {"cmd": "CONNECT", "peer": peer}
        if gear:
            req["gear"] = gear
        return self.send_cmd(req)

    def disconnect_peer(self) -> dict[str, Any]:
        return self.send_cmd({"cmd": "DISCONNECT"})

    def open_stream(
        self,
        stream_id: int,
        name: str = "",
        compressible: bool = True,
        urgent: bool = False,
        resume_offset: int = 0,
    ) -> dict[str, Any]:
        return self.send_cmd(
            {
                "cmd": "STREAM_OPEN",
                "stream_id": stream_id,
                "name": name,
                "compressible": compressible,
                "urgent": urgent,
                "resume_offset": resume_offset,
            }
        )

    def send_stream_data(self, stream_id: int, data: bytes, fin: bool = False) -> dict[str, Any]:
        return self.send_cmd(
            {
                "cmd": "STREAM_DATA",
                "stream_id": stream_id,
                "data_b64": base64.b64encode(data).decode("ascii"),
                "fin": fin,
            }
        )

    def send_dgram(
        self,
        dst: str,
        data: bytes,
        gear: str | None = None,
        stream_id: int = 0,
        seq: int | None = None,
        rv: int = 0,
        ack_req: bool = False,
        carrier_hz: float | None = None,
        backoff_ms: float = 0.0,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {
            "cmd": "DGRAM_TX",
            "dst": dst,
            "stream_id": int(stream_id),
            "data_b64": base64.b64encode(data).decode("ascii"),
            "rv": int(rv),
            "ack_req": bool(ack_req),
            "backoff_ms": float(backoff_ms),
        }
        if gear:
            req["gear"] = gear
        if seq is not None:
            req["seq"] = int(seq)
        if carrier_hz is not None:
            req["carrier_hz"] = float(carrier_hz)
        return self.send_cmd(req)

    def cancel_dgrams(self) -> dict[str, Any]:
        return self.send_cmd({"cmd": "DGRAM_CANCEL"})

    def set_monitor(self, enabled: bool = True) -> dict[str, Any]:
        return self.send_cmd({"cmd": "SET_MONITOR", "enabled": bool(enabled)})

    def set_ignore_busy(self, enabled: bool = True) -> dict[str, Any]:
        return self.send_cmd({"cmd": "SET_IGNORE_BUSY", "enabled": bool(enabled)})

    def get_heard(self, max_age_sec: float | None = None) -> dict[str, Any]:
        req: dict[str, Any] = {"cmd": "GET_HEARD"}
        if max_age_sec is not None:
            req["max_age_sec"] = float(max_age_sec)
        return self.send_cmd(req)

    def send_beacon(
        self,
        grid: str | None = None,
        pwr_dbm: int | None = None,
        caps: int | None = None,
        narrow: bool = True,
        carrier_hz: float | None = None,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {"cmd": "BEACON_TX", "narrow": bool(narrow)}
        if grid is not None:
            req["grid"] = grid
        if pwr_dbm is not None:
            req["pwr_dbm"] = int(pwr_dbm)
        if caps is not None:
            req["caps"] = int(caps)
        if carrier_hz is not None:
            req["carrier_hz"] = float(carrier_hz)
        return self.send_cmd(req)

    def configure_beacon(
        self,
        grid: str,
        pwr_dbm: int = 37,
        interval_sec: float = 0.0,
        caps: int = 0,
        narrow: bool = True,
        carrier_hz: float = 1500.0,
    ) -> dict[str, Any]:
        return self.send_cmd(
            {
                "cmd": "BEACON_CONFIG",
                "grid": grid,
                "pwr_dbm": int(pwr_dbm),
                "interval_sec": float(interval_sec),
                "caps": int(caps),
                "narrow": bool(narrow),
                "carrier_hz": float(carrier_hz),
            }
        )

    def set_freq(self, freq_hz: float | None) -> dict[str, Any]:
        return self.send_cmd({"cmd": "SET_FREQ", "freq_hz": freq_hz})

    def qsy(self, freq_hz: float) -> dict[str, Any]:
        return self.send_cmd({"cmd": "QSY", "freq_hz": float(freq_hz)})

    def get_status(self) -> dict[str, Any]:
        return self.send_cmd({"cmd": "STATUS"})

    def next_event(self, timeout: float = 0.5) -> dict[str, Any] | None:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass
