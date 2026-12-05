//! Window lifecycle for the Allice shell.
//!
//! Only `chat` is declared in `tauri.conf.json`, so only `chat` exists before `setup` runs.
//! `settings`, `overlay` and `confirm` are created on demand: booting every window from the config
//! hurts startup time and runs into the known multi-monitor window bug (tauri#14019), which is
//! also why any further window must be created after them, one at a time. The avatar overlay is
//! the one window the shell asks for at startup — `setup` calls [`open_overlay_window`] right
//! after the tray — and it still goes through that same serialized path instead of a declaration
//! in the config, so the startup window is the click's window: same size, same anchor, same drag
//! machinery.

use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU64, Ordering};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use windows_sys::Win32::Foundation::HWND;
use windows_sys::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMNCRP_DISABLED, DWMWA_NCRENDERING_POLICY,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    GetClassNameW, GetForegroundWindow, GetWindowLongPtrW, GetWindowTextLengthW, GetWindowTextW,
    GetWindowThreadProcessId, IsWindow, IsWindowVisible, SetForegroundWindow, SetWindowLongPtrW,
    SetWindowPos, GWL_EXSTYLE, GWL_STYLE, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
    SWP_NOZORDER, WS_CAPTION, WS_EX_CLIENTEDGE, WS_EX_STATICEDGE, WS_EX_WINDOWEDGE, WS_MAXIMIZEBOX,
    WS_MINIMIZEBOX, WS_SYSMENU, WS_THICKFRAME,
};

/// Label of the main window, declared in `tauri.conf.json`. Later sub-plans address the chat
/// window by this exact string, so it must not change.
pub const CHAT_LABEL: &str = "chat";
/// Label of the settings window. Never declared in `tauri.conf.json`; it is created by
/// [`open_settings_window`] only.
pub const SETTINGS_LABEL: &str = "settings";

const SETTINGS_TITLE: &str = "Allice Settings";
/// Entry document of the settings window: a second Vite entry (`settings.html`) so the
/// settings page is not forced to share the chat window's bundle. The chat window keeps the
/// default `index.html`.
const SETTINGS_ENTRY: &str = "settings.html";
const SETTINGS_SIZE: (f64, f64) = (900.0, 680.0);
const SETTINGS_MIN_SIZE: (f64, f64) = (560.0, 520.0);

/// Label of the avatar overlay window. Never declared in `tauri.conf.json`; created by
/// [`open_overlay_window`] only, and the only window named by `capabilities/overlay.json`.
pub const OVERLAY_LABEL: &str = "overlay";
/// Entry document of the overlay window: a third Vite entry (`overlay.html`) at the repo root.
/// It must stay a root entry — Vite would emit `dist/src/pages/overlay/index.html` for a nested
/// one while `WebviewUrl::App` resolves against the document root.
const OVERLAY_ENTRY: &str = "overlay.html";

/// Label of the confirmation window. Never declared in `tauri.conf.json`; created by
/// [`open_confirm_window`] only, and the only window named by `capabilities/confirm.json`.
///
/// This is the single decision surface of the computer-control channel (R-009): a gated action
/// parks in the Python gate until a person answers *here*, and the chat window only points at it.
pub const CONFIRM_LABEL: &str = "confirm";
/// Entry document of the confirmation window: a fourth Vite entry (`confirm.html`) at the repo
/// root. Root for the same reason as [`OVERLAY_ENTRY`]: `WebviewUrl::App` resolves against the
/// document root, so a nested page would emit to the wrong path.
pub const CONFIRM_ENTRY: &str = "confirm.html";
/// Size the confirmation window is created at.
///
/// Small and fixed on purpose: it asks one question about one action, and a window that can be
/// dragged larger would invite reading it as a task list. Content that outgrows it scrolls.
pub const CONFIRM_SIZE: (f64, f64) = (560.0, 320.0);
/// Smallest the confirmation window may become. Fixed with the initial size (`.resizable(false)`),
/// so this only matters if that flag is ever lifted: below it the two buttons start to wrap.
const CONFIRM_MIN_SIZE: (f64, f64) = (420.0, 260.0);
/// Title of the confirmation window: the shell's taskbar/Alt-Tab entry, and what the user sees
/// while the window is still painting.
const CONFIRM_TITLE: &str = "Confirm action";

/// What a `show_confirm` request does to the window it finds.
///
/// Exactly one window per label is the contract, so a second request can only ever focus what the
/// first one built. Naming the two outcomes makes that a decision the test can read instead of a
/// property of the surrounding `if`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfirmAction {
    /// The window is already up: focus it, never create a second one.
    Focus,
    /// No window yet: create it (on a worker thread, see [`open_confirm_window`]).
    Create,
}

/// Label of the first-run setup window. Never declared in `tauri.conf.json`; created by
/// [`open_wizard_window`] when the profile has no settings document, or by the tray/Settings
/// "Run setup again" path.
pub const WIZARD_LABEL: &str = "wizard";
/// Entry document of the setup window: a fifth Vite entry (`wizard.html`) at the repo root, for
/// the same reason as [`OVERLAY_ENTRY`] and [`CONFIRM_ENTRY`].
const WIZARD_ENTRY: &str = "wizard.html";
/// Title of the setup window: what the taskbar shows while it paints.
const WIZARD_TITLE: &str = "Allice Setup";
/// Size the setup window is created at: room for the step list plus one card of text.
const WIZARD_SIZE: (f64, f64) = (880.0, 680.0);
/// Smallest the setup window may become before the two-column layout stops making sense.
const WIZARD_MIN_SIZE: (f64, f64) = (680.0, 560.0);

/// Pure half of the single-window rule: `exists` is "a window with [`CONFIRM_LABEL`] exists".
///
/// Kept as a function (not inlined at the call site) because it is the whole of 2.2(b)'s
/// "a second request focuses the existing window instead of creating a second one", and a pure
/// two-row table can be tested without a window system.
pub fn confirm_action(exists: bool) -> ConfirmAction {
    if exists {
        ConfirmAction::Focus
    } else {
        ConfirmAction::Create
    }
}

/// "Re-read your avatar config" — mirrors `AVATAR_CONFIG_EVENT` in `src/shared/avatar.ts`.
///
/// The payload is only the reason (`"show"` here, `"config"` from the Settings tab), never the
/// values: the overlay answers by calling the `avatar_config` projection again, so the settings
/// document stays the single source of truth. Emitting to a webview that has not loaded yet is a
/// no-op and not an error — at creation time the page reads the config itself anyway.
pub const AVATAR_CONFIG_EVENT: &str = "allice://avatar-config";

/// Initial **logical** size of the overlay window as it is created.
///
/// Not the footprint contract: the window is anchored and resized immediately after `show()` to
/// 360 × 520 **physical** pixels on whatever monitor `avatar.monitor` names, and that contract is
/// `OVERLAY_PHYSICAL_SIZE` in `src/pages/overlay/monitor-placement.ts` (with `logicalSizeFor`
/// dividing by the target monitor's scale factor). This constant only keeps the very first frame
/// the right shape before the WebView has run any code.
const OVERLAY_SIZE: (f64, f64) = (360.0, 520.0);
/// Title of the overlay window.
///
/// Only observable in the shell's taskbar/Alt-Tab entry, which the overlay is excluded from
/// today — but that exclusion is a shell side effect (node 3.3), not a window style, so the
/// title must be correct for the day it does show up. Without it the window inherits the
/// toolkit default and the entry reads "Tauri App".
const OVERLAY_TITLE: &str = "Allice Avatar";
/// How often the caret watcher samples the foreground window.
///
/// The tray menu is the reason this exists: tray-icon 0.24.2 calls `SetForegroundWindow` on its
/// own hidden window *before* it opens the menu, and Tauri delivers the tray event only
/// afterwards — so by the time any Allice code runs, the user's window is already gone from the
/// foreground and a menu dismissed by *choosing an item* does not get it back (a menu dismissed
/// with ESC does, which is why the loss only shows up on a real command). Measured in this
/// defect pass: after "Listening" — an item that never touches the overlay — the foreground is
/// `tray_icon_app` and typing goes nowhere.
///
/// 100 ms is fast enough that a window the user has been typing in for a moment is always the
/// remembered one, and it costs one `GetForegroundWindow` call per tick (no window handles are
/// held, nothing is allocated).
const CARET_WATCH_INTERVAL: Duration = Duration::from_millis(100);

/// The last foreground window that was a surface the user actually works in.
static CARET_HOLDER: AtomicIsize = AtomicIsize::new(0);

/// Class of the windows tao creates for this app's Tauri windows (chat, settings, overlay).
const TAURI_WINDOW_CLASS: &str = "Tauri Window";
/// Windows that can hold the foreground without being somewhere the user types: our own helper
/// windows (tray icon, hotkey target, event target, single-instance) and the shell's own
/// surfaces (taskbar, desktop, task switcher). Remembering one of these would hand the caret
/// straight back to where the tray menu left it.
const NON_USER_WINDOW_CLASSES: &[&str] = &[
    "tray_icon_app",
    "global_hotkey_app",
    "Tao Thread Event Target",
    "com.allice.app-sic",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "MultitaskingViewFrame",
    "TaskSwitcherWnd",
    "XamlExplorerHostIslandWindow",
    "Windows.UI.Core.CoreWindow",
];

/// How long the tray's "Drag avatar" keeps the overlay clickable before click-through returns.
const OVERLAY_DRAG_SECS: u64 = 8;

/// How long the overlay must sit still before a drag counts as ended.
const MOVE_QUIET_MS: u64 = 250;
/// Longest the drag worker waits for a live drag to end before restoring click-through anyway.
const DRAG_MOVE_GRACE_MS: u64 = 30_000;

/// Milliseconds since process start when the overlay window last moved.
///
/// Two consumers read it: the drag worker refuses to restore click-through while movement is
/// fresh (a restore mid-drag flips the cursor flags under the user's hand), and the frame
/// watcher strips the non-client frame the OS repaints during a move loop once the movement
/// goes quiet. Both are keyed on *movement*, because a drag has no "button up" the shell can
/// observe — a click-through window never receives one, and the WebView's drag region goes
/// straight to the OS move loop.
static OVERLAY_MOVED_AT_MS: AtomicU64 = AtomicU64::new(0);
/// Whether a movement still needs its post-drag frame strip.
static OVERLAY_MOVE_STRIP_PENDING: AtomicBool = AtomicBool::new(false);

/// Milliseconds since process start (the `Instant` the first caller captures).
fn monotonic_ms() -> u64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

/// Records that the overlay window just moved (a drag in progress, or a programmatic move).
///
/// Called from the event loop thread by `main.rs`'s window-event handler.
pub fn note_overlay_moved() {
    OVERLAY_MOVED_AT_MS.store(monotonic_ms(), Ordering::SeqCst);
    OVERLAY_MOVE_STRIP_PENDING.store(true, Ordering::SeqCst);
}

/// Whether the overlay has been still long enough that a drag counts as ended.
///
/// Pure so the one decision both drag consumers make is testable without a running app. A
/// same-timestamp read is "just moved", not "settled".
fn movement_settled(now_ms: u64, moved_at_ms: u64) -> bool {
    now_ms.saturating_sub(moved_at_ms) >= MOVE_QUIET_MS
}

/// Strips the overlay frame after a drag ends.
///
/// tao rewrites both style words on every flag change and the OS repaints non-client edges
/// during a move loop, so a drag can end with a 1 px frame and a shadow around the avatar that
/// nothing else removes — the drag has no "button up" the shell could hook. This watcher owns
/// that moment instead: when a movement has been recorded and then goes quiet, the strip runs
/// once on the main thread. Idempotent and `SWP_NOACTIVATE`, so a strip on a programmatic move
/// costs one style write.
///
/// One poll thread, started once with the tray (like [`watch_caret`]): a cheap flag check per
/// tick, and the strip itself is marshalled to the main thread.
pub fn watch_overlay_moves(app: &AppHandle) {
    static STARTED: AtomicBool = AtomicBool::new(false);
    if STARTED.swap(true, Ordering::SeqCst) {
        return;
    }
    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-overlay-moves".to_owned())
        .spawn(move || loop {
            // Caption watchdog: tao's `apply_diff` rewrites both style words on every flag
            // change (`set_visible`, `set_ignore_cursor_events`, ... — the measured family
            // this module's strip exists for), and not every rewrite has a strip behind it.
            // That is the "sometimes the top border where the window's name is appears" the
            // user measured — a caption that came back with no drag to settle it. Reading the
            // style words is one cheap call, so every tick strips whatever frame bits
            // returned, whichever path re-added them.
            if let Some(window) = handle.get_webview_window(OVERLAY_LABEL) {
                if let Ok(hwnd) = window.hwnd() {
                    let style = unsafe { GetWindowLongPtrW(hwnd.0, GWL_STYLE) } as u32;
                    if style & OVERLAY_FRAME_BITS != 0 {
                        // The strip is idempotent and marshalled, so a tick that races the
                        // queue only costs one redundant `SWP_FRAMECHANGED`.
                        let app = handle.clone();
                        if let Err(error) = handle.run_on_main_thread(move || {
                            if let Some(window) = app.get_webview_window(OVERLAY_LABEL) {
                                strip_overlay_frame(&window);
                            }
                        }) {
                            eprintln!("allice: could not schedule the caption strip: {error}");
                        }
                    }
                }
            }
            if OVERLAY_MOVE_STRIP_PENDING.load(Ordering::SeqCst) {
                let now = monotonic_ms();
                let moved_at = OVERLAY_MOVED_AT_MS.load(Ordering::SeqCst);
                if movement_settled(now, moved_at) {
                    // Cleared before the strip runs: a move that begins while the strip is
                    // queued re-arms the flag and gets its own turn.
                    OVERLAY_MOVE_STRIP_PENDING.store(false, Ordering::SeqCst);
                    let app = handle.clone();
                    let task = handle.run_on_main_thread(move || {
                        if let Some(window) = app.get_webview_window(OVERLAY_LABEL) {
                            strip_overlay_frame(&window);
                        }
                    });
                    if let Err(error) = task {
                        eprintln!("allice: could not schedule the overlay frame strip: {error}");
                        OVERLAY_MOVE_STRIP_PENDING.store(true, Ordering::SeqCst);
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(MOVE_QUIET_MS / 5));
        });
    if let Err(error) = spawned {
        eprintln!("allice: could not start the overlay frame watcher: {error}");
    }
}

/// Window-style bits that make the shell paint a non-client frame around the overlay.
///
/// tao 0.37.2 builds both style words with `WindowState::to_window_styles`, which adds
/// `WS_CAPTION | WS_SYSMENU` (and, for a maximizable/minimizable window, both box bits)
/// unconditionally, and `apply_diff` rewrites the styles from it on *every* flag change —
/// including `set_visible` and `set_ignore_cursor_events`. Only `to_adjusted_window_styles`
/// honours `decorations(false)`, and neither the creation path (which calls
/// `to_window_styles` directly) nor `apply_diff` uses it. That is why `decorations(false)`
/// alone leaves the overlay on style `0x14CB0000` (measured at node 3.3): caption, system menu
/// and both box bits, which the shell paints as a 1 px border and a drop shadow.
const OVERLAY_FRAME_BITS: u32 =
    WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX;
/// Every non-client edge extended style. tao adds `WS_EX_WINDOWEDGE` on each style rewrite; the
/// two client edges are stripped with it so no edge style can reintroduce a frame.
const OVERLAY_EDGE_BITS: u32 = WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE | WS_EX_STATICEDGE;

/// Set while a settings-window creation is in flight.
///
/// Creation is asynchronous, so two requests in the same tick would both observe "no window
/// yet" and race on the `settings` label. The flag turns the loser into a no-op instead.
static SETTINGS_PENDING: AtomicBool = AtomicBool::new(false);

/// Set while an overlay-window creation is in flight — the same race as [`SETTINGS_PENDING`],
/// on the `overlay` label.
static OVERLAY_PENDING: AtomicBool = AtomicBool::new(false);

/// Set while a confirmation-window creation is in flight — the same race as [`SETTINGS_PENDING`],
/// on the [`CONFIRM_LABEL`] label. A second request in the same tick must not create a second
/// window. Public because node 2.2(a) names it as part of this module's surface.
pub static CONFIRM_PENDING: AtomicBool = AtomicBool::new(false);

/// Set while a setup-window creation is in flight — the same race as [`SETTINGS_PENDING`], on the
/// [`WIZARD_LABEL`] label.
pub static WIZARD_PENDING: AtomicBool = AtomicBool::new(false);

/// Generation of the newest "Drag avatar" request.
///
/// Every request takes a newer token and a drag worker only restores click-through while its
/// own token is still the newest. A second request therefore *restarts* the eight-second
/// window instead of leaving two timers to fight over the flag — and because the newest worker
/// always runs its restore, the overlay can never be left permanently clickable.
static DRAG_GENERATION: AtomicU64 = AtomicU64::new(0);
/// Whether "Drag avatar" is armed right now (the overlay is clickable and a restore is due).
///
/// The tray menu's tick mirrors this and its arm/disarm decision reads it, because the menu
/// cannot observe the cursor flag itself — and the OS flips a check item's mark before the
/// menu event is delivered, so the mark is never evidence.
static DRAG_ARMED: AtomicBool = AtomicBool::new(false);

/// Whether "Drag avatar" is armed right now — the tray menu's tick and its arm/disarm
/// decision both read this.
pub fn drag_mode_active() -> bool {
    DRAG_ARMED.load(Ordering::SeqCst)
}

/// Starts the caret watcher described by [`CARET_HOLDER`]. Call once, from `tray::init`.
///
/// A plain thread instead of a `SetWinEventHook`: the hook would need a COM-style callback kept
/// alive for the process lifetime and a message pump of its own, while one `GetForegroundWindow`
/// every [`CARET_WATCH_INTERVAL`] costs microseconds. It only reads; it never touches a window.
pub fn watch_caret() {
    static STARTED: AtomicBool = AtomicBool::new(false);
    if STARTED.swap(true, Ordering::SeqCst) {
        return;
    }
    let spawned = std::thread::Builder::new()
        .name("allice-caret-watch".to_owned())
        .spawn(|| loop {
            record_caret_holder();
            std::thread::sleep(CARET_WATCH_INTERVAL);
        });
    if let Err(error) = spawned {
        STARTED.store(false, Ordering::SeqCst);
        eprintln!("allice: could not start the caret watcher: {error}");
    }
}

/// Brings the chat window to the foreground, revealing it when it is hidden in the tray.
///
/// Returns [`tauri::Error::WindowNotFound`] when there is no chat window. Callers only log
/// that: this shell never destroys the chat window (closing it hides it).
pub fn show_chat(app: &AppHandle) -> tauri::Result<()> {
    match app.get_webview_window(CHAT_LABEL) {
        Some(window) => bring_to_front(&window),
        None => Err(tauri::Error::WindowNotFound),
    }
}

/// Tray "Show chat": hides the chat window, or brings it back focused where it was.
///
/// Hiding, never closing: `main.rs`'s `CloseRequested` handler and the tray's Quit item stay the
/// only owners of those semantics, `api.prevent_close()` keeps the window alive, and the process
/// must survive this action. [`show_chat`] is the reveal path — show + unminimize + set_focus — so
/// the window returns at its saved size and position with the keyboard focus on it. (What the page
/// focuses *inside* that window is the page's business: the composer is not autofocused today, and
/// that predates this action.)
///
/// A *minimized* window counts as not-shown here, not as shown: `is_visible()` is
/// `IsWindowVisible`, which stays true while a window is minimized, so without the `is_minimized`
/// guard a click meant to bring the window back would hide it instead — the tray desync this
/// guard exists for.
///
/// The `target != own` guard on the hide path is not defensive noise: the remembered caret holder
/// can be the chat window itself — the user was typing in it before reaching for the tray — and
/// `SetForegroundWindow` on a window that was just hidden only logs an error.
pub fn toggle_chat(app: &AppHandle) -> tauri::Result<()> {
    match app.get_webview_window(CHAT_LABEL) {
        Some(window) if window.is_visible()? && !window.is_minimized().unwrap_or(false) => {
            window.hide()?;
            // The tray menu leaves the caret on its own hidden window (see [`CARET_HOLDER`]), so
            // the foreground is handed back even though nothing was shown.
            let own = window
                .hwnd()
                .ok()
                .map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
            let target = caret_target();
            if target != own {
                restore_caret(target, own);
            }
            Ok(())
        }
        Some(_) => show_chat(app),
        None => Err(tauri::Error::WindowNotFound),
    }
}

/// Opens the settings window, or focuses the existing one instead of creating a second.
///
/// Callable from any thread, including the tray menu callback. Creation is handed to a
/// worker thread on purpose: building a WebView2 window inside a Win32 message dispatch
/// deadlocks (the known-issues note on `WebviewWindowBuilder::new`), and
/// `AppHandle::run_on_main_thread` runs its task *inline* when the caller already is the
/// main thread — so it cannot defer anything from a menu callback. A worker thread posts
/// the creation to the event loop and waits for it, which is the documented safe path.
pub fn open_settings_window(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_settings(app)? {
        return Ok(());
    }
    if SETTINGS_PENDING.swap(true, Ordering::SeqCst) {
        // A creation is already in flight; it will bring the window up.
        return Ok(());
    }

    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-settings-window".to_owned())
        .spawn(move || {
            SETTINGS_PENDING.store(false, Ordering::SeqCst);
            if let Err(error) = create_or_focus_settings(&handle) {
                eprintln!("allice: could not open the settings window: {error}");
            }
        });
    if let Err(error) = spawned {
        SETTINGS_PENDING.store(false, Ordering::SeqCst);
        return Err(error.into());
    }
    Ok(())
}

/// IPC surface for the frontend: `invoke('show_settings')`.
///
/// Returns once the window has been requested, not once it is painted: creation happens on
/// the worker thread described in [`open_settings_window`], which logs its own failures.
#[tauri::command]
pub async fn show_settings(app: AppHandle) -> Result<(), String> {
    open_settings_window(&app).map_err(|error| error.to_string())
}

/// Worker-thread half of [`open_settings_window`]: re-checks for a window that appeared
/// meanwhile, then creates it and blocks until the event loop reports back.
fn create_or_focus_settings(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_settings(app)? {
        return Ok(());
    }

    let (width, height) = SETTINGS_SIZE;
    let (min_width, min_height) = SETTINGS_MIN_SIZE;
    WebviewWindowBuilder::new(app, SETTINGS_LABEL, WebviewUrl::App(SETTINGS_ENTRY.into()))
        .title(SETTINGS_TITLE)
        .inner_size(width, height)
        .min_inner_size(min_width, min_height)
        .center()
        .build()
        .map(|_| ())
}

/// Reports whether the settings window already existed, focusing it when it did.
fn focus_existing_settings(app: &AppHandle) -> tauri::Result<bool> {
    match app.get_webview_window(SETTINGS_LABEL) {
        Some(window) => {
            bring_to_front(&window)?;
            Ok(true)
        }
        None => Ok(false),
    }
}

fn bring_to_front(window: &WebviewWindow) -> tauri::Result<()> {
    window.show()?;
    window.unminimize()?;
    window.set_focus()
}

/// Opens the confirmation window, or focuses the existing one instead of creating a second.
///
/// The same two-step shape as [`open_settings_window`], for the same reasons: the existing window
/// wins before the in-flight flag (so a second request focuses what the first one built), and
/// creation is handed to a worker thread because building a WebView2 window inside a Win32 message
/// dispatch deadlocks (the known-issues note on `WebviewWindowBuilder::new`) — `run_on_main_thread`
/// runs its task inline when the caller already is the main thread, so a worker is the documented
/// safe path.
///
/// A second request focuses rather than creates: the gate parks one action per request, and two
/// windows would let a person answer the older question in the newer window. `show_confirm` is
/// re-invoked per `permission.request`, so a queue of two still gets one focused window at a time —
/// the page always draws the oldest unanswered request.
pub fn open_confirm_window(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_confirm(app)? {
        return Ok(());
    }
    if CONFIRM_PENDING.swap(true, Ordering::SeqCst) {
        // A creation is already in flight; it will bring the window up.
        return Ok(());
    }

    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-confirm-window".to_owned())
        .spawn(move || {
            CONFIRM_PENDING.store(false, Ordering::SeqCst);
            if let Err(error) = create_or_focus_confirm(&handle) {
                eprintln!("allice: could not open the confirm window: {error}");
            }
        });
    if let Err(error) = spawned {
        CONFIRM_PENDING.store(false, Ordering::SeqCst);
        return Err(error.into());
    }
    Ok(())
}

/// IPC surface for the frontend: `invoke('show_confirm')`.
///
/// Returns once the window has been requested, not once it is painted: creation happens on the
/// worker thread described in [`open_confirm_window`], which logs its own failures.
#[tauri::command]
pub async fn show_confirm(app: AppHandle) -> Result<(), String> {
    open_confirm_window(&app).map_err(|error| error.to_string())
}

/// Worker-thread half of [`open_confirm_window`]: re-checks for a window that appeared meanwhile,
/// then creates it and blocks until the event loop reports back.
fn create_or_focus_confirm(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_confirm(app)? {
        return Ok(());
    }

    let (width, height) = CONFIRM_SIZE;
    let (min_width, min_height) = CONFIRM_MIN_SIZE;
    WebviewWindowBuilder::new(app, CONFIRM_LABEL, WebviewUrl::App(CONFIRM_ENTRY.into()))
        .title(CONFIRM_TITLE)
        .inner_size(width, height)
        .min_inner_size(min_width, min_height)
        .resizable(false)
        // Always on top *and* focused: the whole point is to be answered before the action runs,
        // and an unfocused window behind the app the action is about would be missed. Unlike the
        // overlay, this window is meant to take the caret — a keyboard answer is the fast path.
        .always_on_top(true)
        .center()
        .focused(true)
        .decorations(true)
        .build()
        .map(|_| ())
}

/// Reports whether the confirm window already existed, focusing it when it did.
///
/// The one-window rule is [`confirm_action`]: "is there a window?" has two answers and only one of
/// them may focus.
fn focus_existing_confirm(app: &AppHandle) -> tauri::Result<bool> {
    let existing = app.get_webview_window(CONFIRM_LABEL);
    match confirm_action(existing.is_some()) {
        ConfirmAction::Focus => {
            let window = existing.ok_or(tauri::Error::WindowNotFound)?;
            bring_to_front(&window)?;
            Ok(true)
        }
        ConfirmAction::Create => Ok(false),
    }
}

/// Opens the setup window, or focuses the existing one instead of creating a second.
///
/// The same two-step shape as [`open_settings_window`], for the same reasons: the existing window
/// wins before the in-flight flag, and creation is handed to a worker thread because building a
/// WebView2 window inside a Win32 message dispatch deadlocks.
///
/// Used by "Run setup again" (Settings, and later the tray): the chat keeps its place, because
/// the person is already using the app.
pub fn open_wizard_window(app: &AppHandle) -> tauri::Result<()> {
    open_wizard(app, false)
}

/// Opens the setup window on a profile with no settings document, and hides the chat until it
/// finishes (SP-8 5.1: setup runs *before* the chat is usable).
///
/// The chat is hidden by the worker that built the window, never by this call: a creation that
/// failed must not leave a first-run profile with nothing on screen.
pub fn open_first_run_wizard(app: &AppHandle) -> tauri::Result<()> {
    open_wizard(app, true)
}

/// Shared half of the two entry points; `gate_chat` is the only difference between them.
fn open_wizard(app: &AppHandle, gate_chat: bool) -> tauri::Result<()> {
    if focus_existing_wizard(app)? {
        return Ok(());
    }
    if WIZARD_PENDING.swap(true, Ordering::SeqCst) {
        // A creation is already in flight; it will bring the window up.
        return Ok(());
    }

    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-wizard-window".to_owned())
        .spawn(move || {
            WIZARD_PENDING.store(false, Ordering::SeqCst);
            if let Err(error) = create_or_focus_wizard(&handle, gate_chat) {
                eprintln!("allice: could not open the setup window: {error}");
            }
        });
    if let Err(error) = spawned {
        WIZARD_PENDING.store(false, Ordering::SeqCst);
        return Err(error.into());
    }
    Ok(())
}

/// IPC surface for the frontend: `invoke('show_wizard')` — Settings' "Run setup again".
#[tauri::command]
pub async fn show_wizard(app: AppHandle) -> Result<(), String> {
    open_wizard_window(&app).map_err(|error| error.to_string())
}

/// The setup window's last act: close it and reveal the chat window.
///
/// Rust-side on purpose. The page has no window capability beyond `core:default`, and closing the
/// window the call is running in from JS would race its own reply.
#[tauri::command]
pub async fn finish_wizard(app: AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(WIZARD_LABEL) {
        window.close().map_err(|error| error.to_string())?;
    }
    show_chat(&app).map_err(|error| error.to_string())
}

/// Worker-thread half of [`open_wizard_window`]: re-checks for a window that appeared meanwhile,
/// then creates it and hides the chat when this is the first-run gate.
fn create_or_focus_wizard(app: &AppHandle, gate_chat: bool) -> tauri::Result<()> {
    if focus_existing_wizard(app)? {
        return Ok(());
    }

    let (width, height) = WIZARD_SIZE;
    let (min_width, min_height) = WIZARD_MIN_SIZE;
    WebviewWindowBuilder::new(app, WIZARD_LABEL, WebviewUrl::App(WIZARD_ENTRY.into()))
        .title(WIZARD_TITLE)
        .inner_size(width, height)
        .min_inner_size(min_width, min_height)
        .center()
        .focused(true)
        .decorations(true)
        .build()?;

    // Only now, once the window really exists, does setup get to be the only thing on screen.
    if gate_chat {
        hide_chat(app);
    }
    Ok(())
}

/// Reports whether the setup window already existed, focusing it when it did.
fn focus_existing_wizard(app: &AppHandle) -> tauri::Result<bool> {
    match app.get_webview_window(WIZARD_LABEL) {
        Some(window) => {
            bring_to_front(&window)?;
            Ok(true)
        }
        None => Ok(false),
    }
}

/// Hides the chat window while setup is on screen.
///
/// `hide`, never `close`: the page keeps its state, the tray's "Open chat" still reveals it, and a
/// person who abandons setup is one tray click away from the app they already have.
fn hide_chat(app: &AppHandle) {
    let Some(window) = app.get_webview_window(CHAT_LABEL) else {
        return;
    };
    if let Err(error) = window.hide() {
        eprintln!("allice: could not hide the chat window during setup: {error}");
    }
}

/// Opens the avatar overlay, or shows the existing one instead of creating a second.
///
/// Mirrors [`open_settings_window`] for the same two reasons: creation is handed to a worker
/// thread because building a WebView2 window inside a Win32 message dispatch deadlocks (the
/// known-issues note on `WebviewWindowBuilder::new`), and the pending flag turns a second
/// request in the same tick into a no-op. The overlay is also the window the tauri#14019 note
/// is about: created serially by this path, one request at a time, never by the config's own boot
/// sequence — at startup (`setup` asks for it right after the tray) exactly like from the menu.
pub fn open_overlay_window(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_overlay(app)? {
        return Ok(());
    }
    if OVERLAY_PENDING.swap(true, Ordering::SeqCst) {
        // A creation is already in flight; it will bring the window up.
        return Ok(());
    }

    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-overlay-window".to_owned())
        .spawn(move || {
            OVERLAY_PENDING.store(false, Ordering::SeqCst);
            if let Err(error) = create_or_focus_overlay(&handle) {
                eprintln!("allice: could not open the overlay window: {error}");
            }
        });
    if let Err(error) = spawned {
        OVERLAY_PENDING.store(false, Ordering::SeqCst);
        return Err(error.into());
    }
    Ok(())
}

/// IPC surface for the frontend: `invoke('show_overlay')`.
///
/// Returns once the window has been requested, not once it is painted: creation happens on the
/// worker thread described in [`open_overlay_window`], which logs its own failures.
#[tauri::command]
pub async fn show_overlay(app: AppHandle) -> Result<(), String> {
    open_overlay_window(&app).map_err(|error| error.to_string())
}

/// Tray "Show avatar": creates the overlay when it does not exist, otherwise flips it.
///
/// Unlike [`bring_to_front`] this never leaves the caret anywhere but where it was: the avatar
/// floats above whatever the user is typing into, so stealing focus would be a defect, not a
/// courtesy. Every show goes through [`reveal_overlay`], which restores the previous foreground
/// window after tao's activating `ShowWindow(SW_SHOW)` and strips the frame tao re-adds.
/// Click-through is not re-asserted here either — the flag survives a hide/show, and while
/// "Drag avatar" is armed its worker owns that flag.
pub fn toggle_overlay(app: &AppHandle) -> tauri::Result<()> {
    match app.get_webview_window(OVERLAY_LABEL) {
        Some(window) if window.is_visible()? => {
            window.hide()?;
            // Hiding is a tray action too, and the tray menu leaves the caret on its own hidden
            // window (see [`CARET_HOLDER`]): give it back although nothing was shown.
            let own = window
                .hwnd()
                .ok()
                .map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
            restore_caret(caret_target(), own);
            Ok(())
        }
        Some(window) => reveal_overlay(app, &window, caret_target()),
        None => open_overlay_window(app),
    }
}

/// Tray "Drag avatar": accepts the mouse for [`OVERLAY_DRAG_SECS`], then restores click-through
/// whether or not the user ever dragged.
///
/// The action must be visible, not a silent arming: a *hidden* overlay would accept the mouse
/// for eight seconds with nothing on screen to drag, and a *missing* one would be a dead menu
/// item. So a hidden window goes through [`reveal_overlay`] first — the same show path as
/// "Show avatar" — and a missing window is created (asynchronously: creation cannot also arm
/// drag mode, the next click does).
///
/// The restore runs on a named worker thread so the menu callback returns immediately, and it is
/// unconditional: a click-through window may never see the mouse-up that a drag-driven timer
/// would wait for.
///
/// Called from the tray menu, i.e. already on the event-loop thread — that is what makes the
/// `set_ignore_cursor_events` result available here (tao applies it inline there and posts it
/// from anywhere else) and what keeps the frame strip behind it.
pub fn begin_drag_mode(app: &AppHandle) {
    let Some(window) = app.get_webview_window(OVERLAY_LABEL) else {
        // Nothing to drag yet: create the avatar instead of failing silently. Creation is
        // asynchronous, so this click does not also arm drag mode — the next one does.
        if let Err(error) = open_overlay_window(app) {
            eprintln!("allice: drag mode could not create the overlay: {error}");
        }
        return;
    };
    if !window.is_visible().unwrap_or(false) {
        // Arming a hidden window would be an invisible click-through lift: show it first, with
        // the same caret restoration and frame strip "Show avatar"'s reveal path applies.
        if let Err(error) = reveal_overlay(app, &window, caret_target()) {
            eprintln!("allice: drag mode could not show the overlay: {error}");
            return;
        }
    }
    if let Err(error) = window.set_ignore_cursor_events(false) {
        // Nothing was disturbed — no token was taken, so an earlier worker (if any) still owns
        // the restore and this call must not cancel a drag that is still running.
        eprintln!("allice: could not make the overlay draggable: {error}");
        return;
    }
    // Only a lift that succeeded armed anything: the earlier return paths leave the flag
    // alone, so the tick and the disarm decision cannot claim a mode that never started.
    DRAG_ARMED.store(true, Ordering::SeqCst);
    // The cursor flag is part of tao's style flag set, so lifting it rewrote both style words
    // and put the caption frame back. Drag mode is about to make the window visible and
    // clickable — exactly when a 1 px border would show up — so strip it again.
    strip_overlay_frame(&window);

    // "Drag avatar" is reached through the same tray menu as the toggle, so it inherits the same
    // caret problem: hand the foreground back before the user starts dragging.
    let own = window
        .hwnd()
        .ok()
        .map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
    restore_caret(caret_target(), own);

    let generation = DRAG_GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-overlay-drag".to_owned())
        .spawn(move || {
            std::thread::sleep(Duration::from_secs(OVERLAY_DRAG_SECS));
            // The window may still be in the OS move loop under the user's hand: restoring
            // click-through mid-drag flips the cursor flags during the drag. Wait for the
            // movement to go quiet first, bounded so a stuck move loop cannot keep the overlay
            // clickable indefinitely.
            let deadline = monotonic_ms() + DRAG_MOVE_GRACE_MS;
            while !movement_settled(monotonic_ms(), OVERLAY_MOVED_AT_MS.load(Ordering::SeqCst))
                && monotonic_ms() < deadline
            {
                std::thread::sleep(Duration::from_millis(MOVE_QUIET_MS / 5));
            }
            restore_click_through(&handle, generation);
        });
    if let Err(error) = spawned {
        // No worker will fire, and taking the token above released the previous one, so this
        // thread has to restore click-through itself or the overlay stays clickable forever.
        eprintln!("allice: could not start the overlay drag timer: {error}");
        restore_click_through(app, generation);
    }
}

/// Ends an armed "Drag avatar" mode now — the tray menu's second click, which disarms
/// instead of restarting the eight-second window.
///
/// Takes a newer generation first, so the arming worker can no longer restore (its restore
/// would fight this one over the flag), then restores click-through after the movement goes
/// quiet — the same bounded wait [`begin_drag_mode`]'s worker uses, because the user may
/// still be holding the window in the OS move loop when the menu click disarms it.
pub fn end_drag_mode(app: &AppHandle) {
    // A disarm click on an unarmed menu item is the OS flipping a tick with nothing behind it
    // (the mode already ended on its own): the poll restores the mark, nothing else happens.
    if !DRAG_ARMED.swap(false, Ordering::SeqCst) {
        return;
    }
    let generation = DRAG_GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-overlay-drag-end".to_owned())
        .spawn(move || {
            // The window may still be in the OS move loop under the user's hand: restoring
            // click-through mid-drag flips the cursor flags during the drag. Wait for the
            // movement to go quiet first, bounded so a stuck move loop cannot keep the
            // overlay clickable indefinitely.
            let deadline = monotonic_ms() + DRAG_MOVE_GRACE_MS;
            while !movement_settled(monotonic_ms(), OVERLAY_MOVED_AT_MS.load(Ordering::SeqCst))
                && monotonic_ms() < deadline
            {
                std::thread::sleep(Duration::from_millis(MOVE_QUIET_MS / 5));
            }
            restore_click_through(&handle, generation);
        });
    if let Err(error) = spawned {
        // No worker will fire, so this thread has to restore click-through itself or the
        // overlay stays clickable until the next "Drag avatar" cycle.
        eprintln!("allice: could not start the overlay disarm worker: {error}");
        restore_click_through(app, generation);
    }
}

/// Worker-thread half of [`open_overlay_window`]: re-checks for a window that appeared
/// meanwhile, then creates it and blocks until the event loop reports back.
fn create_or_focus_overlay(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_overlay(app)? {
        return Ok(());
    }

    let (width, height) = OVERLAY_SIZE;
    // Captured before the builder: creating the WebView is what takes the foreground on this
    // stack, so by the time `show()` runs the overlay already owns it.
    let previous = caret_target();
    let window =
        WebviewWindowBuilder::new(app, OVERLAY_LABEL, WebviewUrl::App(OVERLAY_ENTRY.into()))
            .title(OVERLAY_TITLE)
            .inner_size(width, height)
            .transparent(true)
            .decorations(false)
            // The undecorated-shadow reserve is the drag border's surface. Tauri's `shadow`
            // flag is on by default, and while it is set tao's `WM_NCCALCSIZE` handler insets
            // the client by the DWM frame margins instead of returning the true borderless
            // result — measured on the live window (probe: window rect 376x528 against webview
            // content 360x520 at +8): an 8 px rim on the left/right/bottom that no Allice layer
            // covers, which the OS move loop repaints opaque and which survives every style
            // and composite repair. `shadow(false)` makes tao return `client == window`, so
            // the rim ceases to exist. The shadow it gives up was around the whole invisible
            // window rectangle anyway, never around her.
            .shadow(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .resizable(false)
            // Never focusable: tao turns this into `WS_EX_NOACTIVATE`, which keeps a *click* from
            // activating the window while "Drag avatar" has click-through lifted. It does not
            // cover `show()` — `SW_SHOW` activates regardless of this style — so the show path
            // restores the previous foreground window itself, see [`reveal_overlay`].
            .focusable(false)
            // Built hidden and shown a moment later: a transparent window that is shown while
            // the WebView paints its first frame flashes an opaque box.
            .visible(false)
            .build()?;

    // Click-through from the first visible frame: the avatar must never eat a click that was
    // meant for the window underneath it. Only "Drag avatar" lifts this, and only for a while.
    window.set_ignore_cursor_events(true)?;
    reveal_overlay(app, &window, previous)?;
    // `skip_taskbar` is applied during window creation, while the window is still hidden, and
    // Windows only creates the taskbar button on the first show — so the option alone has
    // nothing to remove yet. Re-asserting it after `show()` is the first moment it can take
    // effect. Note it does *not* add `WS_EX_TOOLWINDOW` (see node 3.3), so Alt-Tab exclusion is
    // not implied by this flag.
    if let Err(error) = window.set_skip_taskbar(true) {
        eprintln!("allice: could not keep the overlay out of the taskbar: {error}");
    }
    Ok(())
}

/// Shows the overlay and puts the caret back where it was.
///
/// Two separate activation vectors have to be covered, and they need different tools:
///
/// * `window.show()` is tao's `ShowWindow(SW_SHOW)`, and `SW_SHOW` activates *always* — a
///   `WS_EX_NOACTIVATE` window included (measured on the live overlay: ex-style `0x080C0038`,
///   still foreground 20 s later). tao offers no non-activating show: its `MARKER_DONT_FOCUS`
///   branch (`SW_SHOWNOACTIVATE`) is unreachable because `create_window` clears the marker on
///   every window it builds. So the caret is restored by hand right after the show: the overlay
///   is foreground for the microseconds between the two calls, and anything typed after them
///   lands where the user was typing. `SW_SHOWNOACTIVATE` was measured to work as well, but it
///   can only be reached by bypassing `window.show()`, which leaves tao's own visibility flag
///   false — and the next tao flag write (`set_ignore_cursor_events`, exactly what drag mode
///   does) then hides the window. Keeping the flag honest is worth more than removing a
///   sub-millisecond activation.
/// * The mouse: `.focusable(false)` on the builder is `WS_EX_NOACTIVATE`, which is what stops a
///   click from activating the overlay while drag mode has click-through lifted.
///
/// The task runs on the event-loop thread because tao's Windows backend applies `show` through
/// `ThreadExecutor::execute_in_thread`: inline on the event loop, *posted* from any other
/// thread. A `SetForegroundWindow` issued straight after a posted show would run before the
/// window is even up, which is precisely how the first attempt failed.
///
/// `previous` is [`caret_target`] read *before* the window is touched — before `build()` on the
/// creation path, because creating the WebView is itself what takes the foreground on this stack
/// (measured: the overlay already held it when `show()` was reached, so reading it in here would
/// only ever record the overlay), and before `show()` on the toggle paths.
fn reveal_overlay(app: &AppHandle, window: &WebviewWindow, previous: HWND) -> tauri::Result<()> {
    let window = window.clone();
    // The task has to be `Send`, and a window handle is a raw pointer: it crosses the thread hop
    // as an integer and is turned back into a handle inside the task.
    let previous = previous as isize;
    app.run_on_main_thread(move || {
        let previous = previous as HWND;
        let own = window
            .hwnd()
            .ok()
            .map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
        if let Err(error) = window.show() {
            eprintln!("allice: could not show the overlay window: {error}");
            return;
        }
        restore_caret(previous, own);
        strip_overlay_frame(&window);
        // Every reveal is a re-anchor (the placement contract's second trigger): the page answers
        // by re-reading `avatar_config` and applying the anchor, scale and opacity it finds. A
        // webview that has not loaded its module yet simply has no listener — not an error.
        let _ = window.emit(AVATAR_CONFIG_EVENT, "show");
    })
}

/// The window that currently holds the caret, or null when the shell has none.
fn foreground_window() -> HWND {
    unsafe { GetForegroundWindow() }
}

/// The class name of a window, or an empty string when it cannot be read.
fn window_class(hwnd: HWND) -> String {
    let mut buffer = [0u16; 128];
    let length = unsafe { GetClassNameW(hwnd, buffer.as_mut_ptr(), buffer.len() as i32) };
    if length <= 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buffer[..length as usize])
}

/// The title of a window, or an empty string when it has none.
fn window_title(hwnd: HWND) -> String {
    let length = unsafe { GetWindowTextLengthW(hwnd) };
    if length <= 0 {
        return String::new();
    }
    let mut buffer = vec![0u16; length as usize + 1];
    let written = unsafe { GetWindowTextW(hwnd, buffer.as_mut_ptr(), buffer.len() as i32) };
    if written <= 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buffer[..written as usize])
}

/// Reports whether `hwnd` belongs to this process.
fn is_own_process(hwnd: HWND) -> bool {
    let mut pid = 0u32;
    unsafe { GetWindowThreadProcessId(hwnd, &mut pid) };
    pid == std::process::id()
}

/// Reports whether the foreground window is one of ours but not a place the user works in
/// (tray icon, hotkey target, event target, single-instance lock) — the state the tray menu
/// leaves behind.
fn is_helper_surface(hwnd: HWND) -> bool {
    is_own_process(hwnd) && window_class(hwnd) != TAURI_WINDOW_CLASS
}

/// Reports whether `hwnd` is a window a caret belongs in: visible, titled, and neither one of our
/// helper windows nor a shell surface.
fn is_user_surface(hwnd: HWND) -> bool {
    if hwnd.is_null() || unsafe { IsWindowVisible(hwnd) } == 0 {
        return false;
    }
    if unsafe { GetWindowTextLengthW(hwnd) } == 0 {
        return false;
    }
    let class = window_class(hwnd);
    if NON_USER_WINDOW_CLASSES.contains(&class.as_str()) {
        return false;
    }
    // The overlay is a Tauri window too, but the caret never belongs in it: recording it would
    // let a later tray action "restore" the caret into the click-through window.
    if class == TAURI_WINDOW_CLASS && window_title(hwnd) == OVERLAY_TITLE {
        return false;
    }
    // Our Tauri windows are legitimate caret holders (the chat window); our helpers are not.
    !is_own_process(hwnd) || class == TAURI_WINDOW_CLASS
}

/// Records the foreground window when it is somewhere the user actually works.
fn record_caret_holder() {
    let hwnd = foreground_window();
    if is_user_surface(hwnd) {
        CARET_HOLDER.store(hwnd as isize, Ordering::Relaxed);
    }
}

/// The window the caret should go back to after our own surfaces took it.
///
/// The current foreground wins when it is a real user surface — an ordinary `show_overlay` from
/// the chat window must not move the caret anywhere. It only falls back to the remembered window
/// when the foreground is one of our helpers, which is what the tray menu leaves behind.
fn caret_target() -> HWND {
    let current = foreground_window();
    if is_user_surface(current) {
        return current;
    }
    let remembered = CARET_HOLDER.load(Ordering::Relaxed) as HWND;
    if remembered.is_null() || unsafe { IsWindow(remembered) } == 0 {
        return current;
    }
    remembered
}

/// Hands the caret back to `target` when it was taken by our own overlay (`own`) or left on one
/// of our helper windows.
///
/// The narrow condition is deliberate: if anything else took the foreground in the meantime, that
/// is not ours to reverse.
fn restore_caret(target: HWND, own: HWND) {
    if target.is_null() {
        return;
    }
    let current = foreground_window();
    if current == target || (current != own && !is_helper_surface(current)) {
        return;
    }
    if unsafe { SetForegroundWindow(target) } == 0 {
        eprintln!("allice: could not hand the caret back after a tray action");
    }
}

/// Strips the non-client frame from the overlay and makes the shell recompute it.
///
/// `decorations(false)` is not enough on this tao version — see [`OVERLAY_FRAME_BITS`] — and the
/// styles have to be stripped again after *every* call that rewrites them (`show`, `hide`,
/// `set_ignore_cursor_events`). Failures are logged, never propagated: the window is already
/// visible by the time this runs, so turning a cosmetic problem into a failed tray action would
/// only hide it.
fn strip_overlay_frame(window: &WebviewWindow) {
    let hwnd = match window.hwnd() {
        Ok(hwnd) => hwnd.0,
        Err(error) => {
            eprintln!("allice: could not reach the overlay window handle: {error}");
            return;
        }
    };
    unsafe {
        let style = (GetWindowLongPtrW(hwnd, GWL_STYLE) as u32) & !OVERLAY_FRAME_BITS;
        let ex_style = (GetWindowLongPtrW(hwnd, GWL_EXSTYLE) as u32) & !OVERLAY_EDGE_BITS;
        let _ = SetWindowLongPtrW(hwnd, GWL_STYLE, style as isize);
        let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style as isize);
        // The style words only stop the *shell* from painting a frame. DWM renders the
        // non-client area of top-level windows on its own (`DWMNCRP_ENABLED` by default),
        // and that is the thin border a move loop resurfaces on this window — measured on the
        // user's machine: the strip without this call leaves the border behind after a drag.
        // Disabling the policy is the documented kill for that remnant; the WebView's client
        // rendering is untouched.
        let policy: i32 = DWMNCRP_DISABLED;
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_NCRENDERING_POLICY as u32,
            &policy as *const i32 as *const std::ffi::c_void,
            std::mem::size_of::<i32>() as u32,
        );
        // `SWP_FRAMECHANGED` is what makes the shell drop the old frame geometry instead of
        // repainting it; `SWP_NOACTIVATE` keeps the caret where the user left it.
        let _ = SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            0,
            0,
            0,
            0,
            SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        );
    }
}

/// Reports whether the overlay window already existed, showing it when it did.
///
/// Unlike [`focus_existing_settings`] this never focuses: see [`toggle_overlay`].
fn focus_existing_overlay(app: &AppHandle) -> tauri::Result<bool> {
    match app.get_webview_window(OVERLAY_LABEL) {
        Some(window) => {
            reveal_overlay(app, &window, caret_target())?;
            Ok(true)
        }
        None => Ok(false),
    }
}

/// Restores click-through for `generation`, unless a newer drag request has taken over.
fn restore_click_through(app: &AppHandle, generation: u64) {
    if DRAG_GENERATION.load(Ordering::SeqCst) != generation {
        // A newer "Drag avatar" request owns the flag now; its own worker restores it.
        return;
    }
    let Some(window) = app.get_webview_window(OVERLAY_LABEL) else {
        // The window is gone, so there is no cursor region left to restore. Not an error.
        // The mode is over regardless, so the tick must not stay armed against a window that
        // no longer exists.
        DRAG_ARMED.store(false, Ordering::SeqCst);
        eprintln!("allice: drag mode ended after the overlay was closed; nothing to re-arm");
        return;
    };
    // This runs on the drag worker, and tao *posts* `set_ignore_cursor_events` to the event loop
    // from there. The style strip has to follow that posted write, or the rewrite puts the
    // caption frame back — so the pair is handed to the event loop together.
    let task = app.run_on_main_thread(move || {
        // Re-checked here: a new "Drag avatar" may have arrived while this task was queued, and
        // its eight seconds must not be cut short by the older worker.
        if DRAG_GENERATION.load(Ordering::SeqCst) != generation {
            return;
        }
        // The mode ends here even if the flag write below fails: keeping "armed" on would leave
        // the tick on with no worker left to end it, and re-arming is the user's retry.
        DRAG_ARMED.store(false, Ordering::SeqCst);
        if let Err(error) = window.set_ignore_cursor_events(true) {
            eprintln!("allice: could not restore overlay click-through: {error}");
            return;
        }
        strip_overlay_frame(&window);
    });
    if let Err(error) = task {
        eprintln!("allice: could not schedule the overlay click-through restore: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Later sub-plans and the capability file address these windows by label, so a rename
    /// here would silently break them.
    #[test]
    fn window_labels_are_the_documented_ones() {
        assert_eq!(CHAT_LABEL, "chat");
        assert_eq!(SETTINGS_LABEL, "settings");
    }

    /// "Show chat" must not hide a *minimized* window: `IsWindowVisible` stays true while a
    /// window is minimized, so the old guard answered "bring it back" with "put it away".
    /// The reveal path (`show_chat`) unminimizes, shows and focuses, so the guard is the whole
    /// fix — the needles are split so the assertion cannot match its own text.
    #[test]
    fn show_chat_does_not_hide_a_minimized_window() {
        let source = include_str!("windows.rs");
        assert!(
            source.contains(concat!("is_visible()? && !", "window.is_minimized()")),
            "the chat toggle's hide guard must exclude minimized windows"
        );
    }

    /// "Drag avatar" must never arm invisibly: a hidden overlay has to be revealed and a
    /// missing one created, or the menu item looks dead while it silently lifts click-through
    /// for eight seconds with nothing on screen to drag.
    #[test]
    fn drag_mode_reveals_or_creates_the_overlay_before_arming() {
        let source = include_str!("windows.rs");
        let start = source
            .find("pub fn begin_drag_mode")
            .expect("begin_drag_mode exists");
        let end = start
            + source[start..]
                .find("\n}\n")
                .expect("the function body ends");
        let body = &source[start..end];
        assert!(
            body.contains(concat!("reveal_overlay(app, &", "window, caret_target())")),
            "a hidden overlay must be revealed before drag mode arms"
        );
        assert!(
            body.contains(concat!("open_overlay_window(", "app)")),
            "a missing overlay must be created, not silently ignored"
        );
    }

    /// The eight-second restore must not fire while the user is still holding the window: the
    /// OS move loop keeps the window under their hand, and restoring mid-drag flips the cursor
    /// flags during the drag. The worker waits for the movement to go quiet first.
    #[test]
    fn the_drag_worker_waits_for_the_drag_to_end_before_restoring() {
        let source = include_str!("windows.rs");
        let start = source
            .find("pub fn begin_drag_mode")
            .expect("begin_drag_mode exists");
        let end = start
            + source[start..]
                .find("\n}\n")
                .expect("the function body ends");
        let body = &source[start..end];
        assert!(
            body.contains(concat!(
                "movement_settled(monotonic_ms(), ",
                "OVERLAY_MOVED_AT_MS"
            )),
            "the restore must wait for the movement to go quiet"
        );
    }

    /// After a drag ends (movement quiet), the frame the OS repaints during the move loop must
    /// be stripped once, on the main thread.
    #[test]
    fn a_settled_movement_strips_the_frame_once_on_the_main_thread() {
        let source = include_str!("windows.rs");
        let start = source
            .find("pub fn watch_overlay_moves")
            .expect("the watcher exists");
        let end = start + source[start..].find("\n}\n").expect("the watcher ends");
        let body = &source[start..end];
        assert!(
            body.contains(concat!("movement_settled(", "now, moved_at)")),
            "the watcher must wait for the movement to go quiet"
        );
        assert!(
            body.contains(concat!("strip_overlay_frame(&", "window)")),
            "a settled drag must strip the frame"
        );
    }

    /// tao's `apply_diff` re-adds the caption bits on every flag rewrite, and not every
    /// rewrite has a strip behind it — the user measured "sometimes the top border where
    /// the window's name is appears", cleared by hand by re-arming "Drag avatar" (which is
    /// literally this strip). The move watcher doubles as the caption watchdog: reading the
    /// style words is one cheap call, so every tick strips whatever frame bits returned,
    /// whichever path re-added them.
    #[test]
    fn the_move_watcher_strips_a_caption_that_came_back() {
        let source = include_str!("windows.rs");
        let body = body_of(source, "pub fn watch_overlay_moves");
        assert!(
            body.contains("GetWindowLongPtrW") && body.contains("GWL_STYLE"),
            "the watcher must read the live style words every tick"
        );
        assert!(
            body.contains("OVERLAY_FRAME_BITS"),
            "the watcher must compare them against the caption mask"
        );
    }

    /// The settings window must never be created at boot, only by `open_settings_window`.
    #[test]
    fn settings_window_is_not_declared_for_startup() {
        let config = include_str!("../tauri.conf.json");
        assert!(
            !config.contains(SETTINGS_LABEL),
            "declaring the settings window in tauri.conf.json would create it at startup"
        );
    }

    /// The two windows load two different documents; swapping them would show the chat page
    /// in the settings window.
    #[test]
    fn settings_window_loads_the_settings_entry() {
        assert_eq!(SETTINGS_ENTRY, "settings.html");
        assert_ne!(SETTINGS_ENTRY, "index.html");
    }

    /// The chat window must keep the default entry (`index.html`): an explicit `url` in the
    /// window config would silently redirect it.
    #[test]
    fn chat_window_keeps_the_default_entry() {
        let config = include_str!("../tauri.conf.json");
        assert!(!config.contains("\"url\""));
        assert!(config.contains("\"label\": \"chat\""));
    }

    /// The capability file (`capabilities/overlay.json`), the tray and every later overlay
    /// module address this window by label, so a rename here would break them silently.
    #[test]
    fn overlay_label_is_the_documented_one() {
        assert_eq!(OVERLAY_LABEL, "overlay");
    }

    /// The overlay is a third Vite entry: pointing it at the settings or chat document would
    /// render the wrong page inside a transparent, undecorated window.
    #[test]
    fn overlay_window_loads_the_overlay_entry() {
        assert_eq!(OVERLAY_ENTRY, "overlay.html");
        assert_ne!(OVERLAY_ENTRY, SETTINGS_ENTRY);
        assert_ne!(OVERLAY_ENTRY, "index.html");
    }

    /// Same rule as the settings window, and the reason the tauri#14019 note exists: a window
    /// declared in `tauri.conf.json` is created by Tauri's own boot sequence, outside the
    /// serialized creation path `open_overlay_window` provides — and that path is the one this
    /// window keeps even when it is shown at startup.
    #[test]
    fn overlay_window_is_not_declared_for_startup() {
        let config = include_str!("../tauri.conf.json");
        assert!(
            !config.contains(OVERLAY_LABEL),
            "declaring the overlay window in tauri.conf.json would create it at startup"
        );
    }

    /// `OVERLAY_SIZE` is the size the window is *created* at, before the anchor runs.
    ///
    /// The footprint contract is 360 × 520 **physical** pixels on every display, enforced by
    /// `OVERLAY_PHYSICAL_SIZE` + `logicalSizeFor` in `src/pages/overlay/monitor-placement.ts`: this
    /// constant is logical, so on a 150 % monitor the anchored window ends up 240 × 346.67 logical
    /// to stay 360 × 520 physical. The two numbers agreeing here only keeps the first frame the
    /// right shape; a change to one without the other is still a defect the live probe would show.
    #[test]
    fn overlay_size_is_the_initial_creation_size() {
        assert_eq!(OVERLAY_SIZE, (360.0, 520.0));
    }

    /// The overlay listens for this exact name (`AVATAR_CONFIG_EVENT` in `src/shared/avatar.ts`)
    /// and the Settings tab emits to it; a rename on either side would be a silent no-op — the
    /// overlay would simply never re-read its settings.
    #[test]
    fn avatar_config_event_name_is_the_documented_one() {
        assert_eq!(AVATAR_CONFIG_EVENT, "allice://avatar-config");
        let shared = include_str!("../../src/shared/avatar.ts");
        assert!(
            shared.contains(concat!(
                "AVATAR_CONFIG_EVENT = \"",
                "allice://avatar-config\""
            )),
            "src/shared/avatar.ts must carry the same event name"
        );
    }

    /// "Drag avatar" is an eight-second window: shorter and click-through returns while the
    /// user is still holding the window, longer and the overlay swallows clicks for too long.
    #[test]
    fn drag_mode_lasts_eight_seconds() {
        assert_eq!(OVERLAY_DRAG_SECS, 8);
    }

    /// "Drag avatar" must be disarmable from the menu: the second click takes a newer
    /// generation (so the arming worker can no longer restore) and restores click-through
    /// once the movement goes quiet — the same bounded wait, because the user may still be
    /// holding the window in the OS move loop.
    #[test]
    fn disarming_drag_mode_takes_the_token_and_waits_for_quiet() {
        let source = include_str!("windows.rs");
        let body = body_of(source, "pub fn end_drag_mode");
        assert!(
            body.contains(concat!("DRAG_ARMED.swap(", "false")),
            "a disarm on an unarmed mode is a no-op, not a click-through write"
        );
        assert!(
            body.contains(concat!("DRAG_GENERATION.fetch_", "add")),
            "the disarm must invalidate the arming worker's token"
        );
        assert!(
            body.contains(concat!("movement_settled(", "monotonic_ms()")),
            "the disarm must not flip cursor flags mid-move"
        );
        assert!(
            body.contains(concat!("restore_click_through(&", "handle, generation)")),
            "the disarm must restore click-through"
        );
    }

    /// `DRAG_ARMED` is the tick's source of truth: set only after the cursor lift succeeds,
    /// cleared by whichever worker ends the mode — or the tray's tick would lie in one
    /// direction or the other.
    #[test]
    fn the_armed_flag_is_set_after_the_lift_and_cleared_by_the_restore() {
        let source = include_str!("windows.rs");
        let begin = body_of(source, "pub fn begin_drag_mode");
        let lift = begin
            .find("set_ignore_cursor_events(")
            .expect("the cursor lift exists");
        let armed = begin
            .find("DRAG_ARMED.store(")
            .expect("the armed flag is set on arming");
        assert!(
            armed > lift,
            "the armed flag must be set only after the cursor lift succeeds"
        );
        let restore = body_of(source, "fn restore_click_through");
        assert!(
            restore.contains(concat!("DRAG_ARMED.store(", "false")),
            "the restore must clear the armed flag, or the tick never goes off"
        );
        assert!(
            source.contains(concat!("pub fn drag_mode_", "active()")),
            "the tray's tick and toggle decision read this published state"
        );
    }

    /// The title is what the shell's taskbar/Alt-Tab entry reads. Without it the window keeps
    /// the toolkit default and the entry says "Tauri App" (node 3.3), so both halves are
    /// pinned: the constant and the builder that consumes it.
    #[test]
    fn overlay_window_is_titled() {
        assert_eq!(OVERLAY_TITLE, "Allice Avatar");
        let source = include_str!("windows.rs");
        // Split so this assertion cannot match its own source text.
        assert!(
            source.contains(concat!(".title(", "OVERLAY_TITLE)")),
            "the overlay builder must call .title(OVERLAY_TITLE)"
        );
    }

    /// The overlay must never take the caret. `focusable(false)` is tao's `WS_EX_NOACTIVATE`,
    /// which covers the mouse (a click cannot activate the window); the keyboard half is the
    /// foreground restore in [`reveal_overlay`], because `SW_SHOW` activates regardless of the
    /// style — both were measured on the live window in this pass.
    #[test]
    fn overlay_window_is_built_non_focusable() {
        let source = include_str!("windows.rs");
        assert!(
            source.contains(concat!(".focusable(", "false)")),
            "the overlay builder must be built with .focusable(false)"
        );
    }

    /// The overlay must be built **without** the undecorated-shadow reserve. While tao's
    /// `MARKER_UNDECORATED_SHADOW` is set (Tauri's `shadow` flag, on by default), tao's
    /// `WM_NCCALCSIZE` handler insets the client rect by the DWM frame margins instead of
    /// returning the true borderless result — measured on the live window with
    /// `scripts/overlay-border-probe.ps1`: window rect 376x528 against webview content
    /// 360x520 offset +8, an 8 px rim on the left/right/bottom that no Allice layer covers.
    /// The OS move loop repaints that rim opaque, which is the drag border that survived
    /// every style/composite fix. `shadow(false)` makes tao return `client == window`, so
    /// the rim ceases to exist and the move loop has no surface left to paint.
    #[test]
    fn overlay_window_is_built_without_a_shadow_reserve() {
        let source = include_str!("windows.rs");
        assert!(
            source.contains(concat!(".shadow(", "false)")),
            "the overlay builder must disable the undecorated-shadow reserve: it is the \
             surface the OS move loop paints as the drag border"
        );
    }

    /// `decorations(false)` alone leaves the caption frame on this tao version (node 3.3
    /// measured `0x14CB0000` / `0x000C0138` on the live window), so the masks are checked
    /// against exactly those two words: every decoration bit goes, and every bit the other
    /// proven behaviours rely on — topmost, layered/transparent, click-through,
    /// app-window/tab-list, visible — stays.
    #[test]
    fn overlay_frame_masks_strip_the_measured_styles() {
        const MEASURED_STYLE: u32 = 0x14CB_0000;
        const MEASURED_EX_STYLE: u32 = 0x000C_0138;

        assert_eq!(OVERLAY_FRAME_BITS, 0x00CF_0000);
        // Removes caption (border+dlgframe), system menu, minimize and maximize box.
        assert_eq!(MEASURED_STYLE & OVERLAY_FRAME_BITS, 0x00CB_0000);
        // Keeps WS_VISIBLE | WS_CLIPSIBLINGS.
        assert_eq!(MEASURED_STYLE & !OVERLAY_FRAME_BITS, 0x1400_0000);

        assert_eq!(OVERLAY_EDGE_BITS, 0x0002_0300);
        // Removes WS_EX_WINDOWEDGE.
        assert_eq!(MEASURED_EX_STYLE & OVERLAY_EDGE_BITS, 0x0000_0100);
        // Keeps WS_EX_LAYERED | WS_EX_APPWINDOW | WS_EX_TRANSPARENT | WS_EX_ACCEPTFILES |
        // WS_EX_TOPMOST — the four proven behaviours of node 3.3.
        assert_eq!(MEASURED_EX_STYLE & !OVERLAY_EDGE_BITS, 0x000C_0038);
    }

    /// The style words only stop the *shell* from painting a frame. DWM renders the non-client
    /// area of top-level windows on its own (`DWMNCRP_ENABLED` by default), and on the user's
    /// machine that is the thin border a move loop resurfaces and the style strip alone cannot
    /// remove. The strip must disable the policy too.
    #[test]
    fn the_frame_strip_disables_dwm_non_client_rendering() {
        let source = include_str!("windows.rs");
        let strip = body_of(source, "fn strip_overlay_frame");
        assert!(
            strip.contains("DwmSetWindowAttribute"),
            "the strip must tell DWM to stop painting the non-client frame"
        );
        assert!(
            strip.contains(concat!("DWMWA_NCRENDERING_", "POLICY")),
            "the attribute addressed must be the non-client rendering policy"
        );
        assert!(
            strip.contains(concat!("DWMNCRP_", "DISABLED")),
            "the policy value must be disabled"
        );
    }

    /// The caret watcher only works if two constants agree with the stack: the tray-icon helper
    /// window must be excluded (it is what the tray menu leaves in the foreground), and the
    /// sampling interval must be short enough to have seen the window the user was typing in
    /// before they clicked the tray. The live behaviour is verified on screen; this pins the two
    /// assumptions a refactor could silently break.
    #[test]
    fn the_caret_watcher_knows_the_tray_and_samples_often() {
        assert!(
            NON_USER_WINDOW_CLASSES.contains(&"tray_icon_app"),
            "tray-icon's hidden window holds the foreground after a menu action; remembering it \
             would hand the caret straight back to nowhere"
        );
        assert!(
            !NON_USER_WINDOW_CLASSES.contains(&TAURI_WINDOW_CLASS),
            "the chat window is a legitimate caret holder and must stay eligible"
        );
        assert!(
            CARET_WATCH_INTERVAL <= Duration::from_millis(250),
            "a slower sample could miss the window the user was typing in"
        );
    }

    /// An unregistered command fails at the IPC boundary with "command not found": the tray
    /// path would still work, so nothing in the UI would reveal the omission.
    #[test]
    fn show_overlay_is_registered_for_ipc() {
        let source = include_str!("main.rs");
        assert!(source.contains("windows::show_overlay"));
    }

    /// The capability file (`capabilities/confirm.json`), the Rust builder and the page all address
    /// this window by label, so a rename here would break them silently.
    #[test]
    fn confirm_labels_are_the_documented_ones() {
        assert_eq!(CONFIRM_LABEL, "confirm");
        assert_eq!(CONFIRM_ENTRY, "confirm.html");
        assert_ne!(CONFIRM_ENTRY, SETTINGS_ENTRY);
        assert_ne!(CONFIRM_ENTRY, OVERLAY_ENTRY);
        assert_ne!(CONFIRM_ENTRY, "index.html");
        assert_eq!(CONFIRM_SIZE, (560.0, 320.0));
        assert_eq!(CONFIRM_MIN_SIZE, (420.0, 260.0));
        assert_eq!(CONFIRM_TITLE, "Confirm action");
    }

    /// Same rule as the settings and overlay windows: a window declared in `tauri.conf.json` is
    /// created at boot, and this one must exist only while an action is waiting for an answer.
    #[test]
    fn confirm_window_is_not_declared_for_startup() {
        let config = include_str!("../tauri.conf.json");
        assert!(
            !config.contains(CONFIRM_LABEL),
            "declaring the confirm window in tauri.conf.json would create it at startup"
        );
    }

    /// The source of `fn name` up to its closing brace, so an assertion cannot match the test
    /// module's own string literals.
    fn body_of<'a>(source: &'a str, signature: &str) -> &'a str {
        let begin = source
            .find(signature)
            .unwrap_or_else(|| panic!("{signature} must exist"));
        let end = source[begin..]
            .find("\n}\n")
            .unwrap_or_else(|| panic!("{signature} must end"));
        &source[begin..begin + end]
    }

    /// 2.2(b): the flags are what make this window a decision surface — always on top so it is not
    /// buried, focused so the keyboard answer works, fixed size so it reads as one question, and
    /// decorated so it can be moved and closed like any other window. Each one is asserted in the
    /// builder itself, because a constant alone would not survive the flag being dropped there.
    #[test]
    fn confirm_window_flags_are_the_documented_ones() {
        let source = include_str!("windows.rs");
        let builder = body_of(source, "fn create_or_focus_confirm");
        for expected in [
            ".title(CONFIRM_TITLE)",
            ".inner_size(width, height)",
            ".min_inner_size(min_width, min_height)",
            ".resizable(false)",
            ".always_on_top(true)",
            ".center()",
            ".focused(true)",
            ".decorations(true)",
        ] {
            assert!(
                builder.contains(expected),
                "the confirm builder must call {expected}"
            );
        }
        // The size constants are the ones the builder consumed, not two numbers that drifted.
        assert!(builder.contains("CONFIRM_SIZE"));
        assert!(builder.contains("CONFIRM_MIN_SIZE"));
    }

    /// 2.2(b), the one-window half: the pure table says a second request focuses, and the entry
    /// point consults the existing window *before* taking the in-flight flag — so a request that
    /// arrives after the first window was built never queues a second creation.
    #[test]
    fn a_second_confirm_request_focuses_the_existing_window() {
        assert_eq!(confirm_action(true), ConfirmAction::Focus);
        assert_eq!(confirm_action(false), ConfirmAction::Create);

        let source = include_str!("windows.rs");
        let entry = body_of(source, "pub fn open_confirm_window");
        let focus = entry.find("if focus_existing_confirm(app)?").expect(
            "open_confirm_window must ask for the existing window before it creates anything",
        );
        let create = entry
            .find("CONFIRM_PENDING.swap(true")
            .expect("open_confirm_window must take the single-flight flag");
        assert!(
            focus < create,
            "the existing window has to win over the in-flight flag, as in open_settings_window"
        );
        // The worker re-checks too: a creation that finished while this request was queued must
        // focus the window that exists instead of failing on the label.
        let worker = body_of(source, "fn create_or_focus_confirm");
        assert!(worker.starts_with("fn create_or_focus_confirm"));
        assert!(worker.contains("if focus_existing_confirm(app)?"));
    }

    /// 2.2(a)+(b) failure path: a worker thread that cannot be spawned must clear the flag and
    /// report the error, and a failed creation must be logged rather than swallowed.
    #[test]
    fn confirm_window_failures_are_reported() {
        let source = include_str!("windows.rs");
        let entry = body_of(source, "pub fn open_confirm_window");
        assert!(
            entry.contains("eprintln!(\"allice: could not open the confirm window: {error}\")"),
            "a failed creation has to be logged, as open_settings_window does"
        );
        assert_eq!(
            entry
                .matches("CONFIRM_PENDING.store(false, Ordering::SeqCst)")
                .count(),
            2,
            "both the worker's first line and the spawn-failure arm must clear the flag"
        );
    }

    /// 2.2(c): an unregistered command fails only at runtime, so the registration is pinned here.
    #[test]
    fn show_confirm_is_registered_for_ipc() {
        let source = include_str!("main.rs");
        assert!(source.contains("windows::show_confirm"));
    }

    /// 2.2(d): the confirm window is the only one named by its capability file, and it needs
    /// exactly `core:default` plus `core:window:allow-close` (the page closes itself). The baseline
    /// file must stay untouched: adding `confirm` to `default.json` would hand the page the store
    /// and HTTP plugins it does not use.
    #[test]
    fn confirm_capability_file_scopes_the_window() {
        let capability = include_str!("../capabilities/confirm.json");
        assert!(capability.contains("\"windows\": [\"confirm\"]"));
        assert!(capability.contains("\"core:default\""));
        assert!(capability.contains("\"core:window:allow-close\""));
        assert!(!capability.contains("store:"));
        assert!(!capability.contains("http:"));

        let baseline = include_str!("../capabilities/default.json");
        assert!(
            !baseline.contains(CONFIRM_LABEL),
            "the baseline capability set must not gain the confirm window"
        );
    }

    // ---------------------------------------------------------------------------------------
    // The first-run setup window (SP-8 5.1)
    // ---------------------------------------------------------------------------------------

    /// The capability file, the shell, the page and its entry document all address this window by
    /// label, so a rename here would break them silently.
    #[test]
    fn wizard_labels_are_the_documented_ones() {
        assert_eq!(WIZARD_LABEL, "wizard");
        assert_eq!(WIZARD_ENTRY, "wizard.html");
        assert_ne!(WIZARD_ENTRY, "index.html");
        assert_ne!(WIZARD_ENTRY, SETTINGS_ENTRY);
        assert_ne!(WIZARD_ENTRY, OVERLAY_ENTRY);
        assert_ne!(WIZARD_ENTRY, CONFIRM_ENTRY);
        assert_eq!(WIZARD_TITLE, "Allice Setup");
        // Big enough for the step list plus one card, and never so small the two columns collide.
        assert_eq!(WIZARD_SIZE, (880.0, 680.0));
        assert_eq!(WIZARD_MIN_SIZE, (680.0, 560.0));
        assert!(WIZARD_MIN_SIZE.0 <= WIZARD_SIZE.0 && WIZARD_MIN_SIZE.1 <= WIZARD_SIZE.1);
    }

    /// Same rule as every other on-demand window: a window declared in `tauri.conf.json` is
    /// created at boot, which would open setup on a profile that already has a document.
    #[test]
    fn wizard_window_is_not_declared_for_startup() {
        let config = include_str!("../tauri.conf.json");
        assert!(
            !config.contains(WIZARD_LABEL),
            "declaring the setup window in tauri.conf.json would create it at startup"
        );
    }

    /// The single-window rule, mirrored from `open_confirm_window`: the existing window wins
    /// before the in-flight flag, and the worker re-checks before creating.
    #[test]
    fn a_second_wizard_request_focuses_the_existing_window() {
        let source = include_str!("windows.rs");
        let entry = body_of(source, "fn open_wizard(app: &AppHandle, gate_chat: bool)");
        let focus = entry
            .find("if focus_existing_wizard(app)?")
            .expect("open_wizard must ask for the existing window before it creates anything");
        let create = entry
            .find("WIZARD_PENDING.swap(true")
            .expect("open_wizard must take the single-flight flag");
        assert!(
            focus < create,
            "the existing window has to win over the in-flight flag, as in open_confirm_window"
        );

        let worker = body_of(source, "fn create_or_focus_wizard");
        assert!(worker.contains("if focus_existing_wizard(app)?"));

        // Both public entry points go through the one shared half.
        let settings_path = body_of(source, "pub fn open_wizard_window(app: &AppHandle)");
        assert!(settings_path.contains("open_wizard(app, false)"));
        let first_run = body_of(source, "pub fn open_first_run_wizard(app: &AppHandle)");
        assert!(first_run.contains("open_wizard(app, true)"));
    }

    /// 5.1: setup is the only thing on screen on a first run — the chat is hidden, and hidden
    /// only *after* the setup window really exists (a failed creation must not blank the app).
    #[test]
    fn the_first_run_gate_hides_the_chat_only_after_the_window_exists() {
        let source = include_str!("windows.rs");
        let worker = body_of(source, "fn create_or_focus_wizard");
        let built = worker
            .find(".build()?;")
            .expect("the setup window is built before anything is hidden");
        let hidden = worker
            .find("hide_chat(app)")
            .expect("the first-run gate must hide the chat window");
        assert!(
            built < hidden,
            "the chat may only be hidden once the setup window exists"
        );
        assert!(
            worker.contains("if gate_chat {"),
            "the gate must be conditional: Run setup again keeps the chat where it is"
        );

        let hide = body_of(source, "fn hide_chat(app: &AppHandle)");
        assert!(
            hide.contains("window.hide()"),
            "hiding, never closing: the page keeps its state and the tray can reveal it"
        );
    }

    /// A worker that cannot be spawned must clear the flag and report the error, exactly like the
    /// other three windows: a stuck flag would make every later request a silent no-op.
    #[test]
    fn wizard_window_failures_are_reported() {
        let source = include_str!("windows.rs");
        let entry = body_of(source, "fn open_wizard(app: &AppHandle, gate_chat: bool)");
        assert!(
            entry.contains("eprintln!(\"allice: could not open the setup window: {error}\")"),
            "a failed creation has to be logged"
        );
        assert_eq!(
            entry
                .matches("WIZARD_PENDING.store(false, Ordering::SeqCst)")
                .count(),
            2,
            "both the worker's first line and the spawn-failure arm must clear the flag"
        );
    }

    /// `finish_wizard` is the documented end of the flow: close setup, then reveal the chat.
    #[test]
    fn finishing_setup_closes_the_window_and_reveals_the_chat() {
        let source = include_str!("windows.rs");
        let finish = body_of(source, "pub async fn finish_wizard");
        let close = finish
            .find("window.close()")
            .expect("finish_wizard must close the setup window");
        let reveal = finish
            .find("show_chat(&app)")
            .expect("finish_wizard must reveal the chat window");
        assert!(close < reveal, "close setup first, then show the chat");
    }

    /// An unregistered command fails only at runtime — and a wizard that cannot close itself
    /// would leave a first-run profile stuck behind its own window.
    #[test]
    fn the_setup_commands_are_registered_for_ipc() {
        let source = include_str!("main.rs");
        assert!(source.contains("windows::show_wizard"));
        assert!(source.contains("windows::finish_wizard"));
    }

    /// The wizard needs the store plugin (it writes the document at finish), so it joins the
    /// baseline capability set — and the confirm window must stay out of it.
    #[test]
    fn wizard_capability_is_the_baseline_set() {
        let baseline = include_str!("../capabilities/default.json");
        assert!(baseline.contains("\"chat\", \"settings\", \"wizard\""));
        assert!(baseline.contains("store:allow-save"));

        let confirm = include_str!("../capabilities/confirm.json");
        assert!(!confirm.contains(WIZARD_LABEL));
    }
}
