//! Caret hand-back around the tray and the overlay (Windows only).
//!
//! The tray menu and `show()` both steal the foreground on Windows; this module remembers where the
//! user was typing and gives the foreground back. It is all Win32, so every other platform gets
//! no-op stand-ins with the same API and the rest of `windows.rs` stays platform-neutral.

pub use imp::{current_target, hand_back, own_target, strip_overlay_frame, watch_caret, Target};

#[cfg(windows)]
mod imp {
    use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
    use std::time::Duration;

    use tauri::WebviewWindow;
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetClassNameW, GetForegroundWindow, GetWindowLongPtrW, GetWindowTextLengthW, GetWindowTextW,
        GetWindowThreadProcessId, IsWindow, IsWindowVisible, SetForegroundWindow, SetWindowLongPtrW,
        SetWindowPos, GWL_EXSTYLE, GWL_STYLE, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE,
        SWP_NOSIZE, SWP_NOZORDER, WS_CAPTION, WS_EX_CLIENTEDGE, WS_EX_STATICEDGE, WS_EX_WINDOWEDGE,
        WS_MAXIMIZEBOX, WS_MINIMIZEBOX, WS_SYSMENU, WS_THICKFRAME,
    };

    use super::super::OVERLAY_TITLE;

    /// A foreground-window handle that can cross a thread hop (`HWND` is a raw pointer, so it is
    /// carried as an integer and turned back into a handle where it is used).
    #[derive(Clone, Copy)]
    pub struct Target(isize);

    /// [`caret_target`], wrapped for callers outside this module.
    pub fn current_target() -> Target {
        Target(caret_target() as isize)
    }

    /// The overlay's own handle, or null when it cannot be read.
    pub fn own_target(window: &WebviewWindow) -> Target {
        Target(window.hwnd().ok().map_or(0, |hwnd| hwnd.0 as isize))
    }

    /// [`restore_caret`], wrapped for callers outside this module.
    pub fn hand_back(target: Target, own: Target) {
        restore_caret(target.0 as HWND, own.0 as HWND);
    }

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
    pub fn strip_overlay_frame(window: &WebviewWindow) {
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

    #[cfg(test)]
    mod tests {
        use super::*;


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
    }
}

#[cfg(not(windows))]
mod imp {
    use tauri::WebviewWindow;

    // No foreground stealing to undo here yet; the macOS equivalent belongs to the overlay port.
    #[derive(Clone, Copy)]
    pub struct Target;

    pub fn current_target() -> Target {
        Target
    }

    pub fn own_target(_window: &WebviewWindow) -> Target {
        Target
    }

    pub fn hand_back(_target: Target, _own: Target) {}

    pub fn strip_overlay_frame(_window: &WebviewWindow) {}

    pub fn watch_caret() {}
}
