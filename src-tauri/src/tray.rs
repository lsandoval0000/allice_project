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
//! The *Show chat* item is the chat window's visibility switch. It is a check item whose state is
//! polled from the real window every half second — the same mechanism, for the same reason, as
//! *Listening*: closing the window with its own × hides it to the tray without telling the menu,
//! so a hard-coded tick would lie. "Open chat" stays the bring-to-front action (and the tray
//! icon's left click): one item owns visibility, the other owns focus.
//!
//! The two *avatar* items belong to the overlay window: "Show avatar" flips its visibility (it
//! exists on demand, so the first use creates it), and "Drag avatar" lends the mouse to the
//! click-through window for a few seconds so it can be moved.

use std::thread;
use std::time::Duration;

use tauri::menu::{CheckMenuItem, Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};

use crate::{triggers, windows};

/// Id of the single tray icon this app owns.
pub const TRAY_ID: &str = "main";

/// Menu item ids. Doubles as the routing table for [`action_for_menu_id`].
pub const MENU_OPEN_CHAT: &str = "open_chat";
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
        MENU_OPEN_CHAT => TrayAction::OpenChat,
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
    let open_chat = MenuItem::with_id(app, MENU_OPEN_CHAT, "Open chat", true, None::<&str>)?;
    // Checked at build time because the chat window declared in `tauri.conf.json` is visible when
    // `init` runs; the poll owns the state from then on.
    let toggle_chat =
        CheckMenuItem::with_id(app, MENU_TOGGLE_CHAT, "Show chat", true, true, None::<&str>)?;
    // Unchecked at build time: the first poll below sets the real state, and a hard-coded
    // "checked" would claim a turn that is not running.
    let listen = CheckMenuItem::with_id(app, MENU_LISTEN, "Listening", true, false, None::<&str>)?;
    // Plain items, not check items: "Drag avatar" is a momentary mode that ends on its own, and
    // "Show avatar" mirrors window visibility, which the user changes by other means too — a
    // check mark would be a second state that can drift from the real one.
    let toggle_avatar =
        MenuItem::with_id(app, MENU_TOGGLE_AVATAR, "Show avatar", true, None::<&str>)?;
    let drag_avatar = MenuItem::with_id(app, MENU_DRAG_AVATAR, "Drag avatar", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, MENU_SETTINGS, "Settings", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, MENU_QUIT, "Quit", true, None::<&str>)?;
    // Order is a design decision, pinned by `menu_items_are_in_the_documented_order`:
    // Open chat · Show chat · Listening · Show avatar · Drag avatar · Settings · Quit.
    let menu = Menu::with_items(
        app,
        &[
            &open_chat,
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
    // need it because the tray menu itself moves the foreground onto its hidden window.
    windows::watch_caret();

    builder.build(app)?;
    // The check marks mirror the real state; the polls own them from here on.
    triggers::watch_tray(app, listen);
    watch_chat_visibility(app, toggle_chat.clone());
    Ok(())
}

fn dispatch(app: &AppHandle, action: TrayAction) {
    match action {
        TrayAction::OpenChat => report("open chat", windows::show_chat(app)),
        // Hides, never closes: the process keeps running and `main.rs` owns CloseRequested.
        TrayAction::ToggleChat => report("show chat", windows::toggle_chat(app)),
        // Never blocks the menu thread: the trigger reads and posts on its own worker.
        TrayAction::ToggleListen => triggers::toggle_listen(app),
        TrayAction::ToggleAvatar => report("show avatar", windows::toggle_overlay(app)),
        // Returns at once; the eight-second restore runs on the drag worker.
        TrayAction::DragAvatar => windows::begin_drag_mode(app),
        TrayAction::ShowSettings => report("settings", windows::open_settings_window(app)),
        // Skips `CloseRequested`, so the hide-to-tray handler cannot swallow the exit.
        TrayAction::Quit => app.exit(0),
        TrayAction::Ignore => {}
    }
}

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
fn watch_chat_visibility(app: &AppHandle, item: CheckMenuItem<Wry>) {
    let handle = app.clone();
    let spawned = thread::Builder::new()
        .name("allice-chat-visibility".to_owned())
        .spawn(move || loop {
            let visible = handle
                .get_webview_window(windows::CHAT_LABEL)
                .and_then(|window| window.is_visible().ok())
                .unwrap_or(true);
            // Menu handles may only be touched on the main thread.
            let item = item.clone();
            if let Err(error) = handle.run_on_main_thread(move || {
                if let Err(error) = item.set_checked(visible) {
                    eprintln!("allice: could not update the show-chat check mark: {error}");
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn menu_ids_route_to_their_actions() {
        assert_eq!(action_for_menu_id(MENU_OPEN_CHAT), TrayAction::OpenChat);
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
            "&open_chat",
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

    #[test]
    fn unknown_menu_ids_are_ignored() {
        // Other menus in the app (window menus, later sub-plans) share the global menu event
        // listener, so unknown ids must be inert.
        assert_eq!(action_for_menu_id("copy"), TrayAction::Ignore);
        assert_eq!(action_for_menu_id(""), TrayAction::Ignore);
    }
}
