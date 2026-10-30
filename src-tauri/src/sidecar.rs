//! Supervision of the Python sidecar (`allice-core`).
//!
//! One supervisor thread owns the whole lifecycle, so there is no state to race on:
//!
//! 1. spawn the sidecar — `uv run python -m allice_core.main` with `core/` as the working directory
//!    in a **debug** build, `<resource_dir>/sidecar/allice-core.exe` (the frozen onedir tree) in a
//!    **release** build — with `CREATE_NO_WINDOW`, so the console never flashes on Windows;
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
//! which plain `Child::kill()` cannot do.
//!
//! The job also carries `JOB_OBJECT_LIMIT_BREAKAWAY_OK`, and that flag moves nothing by itself: it
//! only *permits* a child to leave, and a child leaves only when its own `CreateProcess` asks with
//! `CREATE_BREAKAWAY_FROM_JOB`. Exactly one caller asks — `allice_core.control.apps._spawn` — so an
//! application a task opened (the person's document) outlives a sidecar restart, while everything
//! else the sidecar starts (`uv`, `python.exe`, the skill sandbox child) still dies with the job.
//! `JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK` is deliberately not set: it would let every descendant
//! escape without asking (R-009).
//!
//! Windows note: a clean uvicorn shutdown exits with code **3** (it re-raises the captured
//! `SIGBREAK`), so an exit code is never used as a crash signal. Only "the process is gone
//! while we did not ask it to stop" triggers a restart.

use std::ffi::{OsStr, OsString};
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
#[cfg(not(debug_assertions))]
use tauri::path::BaseDirectory;
#[cfg(not(debug_assertions))]
use tauri::Manager;
use tauri::{AppHandle, Emitter, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

/// Environment override for the directory holding `allice_core/` (tests, alternate checkouts).
///
/// Debug builds only: the installed build runs its own bundle and never reads a checkout.
#[cfg(debug_assertions)]
pub const CORE_DIR_ENV: &str = "ALLICE_CORE_DIR";

/// Where the bundled sidecar lives inside the resource directory.
///
/// `tauri.conf.json`'s `bundle.resources` maps `../core/dist-sidecar/allice-core/` to `sidecar/`,
/// so `$RESOURCE/sidecar/allice-core.exe` is the onedir tree's executable (R-005).
///
/// Only the release branch and the tests read it; a dev build compiles the constant in and never
/// uses it, which is the one reason `dead_code` is allowed there.
#[cfg_attr(debug_assertions, allow(dead_code))]
pub const SIDECAR_EXE_RESOURCE: &str = "sidecar/allice-core.exe";

/// Resource directory that holds the VAD graph (`assets/vad/silero_vad.onnx`).
#[cfg_attr(debug_assertions, allow(dead_code))]
pub const ASSETS_RESOURCE: &str = "assets";

/// Environment override the Python side reads to locate `assets/vad`.
///
/// Mirrors `ASSETS_DIR_ENV` in `core/allice_core/voice/assets.py`: `asset_roots()` ends with
/// `Path(__file__).parents[3] / "assets"`, which points inside the frozen bundle, so the release
/// spawn hands the real resource directory over instead of changing Python (R-017).
pub const ASSETS_DIR_ENV: &str = "ALLICE_ASSETS_DIR";

/// Where a drop-in CUDA payload lives inside the resource directory.
///
/// The installer cannot carry the 2.4 GB `nvidia/` tree (R-020), so a local copy can simply be
/// dropped into the install directory as `payload/<version>/…`; a hosted payload is reached by
/// setting [`PAYLOAD_SOURCE_ENV`] before launch instead. Nothing ships there by default.
#[cfg_attr(debug_assertions, allow(dead_code))]
pub const PAYLOAD_RESOURCE: &str = "payload";

/// Environment override the Python side reads to find the CUDA payload (an `https://` base URL or
/// a filesystem path).
///
/// Mirrors `PAYLOAD_SOURCE_ENV` in `core/allice_core/voice/payload.py`. The release spawn always
/// sets it — an inherited non-empty value wins, otherwise `<resource_dir>/payload` — so a packaged
/// build has a discoverable source with no URL compiled in. A dev build leaves it alone: the
/// checkout falls back to `core/dist-payload` on its own.
pub const PAYLOAD_SOURCE_ENV: &str = "ALLICE_PAYLOAD_SOURCE";

/// Handshake prefix printed by `allice_core.main`; the contract is shared with Python.
pub const PORT_MARKER: &str = "ALICE_PORT=";

/// Tauri event emitted on every supervisor state change.
pub const EVENT_NAME: &str = "allice://sidecar-state";

/// Arguments after `uv`; the entrypoint is also documented in `core/README.md`.
#[cfg(debug_assertions)]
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

        // A debug build needs the checkout; a release build resolves its own resources at spawn
        // time and must not look for `core/` at all.
        #[cfg(debug_assertions)]
        let core_dir = match resolve_core_dir(core_dir_candidates()) {
            Some(dir) => Some(dir),
            None => {
                shared.set(
                    SidecarState::Error,
                    None,
                    0,
                    format!(
                        "could not find the sidecar sources (allice_core/main.py); set {CORE_DIR_ENV} to <repo>/core"
                    ),
                );
                return handle;
            }
        };
        #[cfg(not(debug_assertions))]
        let core_dir: Option<PathBuf> = None;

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

fn supervise(shared: Arc<Shared>, core_dir: Option<PathBuf>) {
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

        let mut session = match Session::start(&shared, core_dir.as_deref()) {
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
    fn start(shared: &Shared, core_dir: Option<&Path>) -> Result<Self, String> {
        let mut child = spawn(&shared.app, core_dir)?;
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

/// Launches the sidecar for this build shape.
///
/// Two branches, and the dev one is deliberately untouched (R-005): a debug build runs the
/// checkout through `uv`, exactly as before, while a release build runs the frozen onedir tree the
/// installer copied into the resource directory.
fn spawn(app: &AppHandle, core_dir: Option<&Path>) -> Result<Child, String> {
    #[cfg(debug_assertions)]
    let mut command = {
        let _ = app; // the dev branch never resolves a resource
        dev_command(core_dir)?
    };
    #[cfg(not(debug_assertions))]
    let mut command = {
        // The installed build never reads a checkout, and it has no fallback: a missing resource
        // is fatal and names the path it looked for.
        let _ = core_dir;
        let exe = app
            .path()
            .resolve(SIDECAR_EXE_RESOURCE, BaseDirectory::Resource)
            .map_err(|error| {
                format!("could not resolve the bundled sidecar ({SIDECAR_EXE_RESOURCE}): {error}")
            })?;
        let assets = app
            .path()
            .resolve(ASSETS_RESOURCE, BaseDirectory::Resource)
            .map_err(|error| {
                format!("could not resolve the bundled assets ({ASSETS_RESOURCE}): {error}")
            })?;
        let payload = app
            .path()
            .resolve(PAYLOAD_RESOURCE, BaseDirectory::Resource)
            .map_err(|error| {
                format!("could not resolve the bundled payload root ({PAYLOAD_RESOURCE}): {error}")
            })?;
        // Read once per (re)start: an inherited source (a hosted payload, or a directory the
        // person pointed at) wins, and the install directory is the fallback a local copy can use.
        let source = payload_source(std::env::var_os(PAYLOAD_SOURCE_ENV), &payload);
        bundled_command(&exe, &assets, &source)
    };

    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);

    command.spawn().map_err(|error| {
        format!(
            "could not launch allice-core ({}): {error}",
            command.get_program().to_string_lossy()
        )
    })
}

/// The dev command: `uv run python -m allice_core.main` with `core/` as the working directory.
///
/// Kept separate from [`spawn`] so the test can pin the argv and the working directory without a
/// live `uv`.
#[cfg(debug_assertions)]
fn dev_command(core_dir: Option<&Path>) -> Result<Command, String> {
    let dir = core_dir.ok_or_else(|| {
        format!("could not find the sidecar sources (allice_core/main.py); set {CORE_DIR_ENV} to <repo>/core")
    })?;
    let mut command = Command::new("uv");
    command.args(ENTRY_ARGS).current_dir(dir);
    Ok(command)
}

/// The release command: the bundled onedir executable, with `ALLICE_ASSETS_DIR` pointing at the
/// shipped `assets/` tree and `ALLICE_PAYLOAD_SOURCE` at the payload root [`payload_source`]
/// resolved.
///
/// `ALLICE_DATA_DIR` is deliberately **not** set: the Python side would honour it and the Rust
/// settings store would not, so the two processes would read different documents (R-006).
///
/// Kept separate from [`spawn`] so the test can pin the program and the environment without an
/// `AppHandle`; in a debug build the release branch is compiled out, which is the only reason the
/// function is allowed to be unused there.
#[cfg_attr(debug_assertions, allow(dead_code))]
fn bundled_command(exe: &Path, assets: &Path, source: &OsStr) -> Command {
    let mut command = Command::new(exe);
    command.env(ASSETS_DIR_ENV, assets);
    command.env(PAYLOAD_SOURCE_ENV, source);
    command
}

/// The payload source the release spawn hands over: an inherited non-empty value wins, otherwise
/// the install directory's `payload/`.
///
/// Whitespace counts as unset, exactly like `payload.payload_source()` on the Python side, so the
/// two processes cannot disagree about whether a source was configured. Kept pure and separate so
/// the rule is pinned by a test rather than inferred from `spawn`, which needs an `AppHandle`.
#[cfg_attr(debug_assertions, allow(dead_code))]
fn payload_source(inherited: Option<OsString>, bundled: &Path) -> OsString {
    inherited
        .filter(|value| !value.to_string_lossy().trim().is_empty())
        .unwrap_or_else(|| bundled.as_os_str().to_os_string())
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
// Layout resolution (debug builds only: the installed build ships its own tree)
// ---------------------------------------------------------------------------------------------

#[cfg(debug_assertions)]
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

#[cfg(debug_assertions)]
fn resolve_core_dir(candidates: impl IntoIterator<Item = PathBuf>) -> Option<PathBuf> {
    candidates.into_iter().find(|dir| looks_like_core_dir(dir))
}

#[cfg(debug_assertions)]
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
    #[cfg(not(windows))]
    {
        let _ = pid;
    }
}

#[cfg(windows)]
mod job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT, JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    // Only the test reads the limits back; the production path writes them.
    #[cfg(test)]
    use windows_sys::Win32::System::JobObjects::QueryInformationJobObject;

    /// The limits this supervisor's job is created with.
    ///
    /// `KILL_ON_JOB_CLOSE` is what makes the tree die with Allice. `BREAKAWAY_OK` only *allows* a
    /// child to leave: no process moves by itself, and the only caller that asks is
    /// `allice_core.control.apps._spawn`, with `CREATE_BREAKAWAY_FROM_JOB`. Without the permission
    /// that call fails with `ERROR_ACCESS_DENIED`, which is why the Rust side has to grant it
    /// before the Python side can use it (R-009).
    ///
    /// `SILENT_BREAKAWAY_OK` (0x1000) must never join these flags: it would move every descendant
    /// out of the job without asking, and "nothing outlives Allice" would stop being true.
    const LIMIT_FLAGS: JOB_OBJECT_LIMIT =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;

    /// A kill-on-close job object holding one sidecar process tree.
    pub struct Job {
        handle: HANDLE,
    }

    // SAFETY: a job object handle is a kernel handle with no thread affinity; every Win32 call
    // below is thread-safe, and the handle is owned by exactly one `Job`.
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    impl Job {
        /// Creates a job with [`LIMIT_FLAGS`] and moves `child` (and later its descendants) into it.
        ///
        /// Returns `None` when any step fails; the caller then falls back to a plain kill.
        pub fn assign(child: &Child) -> Option<Self> {
            let job = Self::create()?;

            // SAFETY: the job handle is valid (owned by `job`) and the child handle is valid
            // for as long as `child` is alive; `as_raw_handle` does not take ownership.
            let assigned =
                unsafe { AssignProcessToJobObject(job.handle, child.as_raw_handle() as HANDLE) };
            if assigned == 0 {
                return None;
            }
            Some(job)
        }

        /// Creates an unnamed job carrying [`LIMIT_FLAGS`], with no process assigned yet.
        ///
        /// Kept separate from [`Job::assign`] so a test can read back the limits the kernel
        /// actually holds, rather than re-reading the constant it was built from.
        fn create() -> Option<Self> {
            // SAFETY: unnamed job, default security attributes; the handle is null-checked.
            let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if handle.is_null() {
                return None;
            }
            let job = Self { handle };
            if !job.apply_limits() {
                return None;
            }
            Some(job)
        }

        fn apply_limits(&self) -> bool {
            // SAFETY: all-zero is the documented "no limits" value of this struct; only the
            // limit flags are then set.
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            info.BasicLimitInformation.LimitFlags = LIMIT_FLAGS;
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

        /// The limit flags the kernel reports for this job — the test's evidence, not a mirror.
        #[cfg(test)]
        fn limit_flags(&self) -> Option<JOB_OBJECT_LIMIT> {
            // SAFETY: all-zero is the documented "no limits" value; the call fills it in.
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            let mut written: u32 = 0;
            // SAFETY: `info` outlives the call and its size matches the class passed.
            let read = unsafe {
                QueryInformationJobObject(
                    self.handle,
                    JobObjectExtendedLimitInformation,
                    std::ptr::from_mut(&mut info).cast::<c_void>(),
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                    &mut written,
                )
            };
            (read != 0).then_some(info.BasicLimitInformation.LimitFlags)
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

    #[cfg(test)]
    mod tests {
        use super::*;

        /// Node 1.3 (a): the job still kills its tree, and now permits an explicit breakaway.
        ///
        /// The value is read back from the kernel with `QueryInformationJobObject`, so this fails
        /// if the flags are dropped on the way to `SetInformationJobObject` — not merely if the
        /// constant in this file is edited.
        #[test]
        fn the_job_limits_are_kill_on_close_plus_explicit_breakaway() {
            // Pinned to the documented bit values, so a wrong windows-sys constant cannot pass.
            assert_eq!(LIMIT_FLAGS, 0x0000_2800);

            let job = Job::create().expect("a job object must be creatable");
            let flags = job
                .limit_flags()
                .expect("the job's limits must be readable");

            assert_eq!(
                flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                "closing the job must still kill the tree"
            );
            assert_eq!(
                flags & JOB_OBJECT_LIMIT_BREAKAWAY_OK,
                JOB_OBJECT_LIMIT_BREAKAWAY_OK,
                "a child that asks (apps._spawn) must be allowed to leave"
            );
            assert_eq!(
                flags, LIMIT_FLAGS,
                "no other limit may be set: SILENT_BREAKAWAY_OK would move every descendant"
            );
            // The silent variant is 0x1000 and is deliberately absent (R-009).
            assert_eq!(flags & 0x1000, 0);
        }
    }
}

#[cfg(not(windows))]
mod job {
    use std::process::Child;

    /// No-op stand-in so the module stays portable (the app targets Windows only).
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

    /// Node 4.3: the **dev** spawn stays `uv run python -m allice_core.main` in `core/`.
    ///
    /// Pinned behaviourally (program, argv, working directory) rather than by grepping this file,
    /// so a future edit that changes the dev command — even a "harmless" extra flag — fails here.
    /// The release build has no checkout at all, which is why this test only exists in a debug one.
    #[cfg(debug_assertions)]
    #[test]
    fn the_dev_spawn_is_still_uv_run_in_the_core_directory() {
        let core = Path::new("C:/repo/core");
        let command = dev_command(Some(core)).expect("a core directory must produce a command");

        assert_eq!(command.get_program(), "uv");
        assert_eq!(
            command.get_args().collect::<Vec<_>>(),
            ["run", "python", "-m", "allice_core.main"],
            "the dev entrypoint is the module form documented in core/README.md"
        );
        assert_eq!(command.get_current_dir(), Some(core));
        // Nothing is injected into the dev environment: the checkout resolves its own assets,
        // data home and payload (`core/dist-payload`), exactly as it did before packaging existed.
        assert_eq!(command.get_envs().count(), 0);

        // A debug build without sources is still an error, not a silent release-style fallback.
        let error = dev_command(None).expect_err("no core directory must not produce a command");
        assert!(error.contains(CORE_DIR_ENV));
    }

    /// Node 4.3: the **release** spawn runs the bundled exe and sets only the two resource paths.
    ///
    /// The negative half matters as much as the positive one: adding `ALLICE_DATA_DIR` here would
    /// let Python and the Rust settings store read two different documents (R-006).
    #[test]
    fn the_bundled_spawn_sets_the_assets_dir_and_the_payload_source() {
        let exe = Path::new("C:/Program Files/Allice/sidecar/allice-core.exe");
        let assets = Path::new("C:/Program Files/Allice/assets");
        let source = OsString::from("C:/Program Files/Allice/payload");
        let command = bundled_command(exe, assets, &source);

        assert_eq!(command.get_program(), exe.as_os_str());
        assert_eq!(
            command.get_args().count(),
            0,
            "the frozen exe takes no arguments: it is its own entrypoint"
        );

        let envs: Vec<(String, Option<String>)> = command
            .get_envs()
            .map(|(key, value)| {
                (
                    key.to_string_lossy().into_owned(),
                    value.map(|value| value.to_string_lossy().into_owned()),
                )
            })
            .collect();
        assert_eq!(
            envs,
            vec![
                (
                    ASSETS_DIR_ENV.to_owned(),
                    Some(assets.display().to_string())
                ),
                (
                    PAYLOAD_SOURCE_ENV.to_owned(),
                    Some(source.to_string_lossy().into_owned())
                ),
            ],
            "only the VAD root and the payload source are overridden; the data home is left alone (R-006)"
        );

        // Named explicitly, because the count alone would not say *which* variable must stay out.
        assert!(
            envs.iter().all(|(key, _)| key != "ALLICE_DATA_DIR"),
            "the release spawn must never set ALLICE_DATA_DIR (R-006)"
        );
    }

    /// Node 4.3 (R-020): an inherited payload source wins, whitespace does not count, and the
    /// install directory is the fallback — the same rule `payload.payload_source()` applies.
    #[test]
    fn the_payload_source_prefers_an_inherited_value_and_falls_back_to_the_resource_dir() {
        let bundled = Path::new("C:/Program Files/Allice/payload");

        // A hosted payload (or a directory the person pointed at) is passed through verbatim.
        assert_eq!(
            payload_source(
                Some(OsString::from("https://payload.example/allice")),
                bundled
            ),
            OsString::from("https://payload.example/allice")
        );
        assert_eq!(
            payload_source(Some(OsString::from("D:/payload-cache")), bundled),
            OsString::from("D:/payload-cache")
        );

        // Empty and whitespace-only values mean "unset", exactly like the Python side.
        for unset in [
            OsString::from(""),
            OsString::from("   "),
            OsString::from("\t\r\n"),
        ] {
            assert_eq!(
                payload_source(Some(unset.clone()), bundled),
                bundled.as_os_str().to_os_string(),
                "{unset:?} must be treated as unset"
            );
        }
        assert_eq!(
            payload_source(None, bundled),
            bundled.as_os_str().to_os_string()
        );
    }

    /// Node 4.3: `tauri.conf.json` and the Rust constants describe the same bundle.
    ///
    /// The config is parsed, not grepped, so a malformed edit fails here instead of at
    /// `pnpm tauri build` time, and the resource target is checked against the path the release
    /// spawn resolves (`SIDECAR_EXE_RESOURCE`) — the two halves cannot drift apart silently.
    #[test]
    fn the_bundle_config_ships_the_sidecar_tree_and_the_vad_assets() {
        let config: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).expect("valid JSON");
        let bundle = &config["bundle"];

        assert_eq!(
            bundle["targets"],
            serde_json::json!(["nsis"]),
            "NSIS only: `targets: \"all\"` would also need the WiX toolset"
        );
        assert_eq!(
            bundle["windows"]["webviewInstallMode"]["type"], "embedBootstrapper",
            "the installer must not depend on a WebView2 download at install time"
        );
        assert_eq!(bundle["windows"]["nsis"]["installMode"], "currentUser");

        let resources = &bundle["resources"];
        assert_eq!(
            resources["../assets/vad"], "assets/vad",
            "the VAD graph the release spawn points ALLICE_ASSETS_DIR at"
        );

        // No `core/` **sources** ride along: the map has exactly these two entries, and neither
        // names the Python package tree. (The freeze tree under `dist-sidecar/` is the exe, not
        // sources — `allice_core` inside it is compiled into the PYZ.)
        let entries: Vec<(&str, &str)> = resources
            .as_object()
            .expect("the resource map is an object")
            .iter()
            .map(|(from, to)| {
                (
                    from.as_str(),
                    to.as_str().expect("every resource target is a string"),
                )
            })
            .collect();
        assert_eq!(
            entries.len(),
            2,
            "a third entry is a new thing in the bundle: {entries:?}"
        );
        for (from, to) in entries {
            assert!(
                !from.contains("allice_core") && !to.contains("allice_core"),
                "the bundle must carry no core/ sources: {from} -> {to}"
            );
            assert!(
                !from.contains("/src/") && !to.contains("/src/"),
                "the bundle must carry no frontend sources: {from} -> {to}"
            );
        }

        // The two halves of the contract: `$RESOURCE/sidecar/` + the exe name.
        let (directory, file) = SIDECAR_EXE_RESOURCE
            .split_once('/')
            .expect("the resource path is <dir>/<file>");
        assert_eq!(directory, "sidecar");
        assert_eq!(file, "allice-core.exe");
        assert_eq!(
            resources["../core/dist-sidecar/allice-core/"].as_str(),
            Some("sidecar/"),
            "the resource target must be the directory SIDECAR_EXE_RESOURCE resolves into"
        );
        assert_eq!(ASSETS_RESOURCE, "assets");
        assert_eq!(ASSETS_DIR_ENV, "ALLICE_ASSETS_DIR");
        assert_eq!(PAYLOAD_RESOURCE, "payload");
        assert_eq!(PAYLOAD_SOURCE_ENV, "ALLICE_PAYLOAD_SOURCE");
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
