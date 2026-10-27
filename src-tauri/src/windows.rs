//! Window lifecycle for the Allice shell.
//!
//! Only `chat` is declared in `tauri.conf.json`, so only `chat` exists at startup. `settings` and
//! `overlay` are created on demand: booting every window hurts startup time and runs into the
//! known multi-monitor window bug (tauri#14019), which is also why any further window must be
//! created after them, one at a time.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::Duration;

use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

mod caret;
pub use caret::watch_caret;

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
/// Logical size of the overlay. `src/pages/overlay/roam-math.ts` derives every other size from
/// the same 360 × 520 ratio (`logicalSizeFor`), so the two numbers are one contract.
const OVERLAY_SIZE: (f64, f64) = (360.0, 520.0);
/// Title of the overlay window.
///
/// Only observable in the shell's taskbar/Alt-Tab entry, which the overlay is excluded from
/// today — but that exclusion is a shell side effect (node 3.3), not a window style, so the
/// title must be correct for the day it does show up. Without it the window inherits the
/// toolkit default and the entry reads "Tauri App".
const OVERLAY_TITLE: &str = "Allice Avatar";

/// How long the tray's "Drag avatar" keeps the overlay clickable before click-through returns.
const OVERLAY_DRAG_SECS: u64 = 8;

/// Set while a settings-window creation is in flight.
///
/// Creation is asynchronous, so two requests in the same tick would both observe "no window
/// yet" and race on the `settings` label. The flag turns the loser into a no-op instead.
static SETTINGS_PENDING: AtomicBool = AtomicBool::new(false);

/// Set while an overlay-window creation is in flight — the same race as [`SETTINGS_PENDING`],
/// on the `overlay` label.
static OVERLAY_PENDING: AtomicBool = AtomicBool::new(false);

/// Generation of the newest "Drag avatar" request.
///
/// Every request takes a newer token and a drag worker only restores click-through while its
/// own token is still the newest. A second request therefore *restarts* the eight-second
/// window instead of leaving two timers to fight over the flag — and because the newest worker
/// always runs its restore, the overlay can never be left permanently clickable.
static DRAG_GENERATION: AtomicU64 = AtomicU64::new(0);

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

/// Opens the avatar overlay, or shows the existing one instead of creating a second.
///
/// Mirrors [`open_settings_window`] for the same two reasons: creation is handed to a worker
/// thread because building a WebView2 window inside a Win32 message dispatch deadlocks (the
/// known-issues note on `WebviewWindowBuilder::new`), and the pending flag turns a second
/// request in the same tick into a no-op. The overlay is also the window the tauri#14019 note
/// is about: asked for on demand, created serially, never at boot.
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
            let own = caret::own_target(&window);
            caret::hand_back(caret::current_target(), own);
            Ok(())
        }
        Some(window) => reveal_overlay(app, &window, caret::current_target()),
        None => open_overlay_window(app),
    }
}

/// Tray "Drag avatar": accepts the mouse for [`OVERLAY_DRAG_SECS`], then restores click-through
/// whether or not the user ever dragged.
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
        eprintln!("allice: drag mode needs the overlay window; open it first");
        return;
    };
    if let Err(error) = window.set_ignore_cursor_events(false) {
        // Nothing was disturbed — no token was taken, so an earlier worker (if any) still owns
        // the restore and this call must not cancel a drag that is still running.
        eprintln!("allice: could not make the overlay draggable: {error}");
        return;
    }
    // The cursor flag is part of tao's style flag set, so lifting it rewrote both style words
    // and put the caption frame back. Drag mode is about to make the window visible and
    // clickable — exactly when a 1 px border would show up — so strip it again.
    caret::strip_overlay_frame(&window);

    // "Drag avatar" is reached through the same tray menu as the toggle, so it inherits the same
    // caret problem: hand the foreground back before the user starts dragging.
    let own = caret::own_target(&window);
    caret::hand_back(caret::current_target(), own);

    let generation = DRAG_GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
    let handle = app.clone();
    let spawned = std::thread::Builder::new()
        .name("allice-overlay-drag".to_owned())
        .spawn(move || {
            std::thread::sleep(Duration::from_secs(OVERLAY_DRAG_SECS));
            restore_click_through(&handle, generation);
        });
    if let Err(error) = spawned {
        // No worker will fire, and taking the token above released the previous one, so this
        // thread has to restore click-through itself or the overlay stays clickable forever.
        eprintln!("allice: could not start the overlay drag timer: {error}");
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
    let previous = caret::current_target();
    let window =
        WebviewWindowBuilder::new(app, OVERLAY_LABEL, WebviewUrl::App(OVERLAY_ENTRY.into()))
            .title(OVERLAY_TITLE)
            .inner_size(width, height)
            .transparent(true)
            .decorations(false)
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
fn reveal_overlay(
    app: &AppHandle,
    window: &WebviewWindow,
    previous: caret::Target,
) -> tauri::Result<()> {
    let window = window.clone();
    app.run_on_main_thread(move || {
        let own = caret::own_target(&window);
        if let Err(error) = window.show() {
            eprintln!("allice: could not show the overlay window: {error}");
            return;
        }
        caret::hand_back(previous, own);
        caret::strip_overlay_frame(&window);
    })
}

/// Reports whether the overlay window already existed, showing it when it did.
///
/// Unlike [`focus_existing_settings`] this never focuses: see [`toggle_overlay`].
fn focus_existing_overlay(app: &AppHandle) -> tauri::Result<bool> {
    match app.get_webview_window(OVERLAY_LABEL) {
        Some(window) => {
            reveal_overlay(app, &window, caret::current_target())?;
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
        if let Err(error) = window.set_ignore_cursor_events(true) {
            eprintln!("allice: could not restore overlay click-through: {error}");
            return;
        }
        caret::strip_overlay_frame(&window);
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
    /// declared in `tauri.conf.json` is created at boot, which is the path this window avoids.
    #[test]
    fn overlay_window_is_not_declared_for_startup() {
        let config = include_str!("../tauri.conf.json");
        assert!(
            !config.contains(OVERLAY_LABEL),
            "declaring the overlay window in tauri.conf.json would create it at startup"
        );
    }

    /// `logicalSizeFor` in `src/pages/overlay/roam-math.ts` recomputes the window size from
    /// this ratio on every monitor; if the two drift apart the avatar changes shape as it roams.
    #[test]
    fn overlay_size_matches_the_roam_ratios() {
        assert_eq!(OVERLAY_SIZE, (360.0, 520.0));
    }

    /// "Drag avatar" is an eight-second window: shorter and click-through returns while the
    /// user is still holding the window, longer and the overlay swallows clicks for too long.
    #[test]
    fn drag_mode_lasts_eight_seconds() {
        assert_eq!(OVERLAY_DRAG_SECS, 8);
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

    /// An unregistered command fails at the IPC boundary with "command not found": the tray
    /// path would still work, so nothing in the UI would reveal the omission.
    #[test]
    fn show_overlay_is_registered_for_ipc() {
        let source = include_str!("main.rs");
        assert!(source.contains("windows::show_overlay"));
    }
}
