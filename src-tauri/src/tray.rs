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
//! The two *avatar* items belong to the overlay window: "Show avatar" flips its visibility (it
//! exists on demand, so the first use creates it), and "Drag avatar" lends the mouse to the
//! click-through window for a few seconds so it can be moved.

use tauri::menu::{CheckMenuItem, Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::AppHandle;

use crate::{triggers, windows};

/// Id of the single tray icon this app owns.
pub const TRAY_ID: &str = "main";

/// Menu item ids. Doubles as the routing table for [`action_for_menu_id`].
pub const MENU_OPEN_CHAT: &str = "open_chat";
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
    OpenChat,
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
    // Open chat · Listening · Show avatar · Drag avatar · Settings · Quit.
    let menu = Menu::with_items(
        app,
        &[
            &open_chat,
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
    // The check mark mirrors the loop; the poll owns the state from here on.
    triggers::watch_tray(app, listen);
    Ok(())
}

fn dispatch(app: &AppHandle, action: TrayAction) {
    match action {
        TrayAction::OpenChat => report("open chat", windows::show_chat(app)),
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn menu_ids_route_to_their_actions() {
        assert_eq!(action_for_menu_id(MENU_OPEN_CHAT), TrayAction::OpenChat);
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

    #[test]
    fn unknown_menu_ids_are_ignored() {
        // Other menus in the app (window menus, later sub-plans) share the global menu event
        // listener, so unknown ids must be inert.
        assert_eq!(action_for_menu_id("copy"), TrayAction::Ignore);
        assert_eq!(action_for_menu_id(""), TrayAction::Ignore);
    }
}
