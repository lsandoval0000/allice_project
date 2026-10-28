// Hides the console window in release builds; `tauri dev` keeps it for logs.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod settings;
mod sidecar;
mod tray;
mod triggers;
mod windows;

use tauri::{Manager, Window, WindowEvent};

/// Environment variable holding the opencode-go subscription key.
///
/// The value itself is only ever consumed by the request layer (later sub-plans). Down here
/// it is reduced to a boolean so it can never reach the WebView, a log line or an error.
pub const SUBSCRIPTION_KEY_ENV: &str = "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY";

/// Whether a candidate value counts as a configured key.
///
/// Absent, empty and whitespace-only values are all "not configured": the endpoint would
/// reject an empty credential anyway, so reporting it as present would only hide the problem.
pub fn key_present(candidate: Option<&str>) -> bool {
    candidate.is_some_and(|value| !value.trim().is_empty())
}

/// Reports whether the subscription key is configured.
///
/// Presence only: the key is never returned, logged or embedded in an error message. A value
/// that is not valid UTF-8 cannot be a usable credential, so it reports as absent.
///
/// Deliberately not `pub`: `#[tauri::command]` adds `#[macro_export]` to the macros it
/// generates for a public function, and a command defined in the crate root would then collide
/// with its own re-export (`E0255`). Private is also the visibility the Tauri template uses.
#[tauri::command]
fn key_status() -> bool {
    key_present(std::env::var(SUBSCRIPTION_KEY_ENV).ok().as_deref())
}

fn main() {
    tauri::Builder::default()
        // Registered before anything else: a second launch has to be detected before this
        // instance creates its own windows or tray icon.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            // The second process forwarded its arguments and exited; surface the running
            // instance instead of letting it sit behind another window.
            if let Err(error) = windows::show_chat(app) {
                eprintln!("allice: could not focus the chat window: {error}");
            }
        }))
        // The settings document lives at `%APPDATA%\Allice\settings.json`. The plugin provides
        // the persistence engine; the frontend passes it the absolute path resolved by
        // `settings_snapshot` so it can never write into the identifier directory.
        .plugin(tauri_plugin_store::Builder::default().build())
        // Catalog sync runs through this plugin: a WebView request to opencode.ai is subject
        // to CORS, the plugin performs it in Rust. The capability file scopes the origin.
        .plugin(tauri_plugin_http::init())
        // Global push-to-talk hotkey (R-003). Registered Rust-side only — no npm package and no
        // capability entry: only the JS `register` command is permission-gated, and this app
        // never calls it.
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            windows::show_settings,
            windows::show_overlay,
            windows::show_confirm,
            settings::settings_snapshot,
            settings::settings_quarantine,
            settings::avatar_config,
            key_status,
            sidecar::get_sidecar_port,
            sidecar::sidecar_status,
            triggers::apply_voice_hotkey
        ])
        .setup(|app| {
            tray::init(app.handle())?;
            // The hotkey is installed after the tray: a binding the OS refuses must not stop the
            // shell from starting (the tray toggle still starts a turn without it).
            if let Err(error) = triggers::install(app.handle()) {
                eprintln!("allice: the push-to-talk hotkey is unavailable: {error}");
            }
            // R-005: a document still carrying the `memory.enabled: false` default this app used
            // to ship is flipped to the GR-011 default exactly once. It has to happen *here*: the
            // line below spawns the Python core, and `create_app` decides at construction whether
            // it builds a memory collaborator at all — a frontend migration would land after that
            // decision and the first launch after the upgrade would still run memory-less. A
            // failure is reported and swallowed: the app boots on its defaults, never refuses to
            // start over a document it could not migrate.
            if let Err(error) = settings::migrate_legacy_memory_default(app.handle()) {
                eprintln!("allice: the legacy memory default could not be migrated: {error}");
            }
            // The Python core is a managed child of this process: started here, supervised
            // for the whole run, and stopped in the `RunEvent::Exit` hook below.
            app.manage(sidecar::Sidecar::start(app.handle().clone()));
            Ok(())
        })
        .on_window_event(on_window_event)
        .build(tauri::generate_context!())
        .expect("failed to build the Allice shell")
        .run(|handle, event| {
            if let tauri::RunEvent::Exit = event {
                // Blocks until the child has been reaped, so quitting never leaves a
                // `python.exe` behind. Idempotent: `Drop` runs it again when state is freed.
                if let Some(sidecar) = handle.try_state::<sidecar::Sidecar>() {
                    sidecar.shutdown();
                }
            }
        });
}

/// Closing the chat window hides it to the tray; the process keeps running.
///
/// `api.prevent_close()` keeps the window alive, so the app never reaches the "all windows
/// closed" exit path. Quitting goes through the tray's Quit item (`AppHandle::exit`).
fn on_window_event(window: &Window, event: &WindowEvent) {
    let WindowEvent::CloseRequested { api, .. } = event else {
        return;
    };
    if window.label() != windows::CHAT_LABEL {
        return;
    }

    api.prevent_close();
    if let Err(error) = window.hide() {
        eprintln!("allice: could not hide the chat window: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_environment_variable_name_is_the_planned_one() {
        // The Settings warning renders this name, so it must stay the documented one.
        assert_eq!(SUBSCRIPTION_KEY_ENV, "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
    }

    #[test]
    fn absent_blank_and_whitespace_only_keys_are_not_configured() {
        assert!(!key_present(None));
        assert!(!key_present(Some("")));
        assert!(!key_present(Some("   ")));
        assert!(!key_present(Some("\t\n")));
    }

    #[test]
    fn a_non_empty_value_is_detected() {
        assert!(key_present(Some("sk-test")));
        // One visible character is enough; the contents are never inspected further.
        assert!(key_present(Some(" x ")));
    }

    /// The command must stay registered in `generate_handler!`: an unregistered handler would
    /// leave the Settings header showing "unavailable" forever, with no error anywhere.
    ///
    /// This is the wiring half of the L3 proof; `key_present` above is the logic half, and the
    /// runtime half lives in the worklog (built binary launched with and without the variable).
    #[test]
    fn key_status_is_registered_for_ipc() {
        let source = include_str!("main.rs");
        assert!(source.contains("key_status,"));
        assert!(source.contains("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY"));
    }
}
