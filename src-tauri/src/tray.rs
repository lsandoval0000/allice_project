//! System tray icon and menu.
//!
//! The tray is the shell's always-available surface: closing the chat window hides it here
//! (see `main.rs`), and its Quit item is the only way to end the process.
//!
//! The *Listening* item is the second voice trigger (R-003): there is no wake word, so a turn can
//! start from the global hotkey, from this item, or from the VAD in open-mic mode. The item is a
//! check mark whose state follows `GET /voice/status` once per second — the menu cannot know the
//! loop's state on its own, and guessing would make the tick lie.
//!
//! The *Show chat* item is the chat window's visibility switch, and the menu's **only** chat
//! item: "Open chat" was removed as a menu entry because the two answered the same click with
//! the same visible result half the time. The tick is polled from the real window every half
//! second — the same mechanism, for the same reason, as *Listening*: closing the window with
//! its own × hides it to the tray without telling the menu, so a hard-coded tick would lie.
//! Bringing the chat to **front** is the tray icon's left click (`TrayAction::OpenChat`,
//! dispatched directly, never through the menu id routing).
//!
//! The two *avatar* items are both check items owned by the same polling discipline: "Show
//! avatar" mirrors the overlay's real visibility (the window is created at startup by `setup`
//! and by the item itself afterwards), and "Drag avatar" is a *mode* the shell owns end to end —
//! lifted by the first click, ended by the timer or by a second click that disarms it.
//!
//! The tray **icon** reports what the shell is doing, in one place, because it is the only surface
//! that is visible while the chat window is hidden. There are five states and one rule of
//! precedence:
//!
//! * the shell's own state — idle (the app icon), listening, thinking, speaking, and
//!   confirmation-pending — from `assets/icons/tray-<state>-32x32.png`, polled once a second in
//!   `triggers::watch_tray`;
//! * the camera variant, `assets/icons/tray-camera-32x32.png`, while the camera is held (a still, a
//!   clip or a watch). That swap is the whole camera indicator (GR-027) — no SSE event, no chat
//!   chip — and it is driven by polling the sidecar once a second in `triggers::watch_camera`;
//! * the camera **wins** while it is held, and releasing it restores the shell state the app is in
//!   at that moment rather than the default: putting the camera down during a reply must leave the
//!   speaking glyph, not the "A".
//!
//! All of it is strictly *reporting*: a tray that cannot be found, an icon that cannot be resolved
//! and a `set_icon` that refuses are each logged and skipped, and neither the voice loop nor a
//! capture is gated on the icon.

use std::sync::{Mutex, PoisonError};
use std::thread;
use std::time::Duration;

use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};

use crate::{triggers, windows};

/// Id of the single tray icon this app owns.
pub const TRAY_ID: &str = "main";

/// The camera-marked tray variant: 32x32, 8-bit RGBA (colour type 6), decoded at compile time.
///
/// `include_image!` reads the PNG during the build and embeds the raw pixels — which is why it
/// panics unless the file is exactly RGBA, and why the `image-png` feature is not needed here.
/// Its path is resolved against `CARGO_MANIFEST_DIR` (`src-tauri/`), exactly like `bundle.icon` in
/// `tauri.conf.json` — hence one `..`, not the two a file-relative `include_bytes!` needs.
pub const CAMERA_ICON: Image<'static> =
    tauri::include_image!("../assets/icons/tray-camera-32x32.png");

/// The four shell-state variants, embedded exactly like [`CAMERA_ICON`]: 32x32, 8-bit RGBA (colour
/// type 6), decoded at compile time. A wrong-format file fails the build, and
/// `the_listening_icon_is_a_32_pixel_rgba_png` and its three siblings fail `cargo test` first with
/// the file's name in the message.
pub const LISTENING_ICON: Image<'static> =
    tauri::include_image!("../assets/icons/tray-listening-32x32.png");
pub const THINKING_ICON: Image<'static> =
    tauri::include_image!("../assets/icons/tray-thinking-32x32.png");
pub const SPEAKING_ICON: Image<'static> =
    tauri::include_image!("../assets/icons/tray-speaking-32x32.png");
pub const PENDING_ICON: Image<'static> =
    tauri::include_image!("../assets/icons/tray-pending-32x32.png");

/// The shell's own tray states, in the order a turn goes through them.
///
/// [`ShellIcon::Idle`] has no PNG: it is the window icon the tray is built with (`bundle.icon` in
/// `tauri.conf.json`), so "the default" is the app's own icon rather than a copy of it that could
/// disagree.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ShellIcon {
    #[default]
    Idle,
    Listening,
    Thinking,
    Speaking,
    /// A confirmation is waiting for an answer (`GET /control/pending` is not empty).
    Pending,
}

impl ShellIcon {
    /// The pixels for this state, or `None` for [`ShellIcon::Idle`] (see the enum).
    fn image(self) -> Option<Image<'static>> {
        match self {
            ShellIcon::Idle => None,
            ShellIcon::Listening => Some(LISTENING_ICON),
            ShellIcon::Thinking => Some(THINKING_ICON),
            ShellIcon::Speaking => Some(SPEAKING_ICON),
            ShellIcon::Pending => Some(PENDING_ICON),
        }
    }
}

/// What the tray is showing: the camera variant, or one of the shell's own states.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum TrayIcon {
    Shell(ShellIcon),
    /// The camera-marked variant, which outranks every shell state (GR-027).
    Camera,
}

/// The tray's icon decision: the two polled inputs plus what was last painted.
///
/// Pure and separate from the `AppHandle` on purpose. The camera's *restore* is the rule worth
/// pinning (a released camera brings back the state the shell is in now, not the default), and
/// that rule is testable here without a running app or a real camera.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct IconState {
    /// The shell's own state, i.e. what a camera release has to restore.
    shell: ShellIcon,
    /// Whether the camera is held.
    camera: bool,
    /// What the last successful `set_icon` painted. `None` means "unknown, paint again".
    painted: Option<TrayIcon>,
}

impl IconState {
    /// What the tray shows the moment [`init`] builds it: the default icon, no camera.
    const BUILT: IconState = IconState {
        shell: ShellIcon::Idle,
        camera: false,
        painted: Some(TrayIcon::Shell(ShellIcon::Idle)),
    };

    /// The icon that belongs on screen right now.
    fn wanted(self) -> TrayIcon {
        if self.camera {
            TrayIcon::Camera
        } else {
            TrayIcon::Shell(self.shell)
        }
    }

    /// Records the shell's state and answers the icon to paint, when that changes the screen.
    ///
    /// While the camera is held the answer is `None` and the state is still recorded: that record
    /// is exactly what the release restores.
    fn set_shell(&mut self, shell: ShellIcon) -> Option<TrayIcon> {
        self.shell = shell;
        self.next()
    }

    /// Records the camera and answers the icon to paint: the camera variant when it is taken, and
    /// the *current* shell state when it is released.
    fn set_camera(&mut self, active: bool) -> Option<TrayIcon> {
        self.camera = active;
        self.next()
    }

    fn next(self) -> Option<TrayIcon> {
        let wanted = self.wanted();
        (self.painted != Some(wanted)).then_some(wanted)
    }

    /// Records a paint the platform accepted, so the next poll does not repeat it.
    fn mark_painted(&mut self, icon: TrayIcon) {
        self.painted = Some(icon);
    }

    /// Forgets what is on screen after a paint that never happened, so the next poll retries
    /// instead of believing an icon it never set.
    fn forget_paint(&mut self) {
        self.painted = None;
    }
}

impl Default for IconState {
    fn default() -> Self {
        Self::BUILT
    }
}

/// The single tray icon's state.
///
/// A module-level `Mutex` rather than an `AppHandle`-managed state: this module owns the only tray,
/// and both poll workers reach it through `run_on_main_thread`, so the lock is held for a handful
/// of instructions and never across a wait.
static ICONS: Mutex<IconState> = Mutex::new(IconState::BUILT);

/// Menu item ids. Doubles as the routing table for [`action_for_menu_id`].
///
/// `open_chat` is gone as an id: the menu keeps one chat item ("Show chat"), and bringing
/// the chat to front is the tray icon's left click, which dispatches [`TrayAction::OpenChat`]
/// directly and never goes through the id routing.
pub const MENU_TOGGLE_CHAT: &str = "toggle_chat";
pub const MENU_LISTEN: &str = "listen";
pub const MENU_TOGGLE_AVATAR: &str = "toggle_avatar";
pub const MENU_DRAG_AVATAR: &str = "drag_avatar";
pub const MENU_SETTINGS: &str = "settings";
pub const MENU_QUIT: &str = "quit";

/// What a tray interaction asks the shell to do.
///
/// Kept as a plain value instead of doing the work inline so the routing is unit-testable
/// without a running Tauri app.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayAction {
    /// Bring the chat window to the front (also the tray icon's left click).
    OpenChat,
    /// Own the chat window's *visibility*: unticking hides it, ticking shows it focused. Separate
    /// from [`TrayAction::OpenChat`] because a check item can only mirror one thing honestly —
    /// visibility — while "Open chat" must keep working when the window is already visible.
    ToggleChat,
    ToggleListen,
    /// Show, hide, or create the avatar overlay — the on/off switch for the companion.
    ToggleAvatar,
    /// Make the overlay clickable for a few seconds so it can be dragged, then re-arm
    /// click-through. The window itself never moves from here: the WebView does the moving,
    /// this side only owns the cursor flag.
    DragAvatar,
    ShowSettings,
    Quit,
    Ignore,
}

/// Maps a menu event id to the action it triggers.
pub fn action_for_menu_id(id: &str) -> TrayAction {
    match id {
        MENU_TOGGLE_CHAT => TrayAction::ToggleChat,
        MENU_LISTEN => TrayAction::ToggleListen,
        MENU_TOGGLE_AVATAR => TrayAction::ToggleAvatar,
        MENU_DRAG_AVATAR => TrayAction::DragAvatar,
        MENU_SETTINGS => TrayAction::ShowSettings,
        MENU_QUIT => TrayAction::Quit,
        _ => TrayAction::Ignore,
    }
}

/// Creates the tray icon and menu. Call once, from `setup`.
///
/// The returned handle is dropped on purpose: `TrayIconBuilder::build` registers a clone in
/// the app's resource table, which keeps the icon alive for the process lifetime.
pub fn init(app: &AppHandle) -> tauri::Result<()> {
    // Checked at build time because the chat window declared in `tauri.conf.json` is visible when
    // `init` runs; the poll owns the state from then on.
    let toggle_chat =
        CheckMenuItem::with_id(app, MENU_TOGGLE_CHAT, "Show chat", true, true, None::<&str>)?;
    // Unchecked at build time: the poll below sets the real state, and a hard-coded
    // "checked" would claim a drag window that is not armed.
    let listen = CheckMenuItem::with_id(app, MENU_LISTEN, "Listening", true, false, None::<&str>)?;
    // Unchecked at build time — truthfully so, because at this instant the overlay really is
    // not up: `setup` creates it at startup through `open_overlay_window`, right after this
    // menu is built, and its window appears on that worker thread a moment later. The tick
    // mirrors the real window via the poll below — the same mechanism as "Show chat", for the
    // same reason: the startup creation is only a request, so the mark is read from the
    // window, never remembered.
    let toggle_avatar = CheckMenuItem::with_id(
        app,
        MENU_TOGGLE_AVATAR,
        "Show avatar",
        true,
        false,
        None::<&str>,
    )?;
    let drag_avatar = CheckMenuItem::with_id(
        app,
        MENU_DRAG_AVATAR,
        "Drag avatar",
        true,
        false,
        None::<&str>,
    )?;
    let settings = MenuItem::with_id(app, MENU_SETTINGS, "Settings", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, MENU_QUIT, "Quit", true, None::<&str>)?;
    // One chat item, not two: "Open chat" and "Show chat" answered the same click with the
    // same visible result half the time, which read as a duplicate entry. The menu's chat
    // surface is "Show chat", the visibility switch; bringing the chat to front is the tray
    // icon's left click (`TrayAction::OpenChat`, which no longer has a menu id).
    // Order is a design decision, pinned by `menu_items_are_in_the_documented_order`:
    // Show chat · Listening · Show avatar · Drag avatar · Settings · Quit.
    let menu = Menu::with_items(
        app,
        &[
            &toggle_chat,
            &listen,
            &toggle_avatar,
            &drag_avatar,
            &settings,
            &quit,
        ],
    )?;

    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .menu(&menu)
        // Left click opens the chat window; the menu belongs to the right click.
        .show_menu_on_left_click(false)
        .tooltip("Allice")
        .on_menu_event(|app, event| dispatch(app, action_for_menu_id(event.id().as_ref())))
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                dispatch(tray.app_handle(), TrayAction::OpenChat);
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    // The caret watcher remembers the window the user last worked in; the avatar's tray actions
    // need it because the tray menu itself moves the foreground onto its hidden window. The
    // frame watcher owns the post-drag strip: a drag's frame artifact has no other owner.
    windows::watch_caret();
    windows::watch_overlay_moves(app);

    builder.build(app)?;
    // The check marks mirror the real state, and the same poll puts the shell's own state on the
    // icon; both are owned by the polls from here on.
    triggers::watch_tray(app, listen);
    // The camera icon is the whole camera indicator (GR-027): one poll of `/vision/status` a
    // second, and a swap when the device is taken or released.
    triggers::watch_camera(app);
    watch_chat_visibility(app, toggle_chat.clone());
    watch_drag_state(app, drag_avatar.clone());
    watch_avatar_visibility(app, toggle_avatar.clone());
    Ok(())
}

/// Puts the shell's own state on the tray icon, unless the camera is holding it.
///
/// Routed through the main thread because a tray handle is only safe to touch there (`set_icon`
/// also marshals itself, so this is the same bargain `triggers::watch_tray` makes). The call is
/// fire-and-forget: this reports state and must never be able to delay the voice loop.
pub fn apply_shell_icon(app: &AppHandle, icon: ShellIcon) {
    let handle = app.clone();
    if let Err(error) = app.run_on_main_thread(move || paint(&handle, Change::Shell(icon))) {
        eprintln!("allice: could not reach the main thread for the state icon: {error}");
    }
}

/// Shows the camera-marked tray icon while the camera is held and, when it is released, the state
/// the shell is in at that moment (not the default: putting the camera down during a reply has to
/// leave the speaking glyph).
///
/// Fire-and-forget for the same reason as [`apply_shell_icon`].
pub fn apply_camera_icon(app: &AppHandle, active: bool) {
    let handle = app.clone();
    if let Err(error) = app.run_on_main_thread(move || paint(&handle, Change::Camera(active))) {
        eprintln!("allice: could not reach the main thread for the camera icon: {error}");
    }
}

/// Which of the tray icon's two inputs changed.
enum Change {
    Shell(ShellIcon),
    Camera(bool),
}

/// The main-thread half of both swaps: record the input, then skip-and-log whatever makes painting
/// impossible.
///
/// Nothing here may panic or abort. The icon is an indicator, not a feature: a tray that is not
/// registered, an icon that cannot be resolved and a `set_icon` the platform refuses all leave the
/// app running with whatever icon it already had.
fn paint(app: &AppHandle, change: Change) {
    let mut state = ICONS.lock().unwrap_or_else(PoisonError::into_inner);
    let wanted = match change {
        Change::Shell(shell) => state.set_shell(shell),
        Change::Camera(active) => state.set_camera(active),
    };
    let Some(wanted) = wanted else { return };

    let Some(tray) = app.tray_by_id(TRAY_ID) else {
        // Forget the paint, so the next poll tries again instead of believing an icon it never set.
        state.forget_paint();
        eprintln!("allice: the tray icon was not applied: the tray `{TRAY_ID}` is not registered");
        return;
    };

    // The pixels, or nothing when that icon cannot be resolved; `icon_image` owns that rule.
    let Some(image) = icon_image(wanted, app.default_window_icon().cloned()) else {
        // The one icon that can be absent at runtime, because it lives in the executable's
        // resources rather than in this crate. Passing `None` to the setter would *remove* the
        // tray icon, so the honest move is to leave it as it is and say so.
        eprintln!(
            "allice: the tray icon for {wanted:?} is unavailable; the tray icon was left as it is"
        );
        state.forget_paint();
        return;
    };

    match tray.set_icon(Some(image)) {
        Ok(()) => state.mark_painted(wanted),
        Err(error) => eprintln!("allice: could not set the tray icon to {wanted:?}: {error}"),
    }
}

/// The pixels for what the tray should show, or `None` when that icon cannot be resolved.
///
/// Pure, so the one case that can really be missing is a test rather than a claim: `Idle` is
/// borrowed from the icon `tauri.conf.json` bundles, while every other state is embedded in this
/// crate at compile time and therefore cannot be absent at runtime.
fn icon_image<'a>(wanted: TrayIcon, default: Option<Image<'a>>) -> Option<Image<'a>> {
    match wanted {
        TrayIcon::Camera => Some(CAMERA_ICON),
        TrayIcon::Shell(ShellIcon::Idle) => default,
        TrayIcon::Shell(icon) => icon.image(),
    }
}

fn dispatch(app: &AppHandle, action: TrayAction) {
    match action {
        TrayAction::OpenChat => report("open chat", windows::show_chat(app)),
        // Hides, never closes: the process keeps running and `main.rs` owns CloseRequested.
        TrayAction::ToggleChat => report("show chat", windows::toggle_chat(app)),
        // Never blocks the menu thread: the trigger reads and posts on its own worker.
        TrayAction::ToggleListen => triggers::toggle_listen(app),
        TrayAction::ToggleAvatar => report("show avatar", windows::toggle_overlay(app)),
        // The tick mirrors the mode and the mode is armed only from here, so the decision
        // reads the real state — not the menu mark, which the OS has already flipped.
        TrayAction::DragAvatar => match drag_request(windows::drag_mode_active()) {
            DragRequest::Arm => windows::begin_drag_mode(app),
            DragRequest::Disarm => windows::end_drag_mode(app),
        },
        TrayAction::ShowSettings => report("settings", windows::open_settings_window(app)),
        // Skips `CloseRequested`, so the hide-to-tray handler cannot swallow the exit.
        TrayAction::Quit => app.exit(0),
        TrayAction::Ignore => {}
    }
}

/// What a "Drag avatar" click means, decided from the real drag state.
///
/// Pure so the decision is testable without a running app: an armed mode disarms (the user
/// ending the lift early), an idle one arms.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DragRequest {
    /// No drag mode is armed: start one.
    Arm,
    /// One is running: end it now.
    Disarm,
}

fn drag_request(mode_active: bool) -> DragRequest {
    if mode_active {
        DragRequest::Disarm
    } else {
        DragRequest::Arm
    }
}

/// How often the Drag-avatar tick is reconciled with the real drag mode.
const DRAG_STATE_POLL: Duration = Duration::from_millis(500);

/// How often the Show-avatar tick is reconciled with the real overlay window.
const AVATAR_VISIBILITY_POLL: Duration = Duration::from_millis(500);

fn report(action: &str, result: tauri::Result<()>) {
    if let Err(error) = result {
        eprintln!("allice: tray action `{action}` failed: {error}");
    }
}

/// How often the "Show chat" tick is reconciled with the real window.
///
/// The same reasoning as the voice poll: fast enough that a menu opened right after the × cannot
/// show a stale tick, slow enough to be one `is_visible()` per half second.
const CHAT_VISIBILITY_POLL: Duration = Duration::from_millis(500);

/// Keeps the "Show chat" check mark equal to the chat window's visibility.
///
/// Mirrors `triggers::watch_tray`, including why it has to exist at all: the menu cannot know that
/// the user closed the window with its own × (which hides it to the tray), so a hard-coded tick
/// would lie. A missing window reads as *visible* — that is the state `tauri.conf.json` starts in,
/// and reporting "hidden" for a window that has not been created yet would be the opposite lie.
/// A *minimized* window reads as hidden, for the same reason the toggle treats it as not-shown:
/// `is_visible()` is `IsWindowVisible`, which stays true while minimized.
fn watch_chat_visibility(app: &AppHandle, item: CheckMenuItem<Wry>) {
    let handle = app.clone();
    let spawned = thread::Builder::new()
        .name("allice-chat-visibility".to_owned())
        .spawn(move || loop {
            let visible = handle
                .get_webview_window(windows::CHAT_LABEL)
                .map(|window| {
                    window.is_visible().unwrap_or(true) && !window.is_minimized().unwrap_or(false)
                })
                .unwrap_or(true);
            // Menu handles may only be touched on the main thread.
            let item = item.clone();
            if let Err(error) = handle.run_on_main_thread(move || {
                // Skip when the mark already agrees: re-writing it every tick fights the OS's
                // own click toggle for one paint, and the flicker reads as a broken menu.
                match item.is_checked() {
                    Ok(current) if current == visible => {}
                    _ => {
                        if let Err(error) = item.set_checked(visible) {
                            eprintln!("allice: could not update the show-chat check mark: {error}");
                        }
                    }
                }
            }) {
                eprintln!(
                    "allice: could not reach the main thread for the show-chat mark: {error}"
                );
            }
            thread::sleep(CHAT_VISIBILITY_POLL);
        });
    if let Err(error) = spawned {
        eprintln!("allice: could not start the chat visibility poll: {error}");
    }
}

/// How often the Drag-avatar tick is reconciled with the real drag mode. The mode ends on its
/// own after the eight-second window, without any menu event, so the mark the OS left on the
/// last click would stay on after the mode is gone. Same shape as [`watch_chat_visibility`],
/// for the same reason: the poll owns the mark; the click only owns the mode.
fn watch_drag_state(app: &AppHandle, item: CheckMenuItem<Wry>) {
    let handle = app.clone();
    let spawned = thread::Builder::new()
        .name("allice-drag-state".to_owned())
        .spawn(move || loop {
            let armed = windows::drag_mode_active();
            // Menu handles may only be touched on the main thread.
            let item = item.clone();
            if let Err(error) = handle.run_on_main_thread(move || {
                // Skip when the mark already agrees: re-writing it every tick fights the OS's
                // own click toggle for one paint, and the flicker reads as a broken menu.
                match item.is_checked() {
                    Ok(current) if current == armed => {}
                    _ => {
                        if let Err(error) = item.set_checked(armed) {
                            eprintln!("allice: could not update the drag-avatar mark: {error}");
                        }
                    }
                }
            }) {
                eprintln!(
                    "allice: could not reach the main thread for the drag-avatar mark: {error}"
                );
            }
            thread::sleep(DRAG_STATE_POLL);
        });
    if let Err(error) = spawned {
        eprintln!("allice: could not start the drag state poll: {error}");
    }
}

/// Keeps the "Show avatar" tick on the real overlay window: `setup` creates it at startup and
/// the toggle creates it later, while the same toggle and the settings hide it, none of which
/// tell the menu. Same shape as [`watch_chat_visibility`], for the same reason: a window that
/// is not running yet reads as unchecked, never as a remembered guess — which is also the
/// state the item is built with, before the startup creation lands.
fn watch_avatar_visibility(app: &AppHandle, item: CheckMenuItem<Wry>) {
    let handle = app.clone();
    let spawned = thread::Builder::new()
        .name("allice-avatar-visibility".to_owned())
        .spawn(move || loop {
            let visible = handle
                .get_webview_window(windows::OVERLAY_LABEL)
                .map(|window| window.is_visible().unwrap_or(false))
                .unwrap_or(false);
            // Menu handles may only be touched on the main thread.
            let item = item.clone();
            if let Err(error) = handle.run_on_main_thread(move || {
                // Skip when the mark already agrees: re-writing it every tick fights the OS's
                // own click toggle for one paint, and the flicker reads as a broken menu.
                match item.is_checked() {
                    Ok(current) if current == visible => {}
                    _ => {
                        if let Err(error) = item.set_checked(visible) {
                            eprintln!("allice: could not update the show-avatar mark: {error}");
                        }
                    }
                }
            }) {
                eprintln!(
                    "allice: could not reach the main thread for the show-avatar mark: {error}"
                );
            }
            thread::sleep(AVATAR_VISIBILITY_POLL);
        });
    if let Err(error) = spawned {
        eprintln!("allice: could not start the avatar visibility poll: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn menu_ids_route_to_their_actions() {
        assert_eq!(action_for_menu_id(MENU_TOGGLE_CHAT), TrayAction::ToggleChat);
        assert_eq!(action_for_menu_id(MENU_LISTEN), TrayAction::ToggleListen);
        assert_eq!(
            action_for_menu_id(MENU_TOGGLE_AVATAR),
            TrayAction::ToggleAvatar
        );
        assert_eq!(action_for_menu_id(MENU_DRAG_AVATAR), TrayAction::DragAvatar);
        assert_eq!(action_for_menu_id(MENU_SETTINGS), TrayAction::ShowSettings);
        assert_eq!(action_for_menu_id(MENU_QUIT), TrayAction::Quit);
    }

    /// The tray is the only surface that is always available, so its order is a design
    /// decision: the avatar items sit under Listening, above the shell commands.
    ///
    /// Read from the source, not from a built `Menu`: a live menu needs a running app, and the
    /// order exists in exactly one array literal. The ids above are asserted separately, so
    /// this test only has to prove the sequence.
    #[test]
    fn menu_items_are_in_the_documented_order() {
        let source = include_str!("tray.rs");
        let start = source
            .find("Menu::with_items(")
            .expect("the menu is built in one place");
        let end = start
            + source[start..]
                .find(")?;")
                .expect("the item list is terminated");
        let literal = &source[start..end];

        let expected = [
            "&toggle_chat",
            "&listen",
            "&toggle_avatar",
            "&drag_avatar",
            "&settings",
            "&quit",
        ];
        let mut cursor = 0;
        for item in expected {
            let offset = literal[cursor..].find(item).unwrap_or_else(|| {
                panic!("`{item}` is missing from the tray menu, or out of order")
            });
            cursor += offset + item.len();
        }
    }

    /// "Show chat" must be a *check* item built from the documented id, and its tick must be
    /// reconciled with the real window by the poll: a check item that nothing updates would be
    /// worse than a plain item, because it would claim a state the window does not have.
    ///
    /// Read from the source with split literals so the assertion cannot match its own text.
    #[test]
    fn show_chat_is_a_check_item() {
        let source = include_str!("tray.rs");
        assert!(
            source.contains(concat!("CheckMenuItem::with_id(app, ", "MENU_TOGGLE_CHAT")),
            "Show chat must be built as a CheckMenuItem from MENU_TOGGLE_CHAT"
        );
        assert!(
            source.contains(concat!("watch_chat_visibility(app, ", "toggle_chat")),
            "the Show-chat check mark must be polled from the real window"
        );
        // ~1 s of tolerance in the acceptance, so a poll at most that slow is the contract.
        assert!(CHAT_VISIBILITY_POLL <= Duration::from_millis(1000));
    }

    /// "Drag avatar" must be a *check* item whose tick mirrors the real drag mode, and the
    /// click must be a true toggle: arming when no drag mode is running, disarming when one
    /// is. A plain item cannot show the mode, and an arm-only handler cannot end it.
    #[test]
    fn drag_avatar_is_a_check_item_toggled_from_the_real_state() {
        let source = include_str!("tray.rs");
        // `rustfmt` may wrap the builder call, so the assertion reads the whole statement
        // rather than one contiguous literal.
        let binding = source
            .find("let drag_avatar")
            .expect("the Drag avatar item is built in one place");
        let statement = &source[binding..source.len().min(binding + 400)];
        assert!(
            statement.contains("CheckMenuItem::with_id") && statement.contains("MENU_DRAG_AVATAR"),
            "Drag avatar must be built as a CheckMenuItem from MENU_DRAG_AVATAR"
        );
        assert!(
            source.contains(concat!("watch_drag_state(app, ", "drag_avatar")),
            "the Drag-avatar tick must be synced with the real drag mode"
        );
        assert!(
            source.contains(concat!("windows::drag_mode_active", "()")),
            "the arm/disarm decision must read the real drag state, not the menu mark"
        );
        // The mode ends on its own without a menu event; a tick slower than ~1 s would lie.
        assert!(DRAG_STATE_POLL <= Duration::from_millis(1000));
    }

    /// The arm/disarm decision itself, pure: an armed mode disarms, an idle one arms.
    #[test]
    fn drag_avatar_clicks_arm_only_when_no_drag_mode_is_running() {
        assert_eq!(drag_request(false), DragRequest::Arm);
        assert_eq!(drag_request(true), DragRequest::Disarm);
    }

    /// One item per behaviour: "Open chat" and "Show chat" answered the same menu click
    /// with the same visible result half the time, which reads as a duplicated entry. The
    /// menu keeps one chat item — "Show chat", the visibility switch — and bringing the
    /// chat to front stays the tray icon's left click.
    #[test]
    fn open_chat_is_not_a_menu_item() {
        let source = include_str!("tray.rs");
        assert!(
            !source.contains(concat!("MenuItem::with_id(app, MENU_OPEN_", "CHAT")),
            "Open chat must not be built as a menu item; the tray icon's left click owns it"
        );
        assert!(
            source.contains(concat!("TrayAction::", "OpenChat")),
            "the OpenChat action must stay routed for the tray icon's left click"
        );
    }

    /// "Show avatar" must be a *check* item whose tick mirrors the real overlay visibility —
    /// the same mechanism as Show chat and Listening, for the same reason: the overlay is
    /// created on demand, so a plain item cannot tell the user whether the avatar is up.
    #[test]
    fn show_avatar_is_a_check_item_mirroring_the_overlay() {
        let source = include_str!("tray.rs");
        // `rustfmt` may wrap the builder call, so the assertion reads the whole statement.
        let binding = source
            .find("let toggle_avatar")
            .expect("the Show avatar item is built in one place");
        let statement = &source[binding..source.len().min(binding + 400)];
        assert!(
            statement.contains("CheckMenuItem::with_id")
                && statement.contains("MENU_TOGGLE_AVATAR"),
            "Show avatar must be built as a CheckMenuItem from MENU_TOGGLE_AVATAR"
        );
        assert!(
            source.contains(concat!("watch_avatar_visibility(app, ", "toggle_avatar")),
            "the Show-avatar tick must be polled from the real overlay window"
        );
        // The overlay can be shown by the settings and hidden by other means; a tick slower
        // than ~1 s would lie.
        assert!(AVATAR_VISIBILITY_POLL <= Duration::from_millis(1000));
    }

    /// The build-time state of the "Show avatar" tick must be the truth, and it is: `setup`
    /// requests the overlay through `open_overlay_window` right after the tray is built, and that
    /// creation lands on its worker thread a moment later — so at `init` time there is no window
    /// yet, and unchecked is what the user would see if they opened the menu first. From the first
    /// tick on, `watch_avatar_visibility` owns the mark, exactly like "Show chat".
    ///
    /// The comment beside the item is part of that contract: it is the only place a reader learns
    /// why an unchecked item is not a lie, so it has to name the startup creation rather than the
    /// overlay's absence.
    #[test]
    fn the_show_avatar_tick_is_built_unchecked_because_no_window_exists_yet() {
        let source = include_str!("tray.rs");
        let binding = source
            .find("let toggle_avatar")
            .expect("the Show avatar item is built in one place");
        let statement = &source[binding..source.len().min(binding + 400)];
        let listed = &statement[statement
            .find("\"Show avatar\",")
            .expect("the item is built from its visible label")..];
        let enabled = listed.find("true").expect("the item must stay enabled");
        let unchecked = listed
            .find(concat!("fal", "se"))
            .expect("the item is built unchecked");
        assert!(
            enabled < unchecked,
            "Show avatar is enabled and unchecked: nothing is on screen when `init` runs"
        );
        // The stale rationale must be gone, and the new one has to name the startup request.
        assert!(
            !source.contains(concat!("the overlay does not ", "exist yet")),
            "`setup` requests the overlay at startup now; that rationale no longer holds"
        );
        assert!(
            source.contains(concat!("creates it at startup through `open_overlay_", "window`")),
            "the comment must name the startup creation as the reason unchecked is honest"
        );
    }

    /// The "Show chat" tick must not report a *minimized* window as shown: `IsWindowVisible`
    /// stays true while minimized, so a poll that ignores the minimized state keeps the check
    /// mark on while the window sits in the taskbar — and the toggle then hides it.
    #[test]
    fn the_show_chat_tick_treats_a_minimized_window_as_hidden() {
        let source = include_str!("tray.rs");
        let start = source
            .find("fn watch_chat_visibility")
            .expect("the poll exists");
        let end = start + source[start..].find("\n}\n").expect("the poll ends");
        let body = &source[start..end];
        assert!(
            body.contains(concat!("is_minimized", "()")),
            "the visibility poll must consider the minimized state"
        );
    }

    /// The overlay frame watcher (the post-drag strip) must start with the tray, or a drag's
    /// frame artifact would never be cleaned up.
    #[test]
    fn the_overlay_frame_watcher_is_started_with_the_tray() {
        let source = include_str!("tray.rs");
        assert!(source.contains(concat!("windows::watch_overlay_", "moves(app)")));
    }

    #[test]
    fn unknown_menu_ids_are_ignored() {
        // Other menus in the app (window menus, later sub-plans) share the global menu event
        // listener, so unknown ids must be inert.
        assert_eq!(action_for_menu_id("copy"), TrayAction::Ignore);
        assert_eq!(action_for_menu_id(""), TrayAction::Ignore);
    }

    /// The camera variant is embedded at compile time, so its *bytes* are the contract: a PNG that
    /// is not 32x32 8-bit RGBA makes `include_image!` panic at build time, and one that is the
    /// wrong size is downscaled by Windows into mush.
    #[test]
    fn the_camera_icon_is_a_32_pixel_rgba_png() {
        let bytes = include_bytes!("../../assets/icons/tray-camera-32x32.png");
        assert_eq!(&bytes[..8], b"\x89PNG\r\n\x1a\n", "not a PNG");
        let width = u32::from_be_bytes([bytes[16], bytes[17], bytes[18], bytes[19]]);
        let height = u32::from_be_bytes([bytes[20], bytes[21], bytes[22], bytes[23]]);
        assert_eq!((width, height), (32, 32));
        assert_eq!(bytes[24], 8, "bit depth must be 8");
        assert_eq!(bytes[25], 6, "colour type must be 6 (RGBA)");
    }

    /// The four shell-state variants, asserted the same way as the camera one: the bytes are the
    /// contract, because `include_image!` panics on anything that is not 32x32 8-bit RGBA and
    /// Windows downscales anything larger into mush.
    ///
    /// Four tests rather than one table so a failure names the file that was regenerated wrong.
    fn assert_tray_png(bytes: &[u8], name: &str) {
        assert_eq!(&bytes[..8], b"\x89PNG\r\n\x1a\n", "{name} is not a PNG");
        let width = u32::from_be_bytes([bytes[16], bytes[17], bytes[18], bytes[19]]);
        let height = u32::from_be_bytes([bytes[20], bytes[21], bytes[22], bytes[23]]);
        assert_eq!((width, height), (32, 32), "{name} must be 32x32");
        assert_eq!(bytes[24], 8, "{name}: bit depth must be 8");
        assert_eq!(bytes[25], 6, "{name}: colour type must be 6 (RGBA)");
    }

    #[test]
    fn the_listening_icon_is_a_32_pixel_rgba_png() {
        assert_tray_png(
            include_bytes!("../../assets/icons/tray-listening-32x32.png"),
            "tray-listening",
        );
    }

    #[test]
    fn the_thinking_icon_is_a_32_pixel_rgba_png() {
        assert_tray_png(
            include_bytes!("../../assets/icons/tray-thinking-32x32.png"),
            "tray-thinking",
        );
    }

    #[test]
    fn the_speaking_icon_is_a_32_pixel_rgba_png() {
        assert_tray_png(
            include_bytes!("../../assets/icons/tray-speaking-32x32.png"),
            "tray-speaking",
        );
    }

    #[test]
    fn the_pending_icon_is_a_32_pixel_rgba_png() {
        assert_tray_png(
            include_bytes!("../../assets/icons/tray-pending-32x32.png"),
            "tray-pending",
        );
    }

    /// Idle is the window icon, so the state that must never be forgotten is the one with no asset
    /// of its own; and every other state must resolve to one.
    #[test]
    fn only_idle_borrows_the_window_icon() {
        assert!(ShellIcon::Idle.image().is_none());
        for icon in [
            ShellIcon::Listening,
            ShellIcon::Thinking,
            ShellIcon::Speaking,
            ShellIcon::Pending,
        ] {
            assert!(icon.image().is_some(), "{icon:?} must have its own icon");
        }
    }

    /// The camera's priority and, more importantly, what it gives back: the state the shell is in
    /// when the device is released, never the default.
    #[test]
    fn the_camera_outranks_the_shell_state_and_restores_the_current_one() {
        let mut icons = IconState::default();
        // `init` builds the tray with the default icon, which is what the record starts as.
        assert_eq!(icons.painted, Some(TrayIcon::Shell(ShellIcon::Idle)));

        // A turn starts: the state is painted once, not once per poll.
        let painted = icons.set_shell(ShellIcon::Listening);
        assert_eq!(painted, Some(TrayIcon::Shell(ShellIcon::Listening)));
        icons.mark_painted(painted.expect("the first state change paints"));
        assert_eq!(icons.set_shell(ShellIcon::Listening), None);

        // The camera takes the icon.
        let painted = icons.set_camera(true);
        assert_eq!(painted, Some(TrayIcon::Camera));
        icons.mark_painted(painted.expect("a held camera paints"));

        // A state change while it is held is recorded but never painted over the camera.
        assert_eq!(icons.set_shell(ShellIcon::Speaking), None);

        // Released: the *current* state comes back, not the default.
        assert_eq!(
            icons.set_camera(false),
            Some(TrayIcon::Shell(ShellIcon::Speaking))
        );
    }

    /// A confirmation is the one state that asks the person for something, so it is the one the
    /// camera's release must also restore.
    #[test]
    fn a_waiting_confirmation_survives_the_camera() {
        let mut icons = IconState::default();
        let painted = icons.set_camera(true);
        icons.mark_painted(painted.expect("a held camera paints"));
        assert_eq!(icons.set_shell(ShellIcon::Pending), None);
        assert_eq!(
            icons.set_camera(false),
            Some(TrayIcon::Shell(ShellIcon::Pending))
        );
    }

    /// A paint that never reached the platform must be attempted again: `forget_paint` is what
    /// makes a refused `set_icon` a skip rather than a permanently wrong icon.
    #[test]
    fn a_paint_that_never_happened_is_tried_again() {
        let mut icons = IconState::default();
        let state = TrayIcon::Shell(ShellIcon::Thinking);
        assert_eq!(icons.set_shell(ShellIcon::Thinking), Some(state));
        icons.forget_paint();
        assert_eq!(icons.set_shell(ShellIcon::Thinking), Some(state));
    }

    /// The one icon that can be absent at runtime resolves to nothing, and `paint` turns that into
    /// a logged skip: it is what keeps the setter from ever receiving `None`, which would remove
    /// the tray icon outright.
    #[test]
    fn a_missing_window_icon_resolves_to_nothing() {
        assert!(icon_image(TrayIcon::Shell(ShellIcon::Idle), None).is_none());
        assert!(icon_image(TrayIcon::Camera, None).is_some());
        for icon in [
            ShellIcon::Listening,
            ShellIcon::Thinking,
            ShellIcon::Speaking,
            ShellIcon::Pending,
        ] {
            assert!(
                icon_image(TrayIcon::Shell(icon), None).is_some(),
                "{icon:?} must need no window icon"
            );
        }
    }

    /// Every way the swap can fail logs and returns; none of them can take the app down, and none
    /// of them can hand the platform an empty icon (which would remove the tray icon outright).
    ///
    /// The needles are split with `concat!` so the assertion cannot match its own text.
    #[test]
    fn the_camera_swap_is_best_effort_and_never_removes_the_icon() {
        let source = include_str!("tray.rs");
        assert!(source.contains(concat!("app.tray_by_id(", "TRAY_ID)")));
        // Active: the camera variant. Released: whatever the shell state is at that moment.
        assert!(source.contains(concat!("let Some(image) = icon_image(wanted, ", "app.")));
        assert!(source.contains(concat!("TrayIcon::Camera => Some(", "CAMERA_ICON)")));
        assert!(source.contains(concat!("TrayIcon::Shell(ShellIcon::Idle) => ", "default,")));
        // A missing tray or an unresolvable icon logs and returns.
        assert!(source.contains(concat!("the tray `{TRAY_ID}` is not ", "registered")));
        assert!(source.contains(concat!(
            "is unavailable; the tray icon was left as ",
            "it is"
        )));
        // The empty arm logs and returns; it never calls the setter with nothing.
        assert!(!source.contains(concat!("set_icon(", "None)")));
    }

    /// The poll must start with the tray, or the icon would never change.
    #[test]
    fn the_camera_poll_is_started_with_the_tray() {
        let source = include_str!("tray.rs");
        assert!(source.contains(concat!("triggers::watch_", "camera(app)")));
    }

    /// The shell's own state rides the poll that already exists, so there is one timer and not one
    /// per state; if that call went away the icon would freeze on whatever it last showed.
    #[test]
    fn the_state_icon_rides_the_tray_poll() {
        let source = include_str!("tray.rs");
        assert!(source.contains(concat!("triggers::watch_", "tray(app, listen)")));
    }
}
