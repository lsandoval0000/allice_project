//! Supervision of the Python sidecar (`allice-core`).
//!
//! One supervisor thread owns the whole lifecycle, so there is no state to race on:
//!
//! 1. spawn `uv run python -m allice_core.main` with `core/` as the working directory and
//!    `CREATE_NO_WINDOW`, so the console never flashes on Windows;
//! 2. read the child's stdout until the `ALICE_PORT=<n>` handshake line arrives (the Python
//!    entrypoint writes exactly one such line and keeps stdout otherwise empty);
//! 3. poll `GET /health` until it answers 200, with a 5 s budget — that moment is what the UI
//!    shows as `backend: connected`;
//! 4. watch the process: a crash (or three consecutive failed health probes) restarts it with
//!    capped exponential backoff, at most [`MAX_RESTART_ATTEMPTS`] times in a row;
//! 5. on app exit, deliberately stop it and wait, so no `python.exe` outlives Allice.
//!
//! The child is placed in a Windows *job object* before it can spawn its own interpreter
//! (`uv` starts `python.exe` as a grandchild). Terminating the job — or closing its handle when
//! Allice dies, because of `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` — takes the whole tree down,
//! which plain `Child::kill()` cannot do. On Unix the child leads its own *process group*
//! instead, and stopping it signals the whole group (`killpg`).
//!
//! Windows note: a clean uvicorn shutdown exits with code **3** (it re-raises the captured
//! `SIGBREAK`), so an exit code is never used as a crash signal. Only "the process is gone
//! while we did not ask it to stop" triggers a restart.

use std::io::{BufRead, BufReader, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Emitter, State};

#[cfg(unix)]
use std::os::unix::process::CommandExt;
#[cfg(windows)]
use std::os::windows::process::CommandExt;

/// Environment override for the directory holding `allice_core/` (tests, alternate checkouts).
pub const CORE_DIR_ENV: &str = "ALLICE_CORE_DIR";

/// Handshake prefix printed by `allice_core.main`; the contract is shared with Python.
pub const PORT_MARKER: &str = "ALICE_PORT=";

/// Tauri event emitted on every supervisor state change.
pub const EVENT_NAME: &str = "allice://sidecar-state";

/// Arguments after `uv`; the entrypoint is also documented in `core/README.md`.
const ENTRY_ARGS: [&str; 4] = ["run", "python", "-m", "allice_core.main"];

/// Consecutive failed starts/restarts before the supervisor gives up.
pub const MAX_RESTART_ATTEMPTS: u32 = 3;

/// Target from spawn to a healthy `/health`: what "connected within 5 s" refers to.
///
/// Passing it does not fail the start — a cold first launch (AI stack import) can be slower,
/// and killing a process that is still importing would only restart-loop it. It just makes the
/// UI say "still starting".
pub const CONNECT_BUDGET: Duration = Duration::from_secs(5);

/// Hard ceiling: a sidecar that has not answered `/health` by now is a failed start.
pub const CONNECT_CEILING: Duration = Duration::from_secs(20);

/// Health polling cadence while the sidecar is running.
pub const HEALTH_INTERVAL: Duration = Duration::from_secs(1);

/// Finer cadence while waiting for the first healthy answer, so the 5 s budget is usable.
const STARTUP_PROBE_INTERVAL: Duration = Duration::from_millis(250);

/// How often the process handle is checked; also the shutdown latency bound.
const PROCESS_POLL: Duration = Duration::from_millis(200);

/// Timeout for one loopback `/health` round trip.
const PROBE_TIMEOUT: Duration = Duration::from_millis(800);

/// Consecutive failed probes that turn a still-running process into a "crashed" one.
const MAX_HEALTH_FAILURES: u32 = 3;

const RESTART_BASE_DELAY: Duration = Duration::from_millis(400);
const RESTART_MAX_DELAY: Duration = Duration::from_secs(3);

/// `CREATE_NO_WINDOW`: the child gets no console, so nothing flashes on screen.
#[cfg(windows)]
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Supervisor state, mirrored to the frontend.
///
/// Serialized in lowercase so the frontend can map it straight onto its chip labels.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum SidecarState {
    /// A process is being spawned / the handshake is pending.
    Starting,
    /// Port known, `/health` answered 200.
    Connected,
    /// The process died (or wedged) and a restart is scheduled or in flight.
    Reconnecting,
    /// Restarts were exhausted, or the sidecar could not be launched at all.
    Error,
    /// Deliberately stopped (app exit).
    Stopped,
}

/// Everything the frontend may know about the sidecar.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SidecarStatus {
    /// Current supervisor state.
    pub state: SidecarState,
    /// Loopback port, only while connected — a reconnect hands out a new one.
    pub port: Option<u16>,
    /// Consecutive restart attempts made so far (0 while healthy).
    pub restarts: u32,
    /// Short, user-safe explanation shown as the chip tooltip.
    pub detail: String,
}

impl SidecarStatus {
    fn initial() -> Self {
        Self {
            state: SidecarState::Starting,
            port: None,
            restarts: 0,
            detail: "starting allice-core".to_owned(),
        }
    }
}

/// State shared between the supervisor thread and the `#[tauri::command]` handlers.
struct Shared {
    status: Mutex<SidecarStatus>,
    stop: AtomicBool,
    app: AppHandle,
}

impl Shared {
    fn snapshot(&self) -> SidecarStatus {
        // A poisoned lock still holds a complete `SidecarStatus`; the UI needs a value, not a
        // panic, so poisoning is ignored on every access.
        self.status
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    fn publish(&self, status: SidecarStatus) {
        *self.status.lock().unwrap_or_else(PoisonError::into_inner) = status.clone();
        // Best effort: the webview may already be gone during shutdown, and an emit failure
        // is not worth taking the supervisor down for.
        let _ = self.app.emit(EVENT_NAME, &status);
    }

    fn set(&self, state: SidecarState, port: Option<u16>, restarts: u32, detail: String) {
        self.publish(SidecarStatus {
            state,
            port,
            restarts,
            detail,
        });
    }

    fn stopping(&self) -> bool {
        self.stop.load(Ordering::SeqCst)
    }
}

/// Handle managed by Tauri; owns the supervisor thread.
pub struct Sidecar {
    shared: Arc<Shared>,
    thread: Mutex<Option<JoinHandle<()>>>,
}

impl Sidecar {
    /// Starts supervising in the background and returns immediately.
    ///
    /// The first state (`starting` or `error`) is published before this returns, so a
    /// frontend that subscribes right after `setup` never misses the beginning.
    pub fn start(app: AppHandle) -> Self {
        let shared = Arc::new(Shared {
            status: Mutex::new(SidecarStatus::initial()),
            stop: AtomicBool::new(false),
            app,
        });
        let handle = Self {
            shared: Arc::clone(&shared),
            thread: Mutex::new(None),
        };

        let Some(core_dir) = resolve_core_dir(core_dir_candidates()) else {
            shared.set(
                SidecarState::Error,
                None,
                0,
                format!(
                    "could not find the sidecar sources (allice_core/main.py); set {CORE_DIR_ENV} to <repo>/core"
                ),
            );
            return handle;
        };

        let worker = Arc::clone(&shared);
        match thread::Builder::new()
            .name("allice-sidecar".to_owned())
            .spawn(move || supervise(worker, core_dir))
        {
            Ok(join) => {
                *handle.thread.lock().unwrap_or_else(PoisonError::into_inner) = Some(join);
            }
            Err(error) => shared.set(
                SidecarState::Error,
                None,
                0,
                format!("could not start the sidecar supervisor: {error}"),
            ),
        }
        handle
    }

    /// Current state, as served by the `sidecar_status` command.
    pub fn status(&self) -> SidecarStatus {
        self.shared.snapshot()
    }

    /// Current port, as served by the `get_sidecar_port` command.
    pub fn port(&self) -> Option<u16> {
        self.shared.snapshot().port
    }

    /// Stops the sidecar and blocks until the supervisor has reaped it.
    ///
    /// Idempotent: `RunEvent::Exit` calls it explicitly and [`Drop`] calls it again.
    pub fn shutdown(&self) {
        self.shared.stop.store(true, Ordering::SeqCst);
        let worker = self
            .thread
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(worker) = worker {
            let _ = worker.join();
        }
    }
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// Reports the loopback port, or `None` while the sidecar is starting or restarting.
#[tauri::command]
pub fn get_sidecar_port(sidecar: State<'_, Sidecar>) -> Option<u16> {
    sidecar.port()
}

/// Reports the full supervisor state (also pushed through [`EVENT_NAME`]).
#[tauri::command]
pub fn sidecar_status(sidecar: State<'_, Sidecar>) -> SidecarStatus {
    sidecar.status()
}

// ---------------------------------------------------------------------------------------------
// Supervisor
// ---------------------------------------------------------------------------------------------

fn supervise(shared: Arc<Shared>, core_dir: PathBuf) {
    let mut attempts: u32 = 0;

    loop {
        if shared.stopping() {
            break;
        }
        shared.set(
            SidecarState::Starting,
            None,
            attempts,
            "starting allice-core".to_owned(),
        );

        let mut session = match Session::start(&shared, &core_dir) {
            Ok(session) => {
                attempts = 0;
                shared.set(
                    SidecarState::Connected,
                    Some(session.port),
                    attempts,
                    format!("allice-core ready on 127.0.0.1:{}", session.port),
                );
                session
            }
            Err(failure) => {
                if shared.stopping() {
                    break;
                }
                attempts += 1;
                if attempts > MAX_RESTART_ATTEMPTS {
                    shared.set(
                        SidecarState::Error,
                        None,
                        attempts,
                        format!("allice-core is unavailable: {failure}"),
                    );
                    return;
                }
                shared.set(
                    SidecarState::Reconnecting,
                    None,
                    attempts,
                    format!("{failure}; restarting ({attempts}/{MAX_RESTART_ATTEMPTS})"),
                );
                sleep_interruptibly(&shared, restart_delay(attempts));
                continue;
            }
        };

        // `None` means "we asked it to stop"; anything else is a crash to recover from.
        let exit = session.watch(&shared);
        drop(session);

        let Some(reason) = exit else { break };
        if shared.stopping() {
            break;
        }

        attempts += 1;
        if attempts > MAX_RESTART_ATTEMPTS {
            shared.set(
                SidecarState::Error,
                None,
                attempts,
                format!("allice-core kept stopping: {reason}"),
            );
            return;
        }
        shared.set(
            SidecarState::Reconnecting,
            None,
            attempts,
            format!("{reason}; restarting ({attempts}/{MAX_RESTART_ATTEMPTS})"),
        );
        sleep_interruptibly(&shared, restart_delay(attempts));
    }

    shared.set(
        SidecarState::Stopped,
        None,
        attempts,
        "allice-core stopped".to_owned(),
    );
}

/// One child process and everything needed to end it again.
struct Session {
    child: Child,
    /// `None` when the job object could not be created; the process tree then relies on
    /// `Child::kill()` plus the `taskkill` fallback.
    job: Option<Job>,
    port: u16,
    stderr_tail: Arc<Mutex<String>>,
}

impl Session {
    fn start(shared: &Shared, core_dir: &Path) -> Result<Self, String> {
        let mut child = spawn(core_dir)?;
        let job = Job::assign(&child);
        let stderr_tail = capture_stderr(&mut child);
        let mut clock = StartupClock::new();

        let port = match read_port(&mut child, shared, &mut clock) {
            Ok(port) => port,
            Err(error) => {
                abandon(&mut child, job.as_ref());
                return Err(format!("{error}{}", stderr_suffix(&stderr_tail)));
            }
        };
        if let Err(error) = wait_until_healthy(&mut child, shared, port, &mut clock) {
            abandon(&mut child, job.as_ref());
            return Err(format!("{error}{}", stderr_suffix(&stderr_tail)));
        }

        Ok(Self {
            child,
            job,
            port,
            stderr_tail,
        })
    }

    /// Blocks while the sidecar runs; returns `None` on a deliberate stop, or the reason it
    /// disappeared.
    fn watch(&mut self, shared: &Shared) -> Option<String> {
        let mut last_probe = Instant::now();
        let mut failures = 0u32;

        loop {
            if shared.stopping() {
                return None;
            }
            thread::sleep(PROCESS_POLL);

            match self.child.try_wait() {
                Ok(Some(status)) => {
                    return Some(format!(
                        "allice-core exited ({status}){}",
                        stderr_suffix(&self.stderr_tail)
                    ));
                }
                Ok(None) => {}
                Err(error) => return Some(format!("could not poll allice-core: {error}")),
            }

            if last_probe.elapsed() >= HEALTH_INTERVAL {
                last_probe = Instant::now();
                match probe_health(self.port, PROBE_TIMEOUT) {
                    Ok(200) => failures = 0,
                    other => {
                        failures += 1;
                        if failures >= MAX_HEALTH_FAILURES {
                            let detail = match other {
                                Ok(code) => format!("/health answered HTTP {code}"),
                                Err(error) => error,
                            };
                            return Some(format!(
                                "allice-core stopped answering health checks ({detail})"
                            ));
                        }
                    }
                }
            }
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        // Terminating the job kills `python.exe` too; `Child::kill()` alone would only reap
        // the `uv` launcher and leave the interpreter behind.
        if let Some(job) = self.job.take() {
            job.terminate();
        } else {
            kill_tree_fallback(self.child.id());
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Kills the child (and, when it was not assigned to a job, its descendants) and reaps it.
fn abandon(child: &mut Child, job: Option<&Job>) {
    if let Some(job) = job {
        job.terminate();
    } else {
        kill_tree_fallback(child.id());
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Tells the core that stdin is the parent-liveness pipe (see [`spawn`]).
const PARENT_PIPE_ENV: &str = "ALLICE_PARENT_PIPE";

fn spawn(core_dir: &Path) -> Result<Child, String> {
    let mut command = Command::new("uv");
    command
        .args(ENTRY_ARGS)
        .current_dir(core_dir)
        // A pipe nobody writes to: it stays open exactly as long as this process (the write end
        // lives in `Child` until it is dropped), so when the shell dies in any way — Ctrl+C on
        // `tauri dev`, a crash, SIGKILL — the core reads EOF and shuts itself down. Covers the
        // exits that skip `RunEvent::Exit`; on Windows the job object already does this.
        .stdin(Stdio::piped())
        .env(PARENT_PIPE_ENV, "1")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);
    // Its own group, so `kill_tree_fallback` can reach `python` behind `uv` with one signal.
    #[cfg(unix)]
    command.process_group(0);

    command.spawn().map_err(|error| {
        format!(
            "could not launch `uv run python -m allice_core.main` in {}: {error}",
            core_dir.display()
        )
    })
}

/// Waits for the `ALICE_PORT=<n>` line on stdout.
fn read_port(child: &mut Child, shared: &Shared, clock: &mut StartupClock) -> Result<u16, String> {
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "the sidecar has no stdout pipe".to_owned())?;
    let (sender, receiver) = mpsc::channel::<u16>();

    thread::Builder::new()
        .name("allice-sidecar-stdout".to_owned())
        .spawn(move || {
            // Keep draining after the handshake: a full stdout pipe would block the child.
            let mut sent = false;
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { continue };
                if sent {
                    continue;
                }
                if let Some(port) = parse_port_line(&line) {
                    sent = sender.send(port).is_ok();
                }
            }
        })
        .map_err(|error| format!("could not read the sidecar stdout: {error}"))?;

    loop {
        if shared.stopping() {
            return Err("shutdown requested while waiting for the port".to_owned());
        }
        if clock.expired() {
            return Err(format!(
                "no {PORT_MARKER} handshake within {}s",
                CONNECT_CEILING.as_secs()
            ));
        }

        match receiver.recv_timeout(clock.remaining().min(PROCESS_POLL)) {
            Ok(port) => return Ok(port),
            Err(RecvTimeoutError::Timeout) => {
                clock.note_if_slow(shared);
                if let Ok(Some(status)) = child.try_wait() {
                    return Err(format!(
                        "the sidecar exited before its port handshake ({status})"
                    ));
                }
            }
            Err(RecvTimeoutError::Disconnected) => {
                return Err("the sidecar closed stdout before the port handshake".to_owned());
            }
        }
    }
}

/// Drains stderr into a one-line tail for failure details.
///
/// Drained (never inherited) on purpose: an undrained pipe would eventually block the child,
/// and a GUI build has no console to inherit anyway.
fn capture_stderr(child: &mut Child) -> Arc<Mutex<String>> {
    let tail = Arc::new(Mutex::new(String::new()));
    let Some(stderr) = child.stderr.take() else {
        return tail;
    };
    let destination = Arc::clone(&tail);

    let _ = thread::Builder::new()
        .name("allice-sidecar-stderr".to_owned())
        .spawn(move || {
            for line in BufReader::new(stderr).lines() {
                let Ok(line) = line else { continue };
                let line = line.trim();
                if line.is_empty() {
                    continue;
                }
                let mut guard = destination.lock().unwrap_or_else(PoisonError::into_inner);
                guard.clear();
                guard.push_str(line);
            }
        });
    tail
}

fn stderr_suffix(tail: &Arc<Mutex<String>>) -> String {
    let line = tail.lock().unwrap_or_else(PoisonError::into_inner).clone();
    if line.is_empty() {
        String::new()
    } else {
        let line: String = line.chars().take(240).collect();
        format!(" [last stderr line: {line}]")
    }
}

/// Polls `/health` until it answers 200 or the start ceiling is reached.
fn wait_until_healthy(
    child: &mut Child,
    shared: &Shared,
    port: u16,
    clock: &mut StartupClock,
) -> Result<(), String> {
    loop {
        if shared.stopping() {
            return Err("shutdown requested during startup".to_owned());
        }
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!("the sidecar exited during startup ({status})"));
        }

        let outcome = match probe_health(port, PROBE_TIMEOUT) {
            Ok(200) => return Ok(()),
            Ok(code) => format!("/health answered HTTP {code}"),
            Err(error) => error,
        };

        if clock.expired() {
            return Err(format!(
                "the sidecar was not healthy within {}s ({outcome})",
                CONNECT_CEILING.as_secs()
            ));
        }
        clock.note_if_slow(shared);
        sleep_interruptibly(shared, STARTUP_PROBE_INTERVAL);
    }
}

/// The two startup deadlines: the 5 s target and the 20 s hard ceiling.
struct StartupClock {
    started: Instant,
    deadline: Instant,
    slow_noted: bool,
}

impl StartupClock {
    fn new() -> Self {
        let started = Instant::now();
        Self {
            started,
            deadline: started + CONNECT_CEILING,
            slow_noted: false,
        }
    }

    fn expired(&self) -> bool {
        Instant::now() >= self.deadline
    }

    fn remaining(&self) -> Duration {
        self.deadline.saturating_duration_since(Instant::now())
    }

    /// After the 5 s target, says so in the UI instead of pretending nothing is happening.
    fn note_if_slow(&mut self, shared: &Shared) {
        if self.slow_noted || self.started.elapsed() < CONNECT_BUDGET {
            return;
        }
        self.slow_noted = true;
        shared.set(
            SidecarState::Starting,
            None,
            shared.snapshot().restarts,
            "allice-core is still starting (the first launch loads the AI stack)".to_owned(),
        );
    }
}

fn restart_delay(attempt: u32) -> Duration {
    let exponent = attempt.saturating_sub(1).min(8);
    RESTART_BASE_DELAY
        .saturating_mul(1u32 << exponent)
        .min(RESTART_MAX_DELAY)
}

fn sleep_interruptibly(shared: &Shared, total: Duration) {
    let slice = Duration::from_millis(50);
    let mut remaining = total;
    while remaining > Duration::ZERO && !shared.stopping() {
        let step = remaining.min(slice);
        thread::sleep(step);
        remaining = remaining.saturating_sub(step);
    }
}

/// Parses the one protocol line printed on stdout.
pub fn parse_port_line(line: &str) -> Option<u16> {
    let value = line.trim().strip_prefix(PORT_MARKER)?;
    value.trim().parse::<u16>().ok().filter(|port| *port != 0)
}

/// Hand-rolled `GET /health` probe against the loopback sidecar.
///
/// The request is a bodiless GET on 127.0.0.1, so an HTTP client (plus its TLS and async
/// runtime tree) would add dependencies and build time without adding correctness. The status
/// line is all the supervisor needs.
pub fn probe_health(port: u16, timeout: Duration) -> Result<u16, String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, timeout)
        .map_err(|error| format!("connect to 127.0.0.1:{port} failed: {error}"))?;
    stream
        .set_read_timeout(Some(timeout))
        .map_err(|error| format!("could not set the probe read timeout: {error}"))?;
    stream
        .set_write_timeout(Some(timeout))
        .map_err(|error| format!("could not set the probe write timeout: {error}"))?;
    stream
        .write_all(
            b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: application/json\r\nConnection: close\r\n\r\n",
        )
        .map_err(|error| format!("could not send the health probe: {error}"))?;

    let mut status_line = String::new();
    BufReader::new(stream)
        .read_line(&mut status_line)
        .map_err(|error| format!("no answer to the health probe: {error}"))?;
    parse_status_line(&status_line)
}

fn parse_status_line(line: &str) -> Result<u16, String> {
    let mut parts = line.split_whitespace();
    let version = parts.next().unwrap_or_default();
    let code = parts.next().and_then(|value| value.parse::<u16>().ok());
    match (version.starts_with("HTTP/1."), code) {
        (true, Some(code)) => Ok(code),
        _ => Err(format!("unexpected health response: {:?}", line.trim())),
    }
}

// ---------------------------------------------------------------------------------------------
// Layout resolution
// ---------------------------------------------------------------------------------------------

fn core_dir_candidates() -> Vec<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Some(value) = std::env::var_os(CORE_DIR_ENV) {
        let value = PathBuf::from(value);
        if !value.as_os_str().is_empty() {
            candidates.push(value);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            // `src-tauri/target/{debug,release}/allice.exe` → `<repo>/core` (dev + no-bundle).
            candidates.push(dir.join("..").join("..").join("..").join("core"));
            // A future layout that ships `core/` next to the executable.
            candidates.push(dir.join("core"));
        }
    }
    // Backstop for anything started from an unexpected working directory.
    candidates.push(
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("core"),
    );
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("core"));
    }
    candidates
}

fn resolve_core_dir(candidates: impl IntoIterator<Item = PathBuf>) -> Option<PathBuf> {
    candidates.into_iter().find(|dir| looks_like_core_dir(dir))
}

fn looks_like_core_dir(dir: &Path) -> bool {
    dir.join("allice_core").join("main.py").is_file() && dir.join("pyproject.toml").is_file()
}

// ---------------------------------------------------------------------------------------------
// Windows job object
// ---------------------------------------------------------------------------------------------

/// Last-resort tree kill for the (unlikely) case where no job object could be created.
///
/// `taskkill /T` follows parent links, so it covers `uv` → `python.exe` while the launcher is
/// still alive. It is never used when a job object exists (the job is strictly better).
fn kill_tree_fallback(pid: u32) {
    #[cfg(windows)]
    {
        let mut command = Command::new("taskkill");
        command
            .arg("/PID")
            .arg(pid.to_string())
            .args(["/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW);
        let _ = command.status();
    }
    #[cfg(unix)]
    {
        // `spawn` made the child a group leader, so its pid is the group id. SIGTERM first so
        // `uv` and uvicorn shut down cleanly, then SIGKILL whatever is still there.
        let group = pid as libc::pid_t;
        // SAFETY: plain syscalls on a process group this module created; no memory involved.
        unsafe { libc::killpg(group, libc::SIGTERM) };
        for _ in 0..UNIX_GROUP_GRACE_POLLS {
            if unsafe { libc::killpg(group, 0) } != 0 {
                return;
            }
            thread::sleep(UNIX_GROUP_GRACE_STEP);
        }
        unsafe { libc::killpg(group, libc::SIGKILL) };
    }
}

/// How long [`kill_tree_fallback`] waits for a clean group exit before SIGKILL (10 × 50 ms).
#[cfg(unix)]
const UNIX_GROUP_GRACE_POLLS: u32 = 10;
#[cfg(unix)]
const UNIX_GROUP_GRACE_STEP: Duration = Duration::from_millis(50);

#[cfg(windows)]
mod job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    /// A kill-on-close job object holding one sidecar process tree.
    pub struct Job {
        handle: HANDLE,
    }

    // SAFETY: a job object handle is a kernel handle with no thread affinity; every Win32 call
    // below is thread-safe, and the handle is owned by exactly one `Job`.
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    impl Job {
        /// Creates a kill-on-close job and moves `child` (and later its descendants) into it.
        ///
        /// Returns `None` when any step fails; the caller then falls back to a plain kill.
        pub fn assign(child: &Child) -> Option<Self> {
            // SAFETY: unnamed job, default security attributes; the handle is null-checked.
            let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if handle.is_null() {
                return None;
            }
            let job = Self { handle };
            if !job.limit_kill_on_close() {
                return None;
            }

            // SAFETY: the job handle is valid (owned by `job`) and the child handle is valid
            // for as long as `child` is alive; `as_raw_handle` does not take ownership.
            let assigned =
                unsafe { AssignProcessToJobObject(job.handle, child.as_raw_handle() as HANDLE) };
            if assigned == 0 {
                return None;
            }
            Some(job)
        }

        fn limit_kill_on_close(&self) -> bool {
            // SAFETY: all-zero is the documented "no limits" value of this struct; only the
            // limit flags are then set.
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            // SAFETY: `info` outlives the call and its size matches the class passed.
            unsafe {
                SetInformationJobObject(
                    self.handle,
                    JobObjectExtendedLimitInformation,
                    std::ptr::from_ref(&info).cast::<c_void>(),
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                ) != 0
            }
        }

        /// Terminates every process in the job.
        pub fn terminate(&self) {
            // SAFETY: the handle is valid for the lifetime of `self`.
            unsafe {
                TerminateJobObject(self.handle, 1);
            }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            // SAFETY: created by `CreateJobObjectW` and closed exactly once, here.
            unsafe {
                CloseHandle(self.handle);
            }
        }
    }
}

#[cfg(not(windows))]
mod job {
    use std::process::Child;

    /// No job objects here: `kill_tree_fallback` stops the child's process group instead.
    pub struct Job;

    impl Job {
        pub fn assign(_child: &Child) -> Option<Self> {
            None
        }

        pub fn terminate(&self) {}
    }
}

use job::Job;

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;
    use std::net::TcpListener;

    /// `uv` → `python` is a two-level tree; killing only the direct child would orphan the
    /// grandchild. `sh` stands in for `uv` and `sleep` for `python`.
    #[cfg(unix)]
    #[test]
    fn the_group_kill_reaches_grandchildren() {
        let mut child = Command::new("sh")
            .args(["-c", "sleep 30 & echo $!; wait"])
            .stdout(Stdio::piped())
            .process_group(0)
            .spawn()
            .expect("sh should start");
        let mut line = String::new();
        BufReader::new(child.stdout.take().unwrap()).read_line(&mut line).unwrap();
        let grandchild: libc::pid_t = line.trim().parse().expect("sh prints the sleep pid");

        kill_tree_fallback(child.id());
        let _ = child.wait();

        // Reaped by init once orphaned-and-killed; give it a moment.
        let deadline = Instant::now() + Duration::from_secs(2);
        while unsafe { libc::kill(grandchild, 0) } == 0 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(20));
        }
        assert_ne!(
            unsafe { libc::kill(grandchild, 0) },
            0,
            "the grandchild outlived the group kill"
        );
    }

    #[test]
    fn the_port_marker_is_the_documented_one() {
        // Shared contract with `core/allice_core/main.py`; a rename there needs a rename here.
        assert_eq!(PORT_MARKER, "ALICE_PORT=");
        assert_eq!(parse_port_line("ALICE_PORT=49277"), Some(49277));
        assert_eq!(parse_port_line("  ALICE_PORT=1234  \r\n"), Some(1234));
    }

    #[test]
    fn only_a_real_port_is_accepted() {
        assert_eq!(parse_port_line("ALICE_PORT="), None);
        assert_eq!(parse_port_line("ALICE_PORT=0"), None);
        assert_eq!(parse_port_line("ALICE_PORT=70000"), None);
        assert_eq!(parse_port_line("ALICE_PORT=abc"), None);
        assert_eq!(parse_port_line("listening on ALICE_PORT=1"), None);
        assert_eq!(parse_port_line("INFO something else"), None);
        assert_eq!(parse_port_line(""), None);
    }

    #[test]
    fn restart_backoff_grows_but_stays_capped() {
        assert_eq!(restart_delay(1), RESTART_BASE_DELAY);
        assert_eq!(restart_delay(2), RESTART_BASE_DELAY * 2);
        assert_eq!(restart_delay(3), RESTART_BASE_DELAY * 4);
        assert_eq!(restart_delay(99), RESTART_MAX_DELAY);
        // Attempt 0 is not a real case, but it must not panic or shrink the delay.
        assert_eq!(restart_delay(0), RESTART_BASE_DELAY);
    }

    #[test]
    fn the_health_probe_returns_the_status_code() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = [0u8; 256];
            let _ = socket.read(&mut request);
            socket
                .write_all(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}",
                )
                .unwrap();
        });

        assert_eq!(probe_health(port, Duration::from_secs(2)), Ok(200));
        server.join().unwrap();
    }

    #[test]
    fn the_health_probe_reports_non_200_answers() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = [0u8; 256];
            let _ = socket.read(&mut request);
            socket
                .write_all(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n")
                .unwrap();
        });

        assert_eq!(probe_health(port, Duration::from_secs(2)), Ok(503));
        server.join().unwrap();
    }

    #[test]
    fn a_closed_port_fails_the_probe_instead_of_hanging() {
        // Bind and drop, so the port is (almost certainly) free but definitely not served.
        let port = {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            listener.local_addr().unwrap().port()
        };
        assert!(probe_health(port, Duration::from_millis(300)).is_err());
    }

    #[test]
    fn unexpected_health_responses_are_rejected() {
        assert_eq!(parse_status_line("HTTP/1.1 200 OK\r\n"), Ok(200));
        assert!(parse_status_line("").is_err());
        assert!(parse_status_line("garbage\r\n").is_err());
    }

    #[test]
    fn the_core_directory_is_found_by_its_entrypoint() {
        let root = std::env::temp_dir().join(format!("allice-core-test-{}", std::process::id()));
        let core = root.join("core");
        std::fs::create_dir_all(core.join("allice_core")).unwrap();
        std::fs::write(core.join("allice_core").join("main.py"), "").unwrap();
        std::fs::write(core.join("pyproject.toml"), "").unwrap();

        let resolved = resolve_core_dir([
            root.join("missing"),
            core.clone(),
            root.join("also-missing"),
        ]);
        assert_eq!(resolved.as_deref(), Some(core.as_path()));

        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_directory_without_the_entrypoint_is_not_a_core_directory() {
        let root =
            std::env::temp_dir().join(format!("allice-core-test-empty-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        assert_eq!(resolve_core_dir([root.clone()]), None);
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_status_payload_is_camel_case_for_the_frontend() {
        let status = SidecarStatus {
            state: SidecarState::Connected,
            port: Some(4321),
            restarts: 0,
            detail: "ready".to_owned(),
        };
        let json = serde_json::to_value(&status).unwrap();
        assert_eq!(json["state"], "connected");
        assert_eq!(json["port"], 4321);
        assert_eq!(json["restarts"], 0);
        assert_eq!(json["detail"], "ready");

        let states = [
            (SidecarState::Starting, "starting"),
            (SidecarState::Connected, "connected"),
            (SidecarState::Reconnecting, "reconnecting"),
            (SidecarState::Error, "error"),
            (SidecarState::Stopped, "stopped"),
        ];
        for (state, expected) in states {
            assert_eq!(serde_json::to_value(state).unwrap(), expected);
        }
    }

    #[cfg(windows)]
    #[test]
    fn the_console_window_flag_is_create_no_window() {
        assert_eq!(CREATE_NO_WINDOW, 0x0800_0000);
    }

    /// The supervisor and its commands must stay wired into `main.rs`; an unregistered command
    /// would leave the frontend without a port, with no error anywhere.
    #[test]
    fn the_commands_and_supervisor_are_registered() {
        let source = include_str!("main.rs");
        assert!(source.contains("sidecar::get_sidecar_port,"));
        assert!(source.contains("sidecar::sidecar_status"));
        assert!(source.contains("sidecar::Sidecar::start"));
        assert!(source.contains("sidecar::Sidecar"));
    }
}
