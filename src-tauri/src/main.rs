// Hides the console window in release builds; `tauri dev` keeps it for logs.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod diagnostics;
mod handoff;
mod settings;
mod sidecar;
mod tray;
mod triggers;
mod windows;

use std::ffi::OsString;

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
    // SP-10 1.2: the installer's one-shot. `--gpu-setup <payload root>` seeds the payload source
    // for this process only, and it must happen before `tauri::Builder::default()`: the sidecar is
    // spawned in `setup` below and reads `ALLICE_PAYLOAD_SOURCE` from the inherited environment.
    if let Some(source) = handoff::parse(std::env::args_os()) {
        handoff::note(source.clone());
        // "an inherited non-empty value wins" (`sidecar::payload_source`): only fill an unset or
        // empty variable, so a hosted payload or a path the person chose can never be overridden.
        // Edition 2021: `set_var` is still the safe API here.
        if let Some(value) = handoff::seed(
            std::env::var_os(sidecar::PAYLOAD_SOURCE_ENV).as_deref(),
            &source,
        ) {
            std::env::set_var(sidecar::PAYLOAD_SOURCE_ENV, value);
        }
    }
    tauri::Builder::default()
        // Registered before anything else: a second launch has to be detected before this
        // instance creates its own windows or tray icon.
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            // A second launch that carries the flag hands its source over to this instance. The
            // sidecar of *this* process was spawned with the environment it already had, so the
            // row reports what the engine actually resolves rather than a value it never saw.
            if let Some(source) = handoff::parse(argv.into_iter().map(OsString::from)) {
                handoff::note(source);
            }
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
            windows::show_wizard,
            windows::finish_wizard,
            settings::settings_snapshot,
            settings::settings_quarantine,
            settings::avatar_config,
            key_status,
            handoff::gpu_handoff,
            sidecar::get_sidecar_port,
            sidecar::sidecar_status,
            diagnostics::autostart_get,
            diagnostics::autostart_set,
            triggers::apply_voice_hotkey
        ])
        .setup(|app| {
            tray::init(app.handle())?;
            // The avatar overlay is part of the app being up, so it is shown at startup too —
            // through the same on-demand path the tray's "Show avatar" uses, so it keeps that
            // size, the anchor contract and the drag machinery instead of a second creation
            // path. Requested *after* the tray on purpose: the visibility poll can only mirror a
            // window that exists, and it owns the menu tick from the moment this request lands
            // (the window itself appears on the creation worker thread, a moment later).
            if let Err(error) = windows::open_overlay_window(app.handle()) {
                eprintln!("allice: could not show the avatar overlay: {error}");
            }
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
            // SP-8 5.1, first run: no document means nothing has configured this profile yet.
            // `settings_snapshot` only ever reads, and this runs before any page loads, so
            // `exists == false` is the one moment a fresh profile is visible — the chat window's
            // bootstrap (`src/main.ts`) creates the document moments later. Deliberately after
            // the sidecar: setup's first step talks to `/audio/devices`, and the engine can boot
            // while the person reads the welcome page.
            match settings::settings_snapshot(app.handle().clone()) {
                Ok(snapshot) if !snapshot.exists => {
                    if let Err(error) = windows::open_first_run_wizard(app.handle()) {
                        eprintln!("allice: could not open the setup window: {error}");
                    }
                }
                Ok(_) => {}
                Err(error) => {
                    eprintln!("allice: could not read the settings document: {error}");
                }
            }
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
    // The overlay's drag has no "button up" the shell can observe, so movement is the drag
    // signal: the drag worker and the frame watcher both read it.
    if matches!(event, WindowEvent::Moved(_)) && window.label() == windows::OVERLAY_LABEL {
        windows::note_overlay_moved();
        return;
    }
    let WindowEvent::CloseRequested { api, .. } = event else {
        return;
    };
    if window.label() == windows::WIZARD_LABEL {
        // Abandoning setup: the document exists by this point (the chat page's bootstrap wrote
        // it on the first launch), so setup does not run again by itself — settings' "Run setup
        // again" is the way back. What must not happen is an app with nothing on screen, so the
        // chat window — the one the tray's "Open chat" reveals anyway — is shown here too.
        if let Err(error) = windows::show_chat(window.app_handle()) {
            eprintln!("allice: could not reveal the chat window after setup closed: {error}");
        }
        return;
    }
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

    /// SP-10 1.2: the `--gpu-setup` one-shot is parsed at the very top of `main()`, before the
    /// builder spawns the sidecar in `setup`; the variable is written only through the `seed`
    /// decision; and the command the chat window calls is registered for IPC.
    #[test]
    fn the_gpu_setup_one_shot_is_wired_before_the_builder() {
        let source = include_str!("main.rs");
        let parse = source
            .find("handoff::parse(std::env::args_os())")
            .expect("main() must scan its own argv for the flag");
        let seed = source
            .find("handoff::seed(")
            .expect("the environment write must go through the pure seed decision");
        let builder = source
            .find("\n    tauri::Builder::default()")
            .expect("the builder is the entry point");
        let set_var = source
            .find("std::env::set_var(")
            .expect("a pending source is seeded into the environment");
        assert!(
            parse < seed && seed < set_var && set_var < builder,
            "the seed must land before the builder spawns the sidecar"
        );
        assert!(
            source[parse..set_var].contains("if let Some(value) =")
                && source[parse..set_var].contains("handoff::seed("),
            "set_var is called only when seed() returns a value"
        );
        // A second instance forwards its argv; that callback notes the source before focusing.
        let callback = source
            .find("handoff::parse(argv.into_iter().map(OsString::from))")
            .expect("the single-instance callback must scan the forwarded argv");
        assert!(
            callback
                < source[callback..]
                    .find("windows::show_chat(app)")
                    .map(|offset| callback + offset)
                    .expect("the callback still reveals the chat window")
        );
        assert!(source.contains("handoff::gpu_handoff,"));
    }

    /// SP-8 5.1: the wizard opens when — and only when — there is no settings document, and the
    /// signal is `settings_snapshot`, which never creates one.
    #[test]
    fn the_setup_window_opens_only_when_the_document_is_absent() {
        let source = include_str!("main.rs");
        let check = source
            .find("settings::settings_snapshot(app.handle().clone())")
            .expect("`setup` must ask whether a settings document exists");
        let open = source
            .find("windows::open_first_run_wizard(app.handle())")
            .expect("`setup` must open the wizard on a first run");
        assert!(
            check < open,
            "the existence check decides whether setup opens"
        );
        assert!(
            source.contains("Ok(snapshot) if !snapshot.exists"),
            "only an absent document opens the wizard; a present one must never"
        );
        // The snapshot is the read-only signal: no `loadSettings`/`persist` call belongs here.
        let arm = &source[check..open];
        assert!(!arm.contains("persist"));
        assert!(!arm.contains("create"));

        // Opening setup must not be able to stop the shell from starting: a failure is logged.
        assert!(source.contains("allice: could not open the setup window: {error}"));
    }

    /// The avatar overlay belongs to a running app, so it is on screen at startup — not only after
    /// the first tray click.
    ///
    /// Three things make this a wiring test rather than a style preference: the request comes
    /// *after* `tray::init` (the visibility poll can only mirror a window that exists, and it owns
    /// the menu tick from the moment creation lands), it goes through the one existing creation
    /// path (`windows::open_overlay_window`, which owns size, placement and the drag machinery),
    /// and it is unconditional — one call, logged on failure, outside the first-run branch.
    #[test]
    fn the_avatar_overlay_is_shown_at_startup() {
        let source = include_str!("main.rs");
        let tray = source
            .find("tray::init(app.handle())?")
            .expect("`setup` builds the tray first");
        let overlay = source
            .find("windows::open_overlay_window(app.handle())")
            .expect("`setup` must show the avatar overlay at startup");
        let first_run = source
            .find("settings::settings_snapshot(app.handle().clone())")
            .expect("`setup` asks whether a settings document exists");
        let event_hook = source
            .find(".on_window_event(on_window_event)")
            .expect("the window event hook ends the builder chain");
        assert!(
            tray < overlay && overlay < first_run && overlay < event_hook,
            "the overlay is requested inside `setup`, after the tray and outside the first-run branch"
        );
        // One unconditional request whose only guard is the error log: no setting, no `if`.
        assert!(
            source.contains(concat!(
                "if let Err(error) = windows::open_overlay_",
                "window(app.handle())"
            )),
            "the startup show is a single unconditional request through the existing path"
        );
        assert!(
            source.contains("allice: could not show the avatar overlay: {error}"),
            "a window that refuses to open must be logged, never fatal"
        );
        // A second creation path is exactly what this must not add.
        assert!(
            !source.contains(concat!("WebviewWindow", "Builder")),
            "the overlay is created by `windows::open_overlay_window`, not here"
        );
    }

    /// Abandoning setup (the window's X) must reveal the chat: a first-run profile whose setup was
    /// never finished must not be an app with nothing on screen. The bootstrap document already
    /// exists by then, so "Run setup again" in Settings is the way back.
    #[test]
    fn an_abandoned_setup_reveals_the_chat_window() {
        let source = include_str!("main.rs");
        let branch = source
            .find("if window.label() == windows::WIZARD_LABEL {")
            .expect("on_window_event must recognise the setup window");
        let rest = &source[branch..];
        assert!(
            rest.contains("windows::show_chat(window.app_handle())"),
            "closing setup must hand the screen back to the chat window"
        );
        // The chat's own hide-to-tray branch is below it and unchanged.
        assert!(rest.contains("api.prevent_close()"));
    }

    /// The overlay's drag has no "button up" the shell can observe — a click-through window never
    /// receives one, and the WebView's drag region goes straight to the OS move loop — so window
    /// movement is the drag signal: `Moved` on the overlay must reach the drag worker and the
    /// frame watcher (`windows::note_overlay_moved`).
    #[test]
    fn overlay_movement_reaches_the_drag_and_frame_watchers() {
        let source = include_str!("main.rs");
        let moved = source
            .find(concat!("WindowEvent::", "Moved(_)"))
            .expect("on_window_event must observe overlay movement");
        let rest = &source[moved..];
        assert!(
            rest.contains(concat!("windows::note_overlay_", "moved()")),
            "movement must be recorded for the drag worker and the frame watcher"
        );
        assert!(
            rest.contains(concat!("window.label() == windows::", "OVERLAY_LABEL")),
            "only the overlay's movement is the drag signal"
        );
    }
}
