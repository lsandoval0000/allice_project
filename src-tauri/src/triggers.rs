//! The global push-to-talk hotkey and the loopback voice triggers.
//!
//! R-003 removed the wake word: a turn starts from the global hotkey, from the tray's
//! *Listening* item, or â€” in open-mic mode â€” from the VAD inside the sidecar. This module owns
//! the first two, because they must work while the chat window is hidden and before the WebView
//! exists at all.
//!
//! Four rules shape it:
//!
//! * **Registration is Rust-side.** `tauri-plugin-global-shortcut` is registered in `main.rs`
//!   without a capability entry: only its JS `register` command is permission-gated, and this app
//!   never calls it from JavaScript.
//! * **The shortcut is tap-to-talk.** `Pressed` starts a turn; `Released` is ignored, because the
//!   utterance lives in the sidecar's ring buffer and a shell-side release cannot close it. The
//!   sidecar's 700 ms end-of-utterance timer does.
//! * **The trigger is a loopback POST**, not an IPC round-trip: the same `POST /voice/listen`
//!   the Voice tab could make, on the port the supervisor already published
//!   ([`Sidecar::port`](crate::sidecar::Sidecar::port)). The request is hand-rolled over
//!   `TcpStream`, mirroring `sidecar::probe_health`, so no HTTP client (and no async runtime) is
//!   added to the shell.
//! * **Work leaves the caller's thread.** A register/unregister call dispatches to the main
//!   thread and blocks until it lands, and a loopback request may wait on a busy sidecar, so the
//!   command is `async` (it runs on Tauri's async runtime) and every trigger runs on its own
//!   worker thread.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::{Mutex, PoisonError};
use std::thread;
use std::time::Duration;

use tauri::menu::CheckMenuItem;
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutEvent, ShortcutState};

use crate::settings;
use crate::sidecar::Sidecar;

/// The binding used when the settings document has none, or has one Allice cannot parse.
pub const DEFAULT_HOTKEY: &str = "Ctrl+Shift+Space";

/// Longest binding the shell will accept (`voice.hotkey` is capped to the same length).
const MAX_BINDING_LENGTH: usize = 64;

/// The trigger endpoints. Both mirror each other, so the tray toggle needs no third route.
const LISTEN_PATH: &str = "/voice/listen";
const CANCEL_PATH: &str = "/voice/cancel";
const STATUS_PATH: &str = "/voice/status";

/// Loopback, always: the sidecar has no other interface.
const HOST: &str = "127.0.0.1";

/// A trigger must never make the UI feel stuck; the sidecar answers in milliseconds.
const REQUEST_TIMEOUT: Duration = Duration::from_millis(700);

/// How often the tray check mark is reconciled with `GET /voice/status`.
const TRAY_POLL_INTERVAL: Duration = Duration::from_secs(1);

/// The binding currently registered with the OS, so a failed rebind can restore it.
struct ActiveHotkey(Mutex<String>);

impl ActiveHotkey {
    fn new(binding: &str) -> Self {
        Self(Mutex::new(binding.to_owned()))
    }

    fn get(app: &AppHandle) -> String {
        app.try_state::<ActiveHotkey>()
            .map(|state| {
                state
                    .0
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .clone()
            })
            .unwrap_or_else(|| DEFAULT_HOTKEY.to_owned())
    }

    fn set(app: &AppHandle, binding: &str) {
        if let Some(state) = app.try_state::<ActiveHotkey>() {
            *state.0.lock().unwrap_or_else(PoisonError::into_inner) = binding.to_owned();
        }
    }
}

/// Registers the configured binding. Call once, from `setup`.
///
/// A binding the document cannot express falls back to [`DEFAULT_HOTKEY`]; a binding the OS
/// refuses is reported and leaves the app running without a hotkey (the tray toggle still works),
/// which is better than hijacking a combination another application owns.
pub fn install(app: &AppHandle) -> Result<String, String> {
    app.manage(ActiveHotkey::new(DEFAULT_HOTKEY));
    let configured = configured_binding(app);
    let binding = match normalize_binding(configured.as_deref()) {
        Ok(binding) => binding,
        Err(error) => {
            eprintln!(
                "allice: the configured hotkey is unusable ({error}); using {DEFAULT_HOTKEY}"
            );
            DEFAULT_HOTKEY.to_owned()
        }
    };
    apply_hotkey(app, Some(&binding))
}

/// Replaces the global binding, rolling back to the previous one when the OS refuses it.
///
/// `None` (or a blank string) means [`DEFAULT_HOTKEY`]. Returns the binding that is now active.
pub fn apply_hotkey(app: &AppHandle, binding: Option<&str>) -> Result<String, String> {
    let previous = ActiveHotkey::get(app);
    // Normalise *before* touching the registry: an unparsable binding must not cost the user the
    // binding that currently works.
    let candidate = normalize_binding(binding)?;

    let shortcuts = app.global_shortcut();
    shortcuts
        .unregister_all()
        .map_err(|error| format!("could not release the previous hotkey: {error}"))?;

    match shortcuts.on_shortcut(candidate.as_str(), on_hotkey) {
        Ok(()) => {
            ActiveHotkey::set(app, &candidate);
            Ok(candidate)
        }
        Err(error) => match shortcuts.on_shortcut(previous.as_str(), on_hotkey) {
            Ok(()) => Err(format!(
                "{candidate} could not be registered ({error}); {previous} is still active"
            )),
            Err(restore) => Err(format!(
                "{candidate} could not be registered ({error}), and {previous} could not be \
                 restored either ({restore})"
            )),
        },
    }
}

/// The shortcut handler: tap-to-talk, so only the press is acted on.
fn on_hotkey(app: &AppHandle, _shortcut: &Shortcut, event: ShortcutEvent) {
    if event.state == ShortcutState::Pressed {
        trigger_listen(app);
    }
}

/// `POST /voice/listen` on a worker thread (hotkey press).
pub fn trigger_listen(app: &AppHandle) {
    spawn_trigger(app, LISTEN_PATH);
}

/// `POST /voice/cancel` on a worker thread.
pub fn trigger_cancel(app: &AppHandle) {
    spawn_trigger(app, CANCEL_PATH);
}

/// Tray toggle: cancel a turn in flight, otherwise start one.
///
/// The status read happens on its own worker thread, so the click path never blocks and the
/// decision uses the loop's real state rather than a cached guess.
pub fn toggle_listen(app: &AppHandle) {
    let handle = app.clone();
    spawn_named("allice-voice-toggle", move || {
        let active = matches!(read_state(&handle), Some(state) if is_active(&state));
        let trigger = if active {
            trigger_cancel
        } else {
            trigger_listen
        };
        trigger(&handle);
    });
}

/// `GET /voice/status` â†’ the conversational state (`None` while the sidecar is not reachable).
pub fn read_state(app: &AppHandle) -> Option<String> {
    let port = app.try_state::<Sidecar>()?.port()?;
    let (status, body) = send_request(port, "GET", STATUS_PATH).ok()?;
    if status != 200 {
        return None;
    }
    json_string_field(&body, "state")
}

/// Keeps the tray's *Listening* check mark in step with the loop, once per second.
///
/// The check mark means "a turn is in progress", so it follows everything but `idle`. The update
/// is routed through the main thread because menu handles are only safe to touch there.
pub fn watch_tray(app: &AppHandle, item: CheckMenuItem<Wry>) {
    let handle = app.clone();
    spawn_named("allice-tray-state", move || loop {
        if let Some(state) = read_state(&handle) {
            let checked = is_active(&state);
            let item = item.clone();
            if let Err(error) = handle.run_on_main_thread(move || {
                if let Err(error) = item.set_checked(checked) {
                    eprintln!("allice: could not update the tray check mark: {error}");
                }
            }) {
                eprintln!("allice: could not reach the main thread for the tray: {error}");
            }
        }
        thread::sleep(TRAY_POLL_INTERVAL);
    });
}

// ---------------------------------------------------------------------------------------------
// Tauri command
// ---------------------------------------------------------------------------------------------

/// (Re)registers the push-to-talk binding and returns the one that is now active.
///
/// `async` on purpose: the plugin dispatches registration to the main thread and blocks until it
/// is done, which must not happen on the IPC thread. `None` re-reads the settings document, so a
/// caller can ask for "whatever is configured".
#[tauri::command]
pub async fn apply_voice_hotkey(app: AppHandle, hotkey: Option<String>) -> Result<String, String> {
    let requested = match hotkey.as_deref().map(str::trim) {
        Some(value) if !value.is_empty() => value.to_owned(),
        _ => configured_binding(&app).unwrap_or_else(|| DEFAULT_HOTKEY.to_owned()),
    };
    apply_hotkey(&app, Some(&requested))
}

// ---------------------------------------------------------------------------------------------
// Trigger transport
// ---------------------------------------------------------------------------------------------

fn spawn_trigger(app: &AppHandle, path: &'static str) {
    let handle = app.clone();
    spawn_named("allice-voice-trigger", move || send_trigger(&handle, path));
}

fn spawn_named(name: &str, task: impl FnOnce() + Send + 'static) {
    if let Err(error) = thread::Builder::new().name(name.to_owned()).spawn(task) {
        eprintln!("allice: could not start the `{name}` worker: {error}");
    }
}

fn send_trigger(app: &AppHandle, path: &str) {
    let Some(port) = app.try_state::<Sidecar>().and_then(|state| state.port()) else {
        eprintln!("allice: voice trigger {path} skipped: the sidecar is not running");
        return;
    };
    match send_request(port, "POST", path) {
        Ok((status, _)) if (200..300).contains(&status) => {}
        Ok((status, body)) => eprintln!(
            "allice: voice trigger {path} answered HTTP {status}: {}",
            body.trim()
        ),
        Err(error) => eprintln!("allice: voice trigger {path} failed: {error}"),
    }
}

/// The exact bytes of a trigger/probe request.
///
/// Bodiless on purpose: both endpoints take no body, and `Content-Length: 0` keeps strict
/// servers from waiting for one. `Connection: close` means the reply ends the stream, so the
/// caller can read it with a single loop.
fn request_bytes(method: &str, path: &str) -> Vec<u8> {
    format!(
        "{method} {path} HTTP/1.1\r\nHost: {HOST}\r\nAccept: application/json\r\n\
         Content-Length: 0\r\nConnection: close\r\n\r\n"
    )
    .into_bytes()
}

fn send_request(port: u16, method: &str, path: &str) -> Result<(u16, String), String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, REQUEST_TIMEOUT)
        .map_err(|error| format!("connect to {HOST}:{port} failed: {error}"))?;
    stream
        .set_read_timeout(Some(REQUEST_TIMEOUT))
        .map_err(|error| format!("could not set the request read timeout: {error}"))?;
    stream
        .set_write_timeout(Some(REQUEST_TIMEOUT))
        .map_err(|error| format!("could not set the request write timeout: {error}"))?;
    stream
        .write_all(&request_bytes(method, path))
        .map_err(|error| format!("could not send {method} {path}: {error}"))?;

    let mut reader = BufReader::new(stream);
    let mut status_line = String::new();
    reader
        .read_line(&mut status_line)
        .map_err(|error| format!("no answer to {method} {path}: {error}"))?;
    let status = parse_status_line(&status_line)?;

    // Drain the headers (up to and including the blank line) so the caller gets the body alone.
    let mut header = String::new();
    loop {
        header.clear();
        let read = reader
            .read_line(&mut header)
            .map_err(|error| format!("truncated answer to {method} {path}: {error}"))?;
        if read == 0 || header.trim().is_empty() {
            break;
        }
    }

    let mut body = String::new();
    reader
        .read_to_string(&mut body)
        .map_err(|error| format!("unreadable body from {method} {path}: {error}"))?;
    Ok((status, body))
}

fn parse_status_line(line: &str) -> Result<u16, String> {
    let mut parts = line.split_whitespace();
    let version = parts.next().unwrap_or_default();
    let code = parts.next().and_then(|value| value.parse::<u16>().ok());
    match (version.starts_with("HTTP/1."), code) {
        (true, Some(code)) => Ok(code),
        _ => Err(format!("unexpected response: {:?}", line.trim())),
    }
}

/// Reads one string field out of a status body without pulling in a JSON parser pass.
///
/// The body is this app's own compact JSON (`{"enabled":true,"state":"idle",â€¦}`); the scan is
/// tolerant of whitespace so a differently configured serializer still works, and it only
/// accepts a quoted token immediately followed by a colon (a *key*, not a value).
fn json_string_field(body: &str, field: &str) -> Option<String> {
    let needle = format!("\"{field}\"");
    let mut cursor = 0;
    while let Some(offset) = body[cursor..].find(&needle) {
        let after = cursor + offset + needle.len();
        let tail = body[after..].trim_start();
        if let Some(value) = tail.strip_prefix(':').map(str::trim_start) {
            if let Some(rest) = value.strip_prefix('"') {
                return rest.split('"').next().map(str::to_owned);
            }
            return None;
        }
        cursor = after;
    }
    None
}

// ---------------------------------------------------------------------------------------------
// Binding normalisation
// ---------------------------------------------------------------------------------------------

/// Canonicalises a settings binding into the accelerator string the OS registry parses.
///
/// Accepts the same vocabulary the Voice tab records (letters, digits, `F1`â€“`F24`, navigation and
/// editing keys, `Ctrl`/`Alt`/`Shift`/`Win` in any case and any order) and rejects everything
/// else â€” including a bare letter, which as a *global* shortcut would fire while the user types.
pub fn normalize_binding(binding: Option<&str>) -> Result<String, String> {
    let raw = binding.unwrap_or("").trim();
    if raw.is_empty() {
        return Ok(DEFAULT_HOTKEY.to_owned());
    }
    if raw.chars().count() > MAX_BINDING_LENGTH {
        return Err(format!(
            "the binding is longer than {MAX_BINDING_LENGTH} characters"
        ));
    }

    let mut modifiers: Vec<&'static str> = Vec::new();
    let mut key: Option<String> = None;
    for token in raw.split('+') {
        let token = token.trim();
        if token.is_empty() {
            return Err(format!("\"{raw}\" has an empty part"));
        }
        if let Some(name) = modifier_name(token) {
            if key.is_some() {
                return Err(format!("\"{raw}\" puts a modifier after the key"));
            }
            if modifiers.contains(&name) {
                return Err(format!("\"{raw}\" repeats {name}"));
            }
            modifiers.push(name);
            continue;
        }
        if key.is_some() {
            return Err(format!("\"{raw}\" has more than one key"));
        }
        key = Some(
            key_name(token).ok_or_else(|| format!("\"{token}\" is not a key Allice can bind"))?,
        );
    }

    let key = key.ok_or_else(|| format!("\"{raw}\" has no key"))?;
    if modifiers.is_empty() && !is_function_key(&key) {
        return Err(format!(
            "\"{raw}\" needs Ctrl, Alt, Shift or Win (or a function key)"
        ));
    }

    modifiers.sort_by_key(|name| rank(name));
    let prefix = modifiers.join("+");
    Ok(if prefix.is_empty() {
        key
    } else {
        format!("{prefix}+{key}")
    })
}

fn rank(modifier: &str) -> u8 {
    match modifier {
        "Ctrl" => 0,
        "Alt" => 1,
        "Shift" => 2,
        "CmdOrCtrl" => 3,
        _ => 4,
    }
}

fn modifier_name(token: &str) -> Option<&'static str> {
    match token.to_uppercase().as_str() {
        "CTRL" | "CONTROL" => Some("Ctrl"),
        "ALT" | "OPTION" => Some("Alt"),
        "SHIFT" => Some("Shift"),
        "WIN" | "META" | "CMD" | "COMMAND" | "SUPER" => Some("Win"),
        "CMDORCTRL" | "CMDORCONTROL" | "COMMANDORCTRL" | "COMMANDORCONTROL" => Some("CmdOrCtrl"),
        _ => None,
    }
}

/// The accelerator name of one non-modifier token, or `None` when the registry cannot parse it.
///
/// Both spellings are accepted: the short form the Voice tab records (`J`, `5`, `Space`) and the
/// physical-code form the plugin's own documentation uses (`KeyJ`, `Digit5`, `Numpad5`).
fn key_name(token: &str) -> Option<String> {
    let upper = token.to_uppercase();
    if upper.len() == 1
        && upper
            .chars()
            .all(|character| character.is_ascii_alphanumeric())
    {
        return Some(upper);
    }
    if let Some(letter) = single_ascii_suffix(&upper, "KEY") {
        return Some(letter);
    }
    if let Some(digit) = single_ascii_suffix(&upper, "DIGIT") {
        return Some(digit);
    }
    if let Some(digit) = single_ascii_suffix(&upper, "NUMPAD") {
        return Some(format!("Num{digit}"));
    }
    if is_function_key(&upper) {
        return Some(upper);
    }
    let named = match upper.as_str() {
        "SPACE" => "Space",
        "ENTER" | "RETURN" => "Enter",
        "TAB" => "Tab",
        "ESCAPE" | "ESC" => "Esc",
        "BACKSPACE" => "Backspace",
        "DELETE" | "DEL" => "Delete",
        "INSERT" | "INS" => "Insert",
        "HOME" => "Home",
        "END" => "End",
        "PAGEUP" | "PGUP" => "PageUp",
        "PAGEDOWN" | "PGDN" => "PageDown",
        "UP" | "ARROWUP" => "Up",
        "DOWN" | "ARROWDOWN" => "Down",
        "LEFT" | "ARROWLEFT" => "Left",
        "RIGHT" | "ARROWRIGHT" => "Right",
        "PAUSE" => "Pause",
        "PRINTSCREEN" => "PrintScreen",
        "CAPSLOCK" => "CapsLock",
        "NUMLOCK" => "NumLock",
        "SCROLLLOCK" => "ScrollLock",
        _ => return None,
    };
    Some(named.to_owned())
}

/// `F1`â€“`F24`: the only keys allowed without a modifier.
fn is_function_key(key: &str) -> bool {
    key.strip_prefix('F')
        .and_then(|digits| digits.parse::<u8>().ok())
        .is_some_and(|number| (1..=24).contains(&number))
}

/// The single alphanumeric character after `prefix`, when the token is `<prefix><char>`.
fn single_ascii_suffix(token: &str, prefix: &str) -> Option<String> {
    let suffix = token.strip_prefix(prefix)?;
    (suffix.len() == 1 && suffix.chars().all(|c| c.is_ascii_alphanumeric()))
        .then(|| suffix.to_owned())
}

// ---------------------------------------------------------------------------------------------
// Settings document
// ---------------------------------------------------------------------------------------------

/// `voice.hotkey` from the document the frontend writes, or `None` when it is absent/unreadable.
///
/// The shell never watches the file: it is read here at boot and by [`apply_voice_hotkey`] when
/// the command is called without an explicit binding, exactly as the sub-plan's
/// *settings â†’ Rust* rule describes.
fn configured_binding(app: &AppHandle) -> Option<String> {
    let path = settings::settings_file(app).ok()?;
    let raw = std::fs::read_to_string(path).ok()?;
    // `utf-8-sig` on the Python side tolerates a BOM; a hand-edited file may have one too.
    let document: serde_json::Value =
        serde_json::from_str(raw.trim_start_matches('\u{feff}')).ok()?;
    document
        .get("voice")?
        .get("hotkey")?
        .as_str()
        .map(str::to_owned)
}

/// The tray check mark means "a turn is in progress": everything but `idle`.
fn is_active(state: &str) -> bool {
    state != "idle"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_default_binding_is_the_documented_one() {
        assert_eq!(DEFAULT_HOTKEY, "Ctrl+Shift+Space");
        assert_eq!(normalize_binding(None).unwrap(), DEFAULT_HOTKEY);
        assert_eq!(normalize_binding(Some("   ")).unwrap(), DEFAULT_HOTKEY);
    }

    #[test]
    fn case_spacing_and_order_are_normalised() {
        assert_eq!(
            normalize_binding(Some("ctrl + shift + space")).unwrap(),
            DEFAULT_HOTKEY
        );
        assert_eq!(
            normalize_binding(Some("shift+CTRL+Space")).unwrap(),
            "Ctrl+Shift+Space"
        );
        assert_eq!(normalize_binding(Some("alt+f9")).unwrap(), "Alt+F9");
        assert_eq!(normalize_binding(Some("meta+KeyJ")).unwrap(), "Win+J");
        assert_eq!(
            normalize_binding(Some("CmdOrCtrl+K")).unwrap(),
            "CmdOrCtrl+K"
        );
    }

    #[test]
    fn modifiers_are_emitted_in_a_stable_order() {
        assert_eq!(
            normalize_binding(Some("Win+Shift+Alt+Ctrl+ArrowUp")).unwrap(),
            "Ctrl+Alt+Shift+Win+Up"
        );
    }

    #[test]
    fn a_bare_key_is_only_allowed_for_a_function_key() {
        assert_eq!(normalize_binding(Some("F12")).unwrap(), "F12");
        assert!(normalize_binding(Some("A")).is_err());
        assert!(normalize_binding(Some("Space")).is_err());
        assert!(normalize_binding(Some("F25")).is_err());
    }

    #[test]
    fn malformed_bindings_are_rejected_with_a_reason() {
        for raw in [
            "Ctrl+",
            "Ctrl+Shift",
            "Ctrl+K+Shift",
            "Ctrl+Ctrl+K",
            "Ctrl+Nope",
        ] {
            let error = normalize_binding(Some(raw)).expect_err(raw);
            assert!(!error.is_empty(), "{raw} must explain why it was refused");
        }
    }

    #[test]
    fn an_over_long_binding_is_rejected() {
        let raw = format!("Ctrl+{}", "K+".repeat(MAX_BINDING_LENGTH));
        assert!(normalize_binding(Some(&raw)).is_err());
    }

    #[test]
    fn the_request_is_a_bodiless_close_connection_post() {
        let bytes = request_bytes("POST", LISTEN_PATH);
        assert_eq!(
            String::from_utf8(bytes).unwrap(),
            "POST /voice/listen HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: application/json\r\n\
             Content-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }

    /// The transport half: real bytes over a real loopback socket, and the reply parsed back.
    #[test]
    fn a_trigger_round_trips_over_loopback() {
        use std::net::TcpListener;
        use std::sync::mpsc;

        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind a loopback port");
        let port = listener.local_addr().expect("local address").port();
        let (sender, receiver) = mpsc::channel();

        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().expect("accept one connection");
            let mut request: Vec<u8> = Vec::new();
            let mut chunk = [0_u8; 256];
            while !request.ends_with(b"\r\n\r\n") {
                let read = socket.read(&mut chunk).expect("read the request");
                if read == 0 {
                    break;
                }
                request.extend_from_slice(&chunk[..read]);
            }
            sender.send(request).expect("report the request bytes");
            let body = r#"{"state":"idle"}"#;
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\
                 Connection: close\r\n\r\n{body}",
                body.len()
            );
            socket
                .write_all(response.as_bytes())
                .expect("write the response");
        });

        let (status, body) = send_request(port, "POST", LISTEN_PATH).expect("round trip");
        let received = receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("the server saw the request");
        server.join().expect("server thread");

        assert_eq!(received, request_bytes("POST", LISTEN_PATH));
        assert_eq!(status, 200);
        assert_eq!(json_string_field(&body, "state").as_deref(), Some("idle"));
    }

    #[test]
    fn a_refused_connection_is_an_error_not_a_panic() {
        // Port 0 is never listening; the trigger path must report, not unwind.
        assert!(send_request(0, "POST", LISTEN_PATH).is_err());
    }

    #[test]
    fn the_state_survives_the_status_body() {
        let body =
            r#"{"enabled":true,"mode":"ready","state":"listening","triggerMode":"open-mic"}"#;
        assert_eq!(
            json_string_field(body, "state").as_deref(),
            Some("listening")
        );
    }

    #[test]
    fn the_state_scan_ignores_values_and_whitespace_variants() {
        // A value that contains the word must not be mistaken for the key.
        let body = r#"{"detail":"the state machine","state" :  "thinking" }"#;
        assert_eq!(
            json_string_field(body, "state").as_deref(),
            Some("thinking")
        );
        assert_eq!(json_string_field(r#"{"state":null}"#, "state"), None);
        assert_eq!(json_string_field("{}", "state"), None);
    }

    #[test]
    fn the_tray_check_follows_every_active_state() {
        assert!(!is_active("idle"));
        for state in ["listening", "thinking", "speaking"] {
            assert!(is_active(state), "{state} must show as listening");
        }
    }

    /// The command has to stay registered: an unregistered handler would leave the Voice tab
    /// reporting a binding the OS never received, with no error anywhere.
    #[test]
    fn the_command_and_plugin_are_wired_in_main() {
        let source = include_str!("main.rs");
        assert!(source.contains("triggers::apply_voice_hotkey"));
        assert!(source.contains("tauri_plugin_global_shortcut::Builder::new()"));
        assert!(source.contains("triggers::install"));
    }
}
