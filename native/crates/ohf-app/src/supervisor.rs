//! Supervised local daemon launcher (`ohf-modemd` or Python `ohf-daemon --supervised`).

use std::collections::VecDeque;
use std::ffi::OsStr;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use ohf_proto::{AudioDeviceInfo, ReadyHandshake, SerialPortInfo};
use thiserror::Error;

use crate::config::{ClientConfig, PttKind};

pub const MAX_DAEMON_LOG_LINES: usize = 400;

#[derive(Debug, Error)]
pub enum SupervisorError {
    #[error("could not find ohf-modemd or ohf-daemon executable ({0})")]
    NotFound(String),
    #[error("failed to spawn daemon process: {0}")]
    SpawnFailed(#[from] std::io::Error),
    #[error("daemon exited before emitting OHF_READY (last log: {0})")]
    ExitedEarly(String),
    #[error("timed out waiting for OHF_READY from daemon")]
    ReadyTimeout,
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum DaemonLaunch {
    Direct(PathBuf),
    PythonScript { python: PathBuf, script: PathBuf },
}

#[cfg(windows)]
fn configure_child_command(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn configure_child_command(_cmd: &mut Command) {}

fn find_in_path_var(name: &str, path_var: Option<&OsStr>) -> Option<PathBuf> {
    let path_var = path_var?;
    for dir in std::env::split_paths(path_var) {
        let candidate = dir.join(name);
        if candidate.is_file() {
            return Some(candidate);
        }
        #[cfg(windows)]
        {
            let exe = dir.join(format!("{name}.exe"));
            if exe.is_file() {
                return Some(exe);
            }
        }
    }
    None
}

fn discover_daemon(cfg: &ClientConfig) -> Result<DaemonLaunch, SupervisorError> {
    let exe = std::env::current_exe().ok();
    let cwd = std::env::current_dir().ok();
    let path_var = std::env::var_os("PATH");
    discover_daemon_with(cfg, exe.as_deref(), cwd.as_deref(), path_var.as_deref())
}

fn discover_daemon_with(
    cfg: &ClientConfig,
    current_exe: Option<&Path>,
    cwd: Option<&Path>,
    path_var: Option<&OsStr>,
) -> Result<DaemonLaunch, SupervisorError> {
    if !cfg.daemon_cmd.trim().is_empty() {
        let p = PathBuf::from(cfg.daemon_cmd.trim());
        if p.is_file() {
            return Ok(DaemonLaunch::Direct(p));
        }
        if let Some(found) = find_in_path_var(cfg.daemon_cmd.trim(), path_var) {
            return Ok(DaemonLaunch::Direct(found));
        }
        return Err(SupervisorError::NotFound(format!(
            "configured daemon_cmd '{}' not found",
            cfg.daemon_cmd
        )));
    }

    // 1. Sibling `ohf-modemd` (Phase 4 native) or bundled `ohf-daemon` next to the GUI executable
    if let Some(dir) = current_exe.and_then(|exe| exe.parent()) {
        for name in ["ohf-modemd", "ohf-modemd.exe", "ohf-daemon", "ohf-daemon.exe"] {
            let sibling = dir.join(name);
            if sibling.is_file() {
                return Ok(DaemonLaunch::Direct(sibling));
            }
        }
    }

    // 2. Repo-local virtualenv `.venv/bin/ohf-daemon` (relative to cwd or executable)
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Some(cwd) = cwd {
        roots.push(cwd.to_path_buf());
        if let Some(p) = cwd.parent() {
            roots.push(p.to_path_buf());
        }
    }
    if let Some(exe) = current_exe {
        let mut cur = exe.parent();
        for _ in 0..4 {
            if let Some(d) = cur {
                roots.push(d.to_path_buf());
                cur = d.parent();
            }
        }
    }
    for base in &roots {
        for rel in [
            ".venv/bin/ohf-daemon",
            "ohf-venv/bin/ohf-daemon",
            ".venv/Scripts/ohf-daemon.exe",
            "ohf-venv/Scripts/ohf-daemon.exe",
        ] {
            let cand = base.join(rel);
            if cand.is_file() {
                return Ok(DaemonLaunch::Direct(cand));
            }
        }
    }

    // 3. `ohf-modemd` or `ohf-daemon` on PATH
    if let Some(p) = find_in_path_var("ohf-modemd", path_var) {
        return Ok(DaemonLaunch::Direct(p));
    }
    if let Some(p) = find_in_path_var("ohf-daemon", path_var) {
        return Ok(DaemonLaunch::Direct(p));
    }

    // 4. Repo checkout fallback (`modem/ohf_daemon.py` via venv python or system python3)
    for base in &roots {
        let script = base.join("modem").join("ohf_daemon.py");
        if script.is_file() {
            let venv_py_unix = base.join(".venv/bin/python");
            let venv_py_win = base.join(".venv/Scripts/python.exe");
            let python = if venv_py_unix.is_file() {
                venv_py_unix
            } else if venv_py_win.is_file() {
                venv_py_win
            } else {
                find_in_path_var("python3", path_var)
                    .or_else(|| find_in_path_var("python", path_var))
                    .unwrap_or_else(|| PathBuf::from("python3"))
            };
            return Ok(DaemonLaunch::PythonScript { python, script });
        }
    }

    Err(SupervisorError::NotFound(
        "install open-hf-2800 (ohf-daemon / ohf-modemd) or set Daemon Binary Path in Setup".into(),
    ))
}

/// Probe local audio & serial devices even before the daemon is started (first-run Setup Wizard).
pub fn probe_local_devices(cfg: &ClientConfig) -> (Vec<AudioDeviceInfo>, Vec<AudioDeviceInfo>, Vec<SerialPortInfo>) {
    let mut inputs = Vec::new();
    let mut outputs = Vec::new();
    let mut ports = Vec::new();

    if let Ok(launch) = discover_daemon(cfg) {
        let mut cmd = match launch {
            DaemonLaunch::Direct(bin) => {
                let mut c = Command::new(bin);
                c.arg("--list-devices-json");
                c
            }
            DaemonLaunch::PythonScript { python, script } => {
                let mut c = Command::new(python);
                c.arg(script).arg("--list-devices-json");
                c
            }
        };
        configure_child_command(&mut cmd);
        if let Ok(out) = cmd.output() {
            if out.status.success() {
                if let Ok(val) = serde_json::from_slice::<serde_json::Value>(&out.stdout) {
                    if let Some(v) = val.get("inputs") {
                        inputs = serde_json::from_value(v.clone()).unwrap_or_default();
                    }
                    if let Some(v) = val.get("outputs") {
                        outputs = serde_json::from_value(v.clone()).unwrap_or_default();
                    }
                    if let Some(v) = val.get("ports") {
                        ports = serde_json::from_value(v.clone()).unwrap_or_default();
                    }
                }
            }
        }
    }

    // Native Linux fallback for serial ports if daemon probe returned none
    #[cfg(target_os = "linux")]
    if ports.is_empty() {
        if let Ok(entries) = std::fs::read_dir("/dev/serial/by-id") {
            for ent in entries.flatten() {
                let name = ent.file_name().to_string_lossy().into_owned();
                let target = std::fs::canonicalize(ent.path())
                    .map(|p| p.to_string_lossy().into_owned())
                    .unwrap_or_else(|_| ent.path().to_string_lossy().into_owned());
                ports.push(SerialPortInfo {
                    port: target,
                    description: name,
                    vid: None,
                    pid: None,
                });
            }
        }
    }

    (inputs, outputs, ports)
}

fn build_daemon_args(cfg: &ClientConfig) -> Vec<String> {
    let mut args = vec![
        "--supervised".into(),
        "--callsign".into(),
        if cfg.callsign.trim().is_empty() {
            "N0CALL".into()
        } else {
            cfg.callsign.trim().to_ascii_uppercase()
        },
        "--backend".into(),
        cfg.audio_backend.clone(),
        "--tx-gain".into(),
        format!("{:.2}", cfg.tx_gain.clamp(0.05, 1.0)),
        "--ptt".into(),
        cfg.ptt_kind.cli_name().into(),
        "--initial-gear".into(),
        cfg.initial_gear.clone(),
        "--max-gear".into(),
        cfg.max_gear.clone(),
        "--api-port".into(),
        "0".into(),
        "--telemetry-port".into(),
        "0".into(),
        "--waterfall-fps".into(),
        cfg.waterfall_fps.clamp(15, 240).to_string(),
        "--rx-dir".into(),
        cfg.rx_dir.clone(),
    ];

    if !cfg.audio_in.trim().is_empty() {
        args.push("--audio-in".into());
        args.push(cfg.audio_in.trim().into());
    }
    if !cfg.audio_out.trim().is_empty() {
        args.push("--audio-out".into());
        args.push(cfg.audio_out.trim().into());
    }
    if !cfg.grid.trim().is_empty() {
        args.push("--grid".into());
        args.push(cfg.grid.trim().into());
    }
    args.push("--pwr-dbm".into());
    args.push(cfg.pwr_dbm.to_string());
    if cfg.beacon_interval_sec > 0.0 {
        args.push("--beacon-interval".into());
        args.push(format!("{:.0}", cfg.beacon_interval_sec));
    }
    if cfg.manual_freq_hz > 0.0 {
        args.push("--freq-hz".into());
        args.push(format!("{:.0}", cfg.manual_freq_hz));
    }
    if cfg.narrow_only {
        args.push("--narrow-only".into());
    }
    if cfg.narrow_slots_enabled {
        args.push("--narrow-slots".into());
        args.push("default".into());
    }
    if cfg.monitor_dgrams {
        args.push("--monitor".into());
    }
    if cfg.winlink_enabled {
        args.push("--tnc-ctrl-port".into());
        args.push(cfg.winlink_ctrl_port.to_string());
        args.push("--tnc-data-port".into());
        args.push(cfg.winlink_data_port.to_string());
    } else {
        args.push("--tnc-ctrl-port".into());
        args.push("0".into());
    }
    if !cfg.log_dir.trim().is_empty() {
        args.push("--log-dir".into());
        args.push(cfg.log_dir.trim().into());
        if cfg.save_failed_wavs {
            args.push("--save-failed-wavs".into());
        }
    }

    match cfg.ptt_kind {
        PttKind::Flrig => {
            args.push("--flrig-host".into());
            args.push(cfg.flrig_host.clone());
            args.push("--flrig-port".into());
            args.push(cfg.flrig_port.to_string());
        }
        PttKind::Rigctld => {
            args.push("--rigctld-host".into());
            args.push(cfg.rigctld_host.clone());
            args.push("--rigctld-port".into());
            args.push(cfg.rigctld_port.to_string());
        }
        PttKind::Civ => {
            args.push("--civ-port".into());
            args.push(cfg.civ_port.clone());
            args.push("--civ-baud".into());
            args.push(cfg.civ_baud.to_string());
            args.push("--civ-addr".into());
            args.push(cfg.civ_addr.clone());
        }
        PttKind::Rts | PttKind::Dtr => {
            args.push("--serial-port".into());
            args.push(cfg.serial_port.clone());
        }
        PttKind::Vox => {}
    }
    args
}

/// Manages a supervised child daemon process. Dropping closes `stdin` so the daemon unkeys & exits.
pub struct SupervisedDaemon {
    child: Child,
    // Kept open for the lifetime of the GUI — closing this triggers the daemon's dead-man switch!
    stdin_guard: Option<ChildStdin>,
    pub ready: ReadyHandshake,
}

impl SupervisedDaemon {
    pub fn spawn(
        cfg: &ClientConfig,
        logs: Arc<Mutex<VecDeque<String>>>,
        wake_ui: Arc<dyn Fn() + Send + Sync>,
    ) -> Result<Self, SupervisorError> {
        let launch = discover_daemon(cfg)?;
        let args = build_daemon_args(cfg);

        let mut cmd = match &launch {
            DaemonLaunch::Direct(bin) => {
                let mut c = Command::new(bin);
                c.args(&args);
                c
            }
            DaemonLaunch::PythonScript { python, script } => {
                let mut c = Command::new(python);
                c.arg("-u").arg(script).args(&args);
                c
            }
        };

        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        configure_child_command(&mut cmd);

        let mut child = cmd.spawn()?;
        let stdin_guard = child.stdin.take();
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        let (ready_tx, ready_rx) = mpsc::channel::<Result<ReadyHandshake, String>>();

        if let Some(out) = stdout {
            let logs_c = Arc::clone(&logs);
            let wake_c = Arc::clone(&wake_ui);
            thread::Builder::new()
                .name("ohf-daemon-stdout".into())
                .spawn(move || {
                    let reader = BufReader::new(out);
                    let mut sent_ready = false;
                    let mut last_line = String::new();
                    for line in reader.lines().map_while(Result::ok) {
                        if let Some(res) = ReadyHandshake::parse_line(&line) {
                            if !sent_ready {
                                sent_ready = true;
                                match res {
                                    Ok(h) => {
                                        let _ = ready_tx.send(Ok(h));
                                    }
                                    Err(e) => {
                                        let _ = ready_tx.send(Err(format!("bad OHF_READY: {e}")));
                                    }
                                }
                            }
                        } else {
                            last_line = line.clone();
                        }
                        if let Ok(mut q) = logs_c.lock() {
                            if q.len() >= MAX_DAEMON_LOG_LINES {
                                q.pop_front();
                            }
                            q.push_back(line);
                        }
                        wake_c();
                    }
                    if !sent_ready {
                        let _ = ready_tx.send(Err(last_line));
                    }
                })
                .ok();
        }

        if let Some(err) = stderr {
            let logs_c = Arc::clone(&logs);
            let wake_c = Arc::clone(&wake_ui);
            thread::Builder::new()
                .name("ohf-daemon-stderr".into())
                .spawn(move || {
                    let reader = BufReader::new(err);
                    for line in reader.lines().map_while(Result::ok) {
                        if let Ok(mut q) = logs_c.lock() {
                            if q.len() >= MAX_DAEMON_LOG_LINES {
                                q.pop_front();
                            }
                            q.push_back(format!("[stderr] {line}"));
                        }
                        wake_c();
                    }
                })
                .ok();
        }

        let deadline = Instant::now() + Duration::from_secs(12);
        let ready = loop {
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                let _ = child.kill();
                return Err(SupervisorError::ReadyTimeout);
            }
            match ready_rx.recv_timeout(rem.min(Duration::from_millis(200))) {
                Ok(Ok(h)) => break h,
                Ok(Err(last)) => {
                    let _ = child.wait();
                    return Err(SupervisorError::ExitedEarly(last));
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    if let Ok(Some(status)) = child.try_wait() {
                        return Err(SupervisorError::ExitedEarly(format!("exit status {status}")));
                    }
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    let _ = child.wait();
                    return Err(SupervisorError::ExitedEarly("stdout closed".into()));
                }
            }
        };

        Ok(Self {
            child,
            stdin_guard,
            ready,
        })
    }

    pub fn stop(&mut self) {
        // Closing stdin signals `--supervised` daemon to unkey and exit cleanly.
        self.stdin_guard.take();
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(40));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for SupervisedDaemon {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_TEST_ID: AtomicU64 = AtomicU64::new(0);

    fn temp_test_dir(label: &str) -> PathBuf {
        let id = NEXT_TEST_ID.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "ohf_supervisor_test_{label}_{}_{}",
            std::process::id(),
            id
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn discovers_bundled_sibling_daemon_without_venv() {
        let root = temp_test_dir("bundled");
        let gui = root.join("ohf-gui.exe");
        let daemon = root.join("ohf-daemon.exe");
        fs::write(&gui, b"").unwrap();
        fs::write(&daemon, b"").unwrap();

        let cfg = ClientConfig::default();
        let found = discover_daemon_with(&cfg, Some(&gui), Some(&root), None).unwrap();
        assert_eq!(found, DaemonLaunch::Direct(daemon));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn sibling_modemd_takes_precedence_over_bundled_daemon() {
        let root = temp_test_dir("modemd_prec");
        let gui = root.join("ohf-gui.exe");
        let modemd = root.join("ohf-modemd.exe");
        let daemon = root.join("ohf-daemon.exe");
        fs::write(&gui, b"").unwrap();
        fs::write(&modemd, b"").unwrap();
        fs::write(&daemon, b"").unwrap();

        let cfg = ClientConfig::default();
        let found = discover_daemon_with(&cfg, Some(&gui), Some(&root), None).unwrap();
        assert_eq!(found, DaemonLaunch::Direct(modemd));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn dev_mode_venv_still_discovered_when_no_sibling_daemon() {
        let root = temp_test_dir("dev_venv");
        let target_dir = root.join("native").join("target").join("release");
        let venv_scripts = root.join(".venv").join("Scripts");
        fs::create_dir_all(&target_dir).unwrap();
        fs::create_dir_all(&venv_scripts).unwrap();

        let gui = target_dir.join("ohf-gui.exe");
        let venv_daemon = venv_scripts.join("ohf-daemon.exe");
        fs::write(&gui, b"").unwrap();
        fs::write(&venv_daemon, b"").unwrap();

        let cfg = ClientConfig::default();
        let found = discover_daemon_with(&cfg, Some(&gui), Some(&target_dir), None).unwrap();
        assert_eq!(found, DaemonLaunch::Direct(venv_daemon));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn explicit_daemon_cmd_overrides_sibling_and_venv() {
        let root = temp_test_dir("override");
        let gui = root.join("ohf-gui.exe");
        let sibling = root.join("ohf-daemon.exe");
        let custom = root.join("custom-daemon.exe");
        fs::write(&gui, b"").unwrap();
        fs::write(&sibling, b"").unwrap();
        fs::write(&custom, b"").unwrap();

        let mut cfg = ClientConfig::default();
        cfg.daemon_cmd = custom.to_string_lossy().into_owned();
        let found = discover_daemon_with(&cfg, Some(&gui), Some(&root), None).unwrap();
        assert_eq!(found, DaemonLaunch::Direct(custom));

        let _ = fs::remove_dir_all(&root);
    }
}
