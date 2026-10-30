# Sub-Plan: Allice Computer Control — Planner–Executor, UIA, SendInput & Vision Grounding
> Slug: allice-computer-control · Parent index: .aiw/global-plan.md · Status: Done (refreshed 2026-10-27 against the as-built tree; all six criteria closed 2026-10-29) · Created 2026-10-23

## Why
Phase 4: Allice acts on the machine. Delivers the approved hybrid API+GUI control stack — a homegrown planner–executor loop over Windows primitives (Win32 UIA via pywinauto first, PowerShell/COM where programmatic, SendInput GUI fallback, OmniParser V2-style vision grounding only when UIA fails), gated by a confirm-first permission system with ~~tray-based~~ **focused-confirm-window** destructive-op confirmation (approved decision 2; the tray menu is built once and cannot carry an accept/deny pair — see R-004, approved as designed in R-009).

## Success Criteria
- [x] A natural-language task ("open Notepad, write 'hola', save it") executes across ≥3 windows/apps using UIA-first actions with SendInput fallback, audited step-by-step in a visible task panel.
- [x] Permission gate: ~~destructive actions (delete, overwrite file, send email/message, process kill, registry) ALWAYS require tray confirmation~~ **irreversible actions (delete, process kill, registry write) ALWAYS require confirmation and cannot be switched off; destructive-but-reversible actions (overwrite file, send message, close window) confirm by default, controlled by `permissions.destructiveAlwaysConfirm`** — corrected 2026-10-27 19:10: the shipped `permissions` section already carries a `destructiveAlwaysConfirm` switch (`src/shared/settings.ts:154`), so an unconditional rule would make that switch a control that does nothing; non-destructive actions run when `permissions.computerControl` is enabled (R-005); the split is the user-approved form (ESC-5 approved 2026-10-27 — R-011).
- [x] UIA tree inspection works on standard apps (Notepad, Explorer, Chrome-style) and degrades — with a visible, recorded reason — to the vision fallback when it is enabled, or to a clean `task.error` naming UIA as the blocker when it is off.
- [x] ~~OmniParser-style grounding service loads on demand (not resident), stays within VRAM budget alongside the audio stack (~7 GB headroom per options-report §1), and is OFF by default in settings.~~ **Vision grounding is OFF by default, runs only when `permissions.grounding` is on, costs exactly one vision-slot request per unusable-UIA observation, and loads no local model at all (no weights, no VRAM, no download)** — corrected 2026-10-27 19:10: the shipped backend is the model on the `vision` slot, not a resident ONNX detector ~~(R-007; OPEN — ESC-2)~~ **(R-007, accepted by the user 2026-10-27 — R-010)** — corrected 2026-10-27 19:40: ESC-2/ESC-6 are answered, so this wording is authoritative rather than a proposal; the only remaining condition is node 1.7's `IMAGE_SUPPORTED` verdict.
- [x] Every action is written to an audit log (JSONL at `paths.data_dir() / "audit.jsonl"`) with timestamp, task id, tool, capabilities, decision, redacted args and outcome.
- [x] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` pass; the Notepad integration test passes locally (marked `@pytest.mark.notepad`, deselected by default).

## What
Approved architecture, unchanged: homegrown planner–executor over Windows primitives; UIA first; PowerShell/COM where programmatic; SendInput fallback; vision grounding only when UIA fails and only when explicitly enabled; confirm-first gate for irreversible/destructive operations; audit log; visible task panel.

### Settings ownership (which mirror owns which field)
| Field | Written by | Read by | Notes |
|---|---|---|---|
| `permissions.computerControl` | TS (`persistSettings` via `SETTINGS_SECTIONS`) | Python `PermissionSettings` | already exists; default `false` |
| `permissions.screenCapture` | TS | Python | already exists; default `false` |
| `permissions.webcam` | TS | Python (SP-7) | already exists; default `false` |
| `permissions.destructiveAlwaysConfirm` | TS | Python | already exists; default `true` |
| **`permissions.grounding`** | **TS — must be added in 3 places** (`PermissionSettings` interface `settings.ts:149-155`, `defaultSettings` `:221-226`, `normaliseSettings` `:388-393`; `settingsDocument` `:413` spreads the section, so it needs no edit — asserted, not assumed) | **Python — new `PermissionSettings` model in `config.py`** | **absent today**; default `false` |
| `control.plannerModel` / `control.maxSteps` | — | — | **deliberately not added.** The planner uses the `chat` slot through the injected `ModelProvider`; the step budget is the module constant `MAX_TASK_STEPS = 12`. If it is ever wanted, a `control` section means five edits — `Settings` (`settings.ts:177-185`), `SETTINGS_SECTIONS` (`:188-196`), `defaultSettings` (`:201-231`), `normaliseSettings` (`:349-404`) and Python `Settings` (`config.py:220-232`) — plus a tab branch. Ask first (R-006; decided as-is by the user on 2026-10-27 — R-012, ESC-4 closed). |

The TS mirror is the **only** writer (the sidecar never writes settings — `config.py:8-13`). A field the sidecar reads but the TS document does not carry can never be persisted: `normaliseSettings` rebuilds the document field-by-field, so an unknown key is dropped on the next save (`settings.ts:349-404`), and `persistSettings` writes only `SETTINGS_SECTIONS` (`:188-196`, `:484-492`).

### New surfaces
- `control/registry.py` — declarative tool registry: every tool declares `capabilities`, `irreversible`, `destructive`, and a typed signature that doubles as the model's JSON schema.
- `control/gate.py` — decision policy (`allow` / `confirm` / `deny`), pending-request map, `asyncio` await with timeout → deny, resolver protocol so branch 1 is testable with no UI.
- `control/audit.py` — append-only JSONL at `paths.data_dir() / "audit.jsonl"`, process lock, one write per line, redaction.
- `control/uia.py`, `control/input.py`, `control/shell.py`, `control/screen.py` — the four primitive layers, each lazily importing its library.
- `control/planner.py` — one PydanticAI `Agent` with the registry's tools registered on it; every tool call goes gate → dispatch → audit → `task.step`.
- `control/service.py` — `ControlService`: availability, task start/cancel, task bookkeeping, the grounding observation policy.
- `control/grounding.py` — screenshot → `ActionTarget` list via one structured call on the **vision** slot (no local model).
- Routes (closures inside `create_app`, no `APIRouter`): `GET /control/status`, `POST /control/tasks`, `POST /control/tasks/{task_id}/cancel`, `GET /control/pending`, `POST /control/requests/{request_id}`.
- Rust: a `confirm` window (on demand, always-on-top, focused) + `show_confirm` command + its own capability file.
- Frontend: `src/pages/chat/taskPanel.ts` (step log + waiting-for-confirmation row), `src/pages/confirm/*` (the decision page), and six new SSE names registered in all three places in `src/shared/api.ts`.

## Context & References

### Documentation & References
```yaml
# MUST READ — verified in this tree on 2026-10-27 unless marked otherwise
- file: core/allice_core/app.py
  why: |
    `create_app` at :624-632 (keyword-only collaborators: settings_provider, model_provider, bus,
    voice, memory, enable_voice). CORS at :717-725 with allow_methods ["GET","POST","OPTIONS"]
    (:720). Lifespan :679-707 — voice start, memory warm-up task, and the shutdown block that
    cancels `turns` + warm-up. `turns: set[asyncio.Task]` at :670, published as
    `app.state.pending_turns` at :727. `/memory/*` closures :891-1027 are the pattern to mirror:
    reads answer 200 with `available:false`; only hard failures raise HTTPException; mutations are
    POST; blocking work goes through `asyncio.to_thread`. `ChatRequest` body is `message: str`
    (:162-166) — the transport is text-only.
  critical: there is no APIRouter anywhere; a new route that is not a closure inside create_app
    does not exist at runtime.

- file: core/allice_core/agent.py
  why: |
    `ModelProvider = Callable[[Modality], RoutedModel]` at :100. `routing_model_provider` at
    :342-359 reads settings per call and builds the model. `run_turn` at :180-263 hardcodes the
    `chat` slot (:202) and builds `Agent(model, instructions=...)` with NO tools, no toolsets and
    no output_type (:218-220). `to_model_messages` at :139-147 builds `UserPromptPart(content=str)`
    / `TextPart` — text only.
  critical: the chat agent cannot be reused as the planner; a second Agent is required, and the
    chat turn's wire contract must not change.

- file: core/allice_core/ipc/bus.py
  why: :27-72 — `EventBus.publish(name, payload)` fans out to bounded queues; no request/reply, no
    ack, no correlation id, no thread-safety (`subscribe`/`publish` touch the set from the loop
    only). `DEFAULT_QUEUE_SIZE = 1024` at :24 and an overflow drops the OLDEST event (:63-66).
  critical: a confirmation cannot travel over the bus in both directions. The answer must be an
    HTTP POST; the bus only announces that a request exists.

- file: core/allice_core/ipc/events.py
  why: event-name constants :75-92, `EVENT_NAMES` :94-109 (documentation only, nothing validates
    against it), `encode_sse` :280-287 (the SSE frame carries its own `event` field plus a JSON
    `data:` line).
  critical: adding names here is cosmetic; the frontend's allow-list is what decides.

- file: core/allice_core/config.py
  why: |
    `Settings` at :220-232 — only `models, voice, memory, opencode`, `extra="ignore"`,
    frozen. `Modality = Literal["chat","vision","utility"]` at :58. `MODEL_DEFAULTS` at :51-55
    (all three = `mimo-v2.6-flash`). `settings_path()` at :235-237 → `paths.data_dir()`.
    `load_settings()` at :240-271 never raises. There is NO `permissions` model.
  critical: a `permissions` key in settings.json is silently dropped by this model today, so the
    gate would read defaults forever. `PermissionSettings` must be added before any gate logic.

- file: core/allice_core/paths.py
  why: `DATA_DIR_ENV`, `app_base()`, `data_dir()`, `db_path()` — the only `%APPDATA%\Allice`
    computation in Python. `core/tests/test_paths.py:112-122` fails the build if any module other
    than paths.py contains a standalone `"Allice"` string literal.
  critical: the audit file is `paths.data_dir() / "audit.jsonl"`. Writing `%APPDATA%\Allice\...`
    literally in control/audit.py breaks that test.

- file: core/allice_core/llm/resolver.py
  why: :30-68 — resolution order is active catalog → bundled seed → per-modality default, with a
    warning. `resolve("vision")` is how the grounding call picks its model.
  critical: `modality` metadata routes nothing; `build_model` switches on `endpoint_style` only.

- file: core/allice_core/llm/opencode.py
  why: :57 DEFAULT_BASE_URL, :129 `OpenAIChatModel`, :184-197 the `google`-style fallback that
    silently re-routes through openai-completions.
  critical: the image probe must send through this same factory so its verdict describes the
    path grounding will actually use.

- file: core/pyproject.toml
  why: |
    dependencies :7-30 (no Windows-automation package present); `[tool.uv] exclude-dependencies =
    ["onnxruntime"]` :52-53 (hard-won: keep it); mypy strict :66-72 with per-module
    `ignore_missing_imports` overrides :77-98; pytest `addopts = "-ra -m \"not gpu and not
    embedding\" --strict-markers"` :108 and markers :109-112 (only `gpu`, `embedding`).
  critical: `-m notepad` currently FAILS the run ("notepad" is not a registered marker under
    --strict-markers). Both new markers must be registered in the same change that adds the
    command, or the validation loop is a lie.

- file: core/tests/conftest.py
  why: autouse `_forbid_model_requests` (override_allow_model_requests(False)) at :25-28 and autouse
    `_isolated_data_home` (ALLICE_DATA_DIR=tmp_path/data-home) at :31-34.
  critical: any test that would touch the network fails loudly — the planner tests must use
    `FunctionModel`, never TestModel's real transport. The audit tests get a tmp data home for free.

- file: src/shared/settings.ts
  why: |
    `PermissionSettings` :149-155 (4 fields, no `grounding`); `Settings` :177-185;
    `SETTINGS_SECTIONS` :188-196; `defaultSettings` :201-231 (permissions defaults
    false/false/false/true at :221-226); `normaliseSettings` :349-404 (permissions block
    :388-393); `settingsDocument` :407-425 (spreads `...settings.permissions` at :413);
    `persistSettings` :484-492 (writes only SETTINGS_SECTIONS).
  critical: unknown keys are dropped on every save. Adding a field means touching the interface,
    the defaults, the normaliser — and, only for a new TOP-LEVEL section, SETTINGS_SECTIONS.

- file: src/shared/api.ts
  why: |
    `ChatEventPayloads` :84-93, `CHAT_EVENT_NAMES` :98-108, `decodePayload` :599-646,
    `dispatchFrame` :300-308 (an unknown name is dropped with NO log). Note :616: every event that
    is not `backend.status` must carry a non-empty `turnId` or `decodePayload` returns null.
  critical: a new name must be added in all three places AND its early branch must sit above the
    `turnId` guard, or the event vanishes silently — the exact failure mode this sub-plan must
    avoid for `permission.request`.

- file: src/pages/chat/chat.ts
  why: |
    `ChatBackend = Pick<BackendClient, "connect"|"on"|"onStatus"|"postChat"|"status">` :73-76;
    `ROOT_ID`/`NOTICE_ID`/`MESSAGE_LIST_ID` :41-44; `ensureMessage` :154-179 (article
    `message message--<role>`, `div.message__text` via `bodyOf`); composer :216-273;
    `attachBackend` :476-507 (the seam to add `task.*`/`permission.*` listeners);
    `startChat` :510-521; `mountChat` :534-579 (header → list → composer at :574-575; returns the
    list, so the return type must not change).
  critical: there is no attachment slot and no panel slot. The panel is a new element queried by
    id (the `showBackendNotice` idiom at :458-467), not a change to mountChat's return type.

- file: src/pages/settings/shell.ts
  why: `TABS` :19-26; the `if (id === …)` chain :61-78 ending in `renderPlaceholderTab` (:78);
    `tabs/placeholder.ts` is shared by Skills AND Permissions (:5-12).
  critical: Permissions must gain a branch BEFORE the fallback, and placeholder.ts stays for Skills.

- file: src/pages/settings/memoryApi.ts
  why: the canonical per-page sidecar client: `invoke("get_sidecar_port")`, plain `fetch` to
    `http://127.0.0.1:<port>`, `{ok:false, detail}` instead of throwing, injectable
    `discoverPort`/`fetch` for vitest.
  critical: the confirm page's client mirrors this file, not api.ts.

- file: src-tauri/src/tray.rs
  why: |
    Menu ids :34-40, `TrayAction` :47-64, `init` :84-146 — the menu is built ONCE and only
    `CheckMenuItem::set_checked` mutates at runtime (:194-198). Order pinned by a source-reading
    test :234-262. Polls at 500 ms (:175-208) and 1 s (triggers::watch_tray).
  critical: "tray confirmation" cannot be built on this menu without runtime append/remove, which
    the order test and the build-once design both forbid. That is why the channel is a window.

- file: src-tauri/src/windows.rs
  why: |
    Labels/entries :23-42; `open_settings_window` :209-240 is the single-flight, worker-thread
    pattern (`SETTINGS_PENDING: AtomicBool`, `std::thread::Builder`, creation posted to the loop)
    — copy it verbatim for `confirm`. Builder flags for the overlay at :415-435. Tests :690-730
    read constants from source.
  critical: creating a WebView2 window inside a Win32 message dispatch deadlocks; and
    `AppHandle::run_on_main_thread` runs inline when already on the main thread, so it cannot
    defer anything from a menu/tray callback.

- file: src-tauri/src/main.rs
  why: plugin registration :43-60, `invoke_handler!` :61-71 (a new command MUST be registered here
    or invoke fails at runtime), `setup` :72-93 — `tray::init`, hotkey, the R-005 migration, then
    `app.manage(sidecar::Sidecar::start(..))` at :91.
  critical: anything the sidecar reads at boot must be migrated before :91. `permissions.grounding`
    is read per-request, not at boot, so no Rust migration is needed for it.

- file: src-tauri/capabilities/default.json
  why: `windows: ["chat","settings"]`, permissions `core:default`, store load/set/save, and
    `http:default` scoped to `https://opencode.ai/inference/go/*`.
  critical: a new window label is NOT covered by this file. `overlay.json` is the precedent for a
    per-window capability; the confirm window needs its own.

- file: src-tauri/Cargo.toml
  why: plugins present = single-instance, store, http, global-shortcut; no HTTP client crate and no
    notification plugin.
  critical: `triggers::send_request` (:264-302) is a hand-rolled std::net HTTP/1.1 client — the
    only reason a Rust-side poll of the sidecar is possible without a new dependency.

- file: core/tests/test_app_ipc.py
  why: `test_the_ipc_routes_are_registered` :119-131 counts APIRoute pairs from `create_app`;
    `test_cors_answers_the_app_origins_only` :227-255 pins allow_methods.
  critical: new routes are additive for that test; widening CORS is not an option, so cancel and
    decisions are POSTs.

- file: .aiw/worklogs/planning.md
  why: entry 2026-10-27 12:05 (dependency map, GR-010 do-not-bump list) and the SP-5/SP-9 entries
    for the current gate baselines.
  critical: this sub-plan adds dependencies; that is a FEATURE change, not the deferred hygiene
    pass — no existing version may move.

# PydanticAI 2.61.0 — verified by running against core/.venv on 2026-10-27 (not from memory)
- doc: https://ai.pydantic.dev/tools/
  section: function tools, RunContext, tool schemas
  critical: |
    `@agent.tool` injects `RunContext[Deps]` and EXCLUDES it from the JSON schema.
    `@agent.tool_plain` REJECTS a RunContext parameter ("RunContext annotations can only be used
    with tools that take context"). Dynamic registration works and preserves the wrapped
    signature: `agent.tool(functools.wraps(fn)(wrapper), name=..., description=...)` produced
    schema `{properties:{window,control}, required:[window,control]}` in the probe.

- doc: https://ai.pydantic.dev/output/
  section: structured output via output_type
  critical: |
    `Agent(model, output_type=Model)` and per-run `agent.run(prompt, output_type=Model)` both exist
    in 2.61 (`inspect.signature(Agent.run)` shows `output_type`). A structured result arrives as a
    `ToolCallPart` named `final_result` (available as `info.output_tools[0].name`) when driving
    the loop with `FunctionModel`.

- doc: https://ai.pydantic.dev/testing/
  section: FunctionModel / TestModel
  critical: |
    `pydantic_ai.models.function.FunctionModel(fn)` where `fn(messages, info) -> ModelResponse`
    gave a full two-request tool loop offline in ~0.2 s on this machine. Use it for the planner
    tests: `TestModel(call_tools='all')` executes tools but cannot script a *sequence*, and
    `conftest.py` forbids real requests anyway.

- doc: https://ai.pydantic.dev/message-history/ (multimodal content)
  section: BinaryImage / ImageUrl in a user prompt
  critical: |
    `pydantic_ai.messages.BinaryImage(data=<bytes>, media_type="image/png")` is a `UserContent`,
    so `agent.run(["<prompt>", BinaryImage(...)])` is the supported way to send an image.
    `UserPromptPart.content` is typed `str | Sequence[UserContent]` — this is the ONLY change the
    image probe needs; `agent.py`'s text-only `to_model_messages` stays untouched.

- doc: https://pywinauto.readthedocs.io/en/latest/code/pywinauto.controls.uia_controls.html
  section: EditWrapper
  critical: |
    `set_text(text)` is an ALIAS for `set_edit_text(text)` (Context7-confirmed). Both are UIA
    ValuePattern writes and both fail on wrappers that do not expose it — Notepad's modern editor
    is a `Document` control, so `type_keys` (or the clipboard) is the documented fallback.
    `print_control_identifiers(depth=N)` prints the unique identifier tree used to build specs.

- doc: https://python-mss.readthedocs.io/
  section: monitors + tools.to_png
  critical: |
    `mss.mss().monitors[0]` is the union of all monitors; `[1..n]` are individual displays.
    `mss.tools.to_png(rgb_bytes, (w, h))` returns PNG bytes — no Pillow needed for capture.
    mss sets the process DPI-aware on Windows, which is exactly why the whole control package must
    do it once, explicitly, before pyautogui/pywinauto import.
```

### Current Codebase Structure
```bash
core/allice_core/
├── app.py                  # create_app :624-1032; route closures; CORS :717-725; lifespan :679-707
├── agent.py                # ChatAgent.run_turn :180-263 (chat slot, no tools); ModelProvider :100
├── config.py               # Settings :220-232 (no permissions); MODEL_DEFAULTS :51-55
├── paths.py                # the only %APPDATA%\Allice computation; DATA_DIR_ENV
├── ipc/bus.py              # fan-out only (no request/reply); :55-72
├── ipc/events.py           # name constants :75-92; EVENT_NAMES :94-109
├── llm/{resolver.py,opencode.py,catalog.py}
├── memory/                 # SP-5: schema.sql, db.py, service.py, routes in app.py
└── voice/                  # SP-3: runtime, speech, capture, latency
core/tests/
├── conftest.py             # autouse: no model requests, ALLICE_DATA_DIR=tmp
├── test_app_ipc.py         # route registration :119; CORS :227
└── test_paths.py           # no second "Allice" literal :112-122
src/pages/chat/chat.ts      # mountChat :534-579, attachBackend :476-507, no panel slot
src/pages/settings/shell.ts # TABS :19-26, branch chain :61-78, placeholder fallback :78
src/shared/{settings.ts,api.ts,catalog.ts}
src-tauri/src/{main.rs,tray.rs,windows.rs,triggers.rs,settings.rs,sidecar.rs}
src-tauri/capabilities/{default.json,overlay.json}
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/control/
├── __init__.py        # NEW  DPI awareness once + lazy-import rule; no third-party import at module load
├── capabilities.py    # NEW  Capability literal + CapabilitySet helpers (pure)
├── registry.py        # NEW  ToolSpec, @control_tool, Registry.dispatch (gate -> audit -> run)
├── gate.py            # NEW  Decision, policy_for, PendingRequest, Gate.request/allow, resolver protocol
├── audit.py           # NEW  append-only JSONL at paths.data_dir()/"audit.jsonl", lock, redaction
├── redact.py          # NEW  redact_args / task_summary (panel-safe) — pure, table-tested
├── uia.py             # NEW  UIA backend chosen by 3.1 (pywinauto Desktop(backend="uia"), or uiautomation on the sanctioned fallback); single worker + timeouts
├── input.py           # NEW  pyautogui + pyperclip (SendInput underneath); failsafe policy
├── shell.py           # NEW  PowerShell runner, cmdlet allowlist, -EncodedCommand, timeout
├── screen.py          # NEW  mss capture -> PNG bytes (mss.tools.to_png), monitor mapping
├── grounding.py       # NEW  vision-slot structured call -> ActionTarget list (no local model)
├── planner.py         # NEW  PydanticAI agent with the registry's tools; MAX_TASK_STEPS budget
└── service.py         # NEW  ControlService: availability, start/cancel task, observation policy
core/tests/control/
├── __init__.py        # NEW  required by strict mypy on a test subpackage (memory/ precedent)
├── test_settings.py   # NEW  permissions.grounding parity TS<->Python, defaults, normalisation
├── test_registry_gate.py
├── test_audit.py
├── test_control_api.py    # /control/* over ASGITransport incl. pending+decision round trip
├── test_planner.py        # FunctionModel-driven loop, budget, cancel, denial
├── test_uia_notepad.py    # @pytest.mark.notepad
└── test_image_capability.py  # @pytest.mark.live — the GR-009 verdict
src/pages/chat/taskPanel.ts        # NEW  task.*/permission.* rendering + panel slot element
src/pages/chat/chat.ts             # MOD  panel element in mountChat + listeners in attachBackend
src/pages/confirm/
├── confirm.html                   # NEW  4th vite entry (repo root, like the other three)
├── main.ts                        # NEW  bootstrap
├── confirm.ts                     # NEW  renderer (pure enough for happy-dom)
├── confirmApi.ts                  # NEW  port + GET /control/pending + POST /control/requests/{id}
└── confirm.css                    # NEW
src/shared/settings.ts             # MOD  permissions.grounding (3 spots)
src/shared/api.ts                  # MOD  ChatEventPayloads + CHAT_EVENT_NAMES + decodePayload
src/pages/settings/tabs/permissions.ts   # NEW  replaces the placeholder for this tab only
src/pages/settings/shell.ts        # MOD  import + branch before the fallback
src-tauri/src/windows.rs           # MOD  CONFIRM_LABEL/ENTRY/SIZE + open_confirm_window + show_confirm
src-tauri/src/main.rs              # MOD  register show_confirm in generate_handler!
src-tauri/capabilities/confirm.json # NEW  windows:["confirm"], core:default + core:window:allow-close
vite.config.ts                     # MOD  confirm entry in rolldownOptions.input
```

### Known Gotchas & Library Quirks
```text
# CRITICAL (no APIRouter): every route is a closure inside create_app (app.py:624-1032). A
#   control/api.py module would be dead code that never registers. Add closures before `return app`
#   (:1029) and add the collaborators to create_app's keyword-only signature.

# CRITICAL (settings are write-once-by-TS): normaliseSettings rebuilds the document field by field
#   (settings.ts:349-404) and persistSettings writes only SETTINGS_SECTIONS (:484-492). A settings
#   key that is not in BOTH is dropped on the next save. permissions.grounding needs the interface,
#   the defaults and the normaliser — a new top-level section would also need SETTINGS_SECTIONS.

# CRITICAL (mypy is strict): `uv run mypy .` runs with strict = true over allice_core AND tests.
#   pywinauto/pyautogui/pyperclip/mss ship no stubs. Add them to the EXISTING per-module override
#   list (pyproject.toml:77-98) with ignore_missing_imports = true — do not create local .pyi
#   shims. Also add `core/tests/control/__init__.py`: a test subpackage without it fails strict
#   mypy (the memory/ precedent).

# CRITICAL (markers): `-m notepad` currently ERRORS because only `gpu` and `embedding` are
#   registered and --strict-markers is on (pyproject.toml:108-112). Register `notepad` and `live`
#   and extend addopts in the same change as the test that uses them.

# CRITICAL (SSE allow-list): the frontend drops unknown event names with no log
#   (api.ts:300-308), and decodePayload returns null for any non-backend.status event without a
#   non-empty `turnId` (api.ts:616). task.*/permission.* carry taskId/requestId, so each needs an
#   early branch ABOVE that guard.

# CRITICAL (bus is one-way): bus.py has no reply channel and no correlation id. The gate's await
#   must be resolved by an HTTP POST; the bus event only tells the UI a request exists.

# GOTCHA (pywinauto + COM): UIA is COM. A worker thread must call CoInitialize before touching a
#   wrapper and CoUninitialize after; pywinauto does not do it for you reliably. Serialize every
#   UIA call through ONE dedicated worker thread (a `ThreadPoolExecutor(max_workers=1)`), never
#   `asyncio.to_thread` at large, or two turns can deadlock in comtypes.

# GOTCHA (pywinauto can hang): a UIA call against an unresponsive window blocks the thread and
#   CANNOT be cancelled. Bound it with wait_for + a timeout, report `status="timeout"`, and replace
#   the worker (shutdown(wait=False) then a new executor) so the next call is not queued behind the
#   wedged one. Say so in the docstring instead of pretending cancellation works.

# GOTCHA (Notepad): modern Notepad's editor is a `Document` control; EditWrapper.set_text (an alias
#   of set_edit_text) may raise. Probe `control_type` and use type_keys / clipboard paste. Verify on
#   the real app at node 3.2 before building 3.6's success on it.

# GOTCHA (pyautogui): FAILSAFE defaults ON — moving the cursor into a screen corner raises
#   FailSafeException. Keep it ON (emergency stop), surface it as an `aborted` observation, and say
#   so in the Permissions tab copy. `write()` is ASCII-only: non-ASCII goes through
#   pyperclip.copy + hotkey("ctrl","v").

# GOTCHA (DPI): pyautogui and mss each set process DPI awareness on import; pywinauto does not.
#   Set it ONCE in control/__init__.py (`ctypes.windll.shcore.SetProcessDpiAwareness(2)`, fallback
#   `user32.SetProcessDPIAware()`) before any of them is imported, and treat every coordinate in
#   this package as a PHYSICAL pixel. NOTE: the reference machine has no display with a non-100%
#   scale factor (SP-4 R-008), so the mixed-DPI path is unit-tested only — see node 5.2.

# GOTCHA (mss monitors): monitors[0] is the union of all screens; [1..n] are displays. Map an
#   ActionTarget's screenshot pixels back to screen pixels with the captured monitor's rect, never
#   by assuming origin (0,0).

# GOTCHA (window creation): building a WebView2 window inside a Win32 message dispatch deadlocks.
#   Copy windows.rs:209-240 (single-flight AtomicBool + worker thread). run_on_main_thread runs
#   INLINE when already on the main thread, so it is not a deferral mechanism.

# GOTCHA (capabilities): a new window label needs its own capability file; default.json covers
#   only ["chat","settings"] and overlay.json only ["overlay"]. Without `core:window:allow-close`
#   the confirm page cannot close itself (verified present in gen/schemas/desktop-schema.json:1430).

# GOTCHA (tray): the menu is built once (tray.rs:84-146) and a source-reading test pins the item
#   order (:234-262). Do not append/remove items at runtime for a confirmation; that is exactly
#   the design this plan rejects (R-004).

# GOTCHA (paths): core/tests/test_paths.py:112-122 fails if any Python module other than paths.py
#   contains a standalone "Allice" literal. audit.py must go through paths.data_dir().

# GOTCHA (deps): [tool.uv] exclude-dependencies = ["onnxruntime"] (pyproject.toml:52-53) is a
#   hard-won guard — do not touch it. `uv add pywinauto pyautogui pyperclip mss` is a FEATURE
#   change (new capability); it is not the GR-010 hygiene pass, and no existing pin may move.
#   pyautogui brings pyscreeze (and therefore Pillow); pywinauto brings pywin32 + comtypes.
#   Record the resolved set with `uv tree --invert pywinauto` in the node report.

# PATTERN (degrade as data): a feature that is off, cold or unavailable answers 200 with
#   `available:false` + `detail` (app.py:891-903 for memory). Only a hard failure raises. Control
#   follows the same rule for /control/status, /control/pending and every "permission off" case.

# PATTERN (task ids, not turn ids): a control task is not a chat turn. Use taskId and keep the
#   chat wire contract (turnId) untouched; the panel keys on taskId.
```

## Task Tree
> Five top-level branches. The orchestrator executes one branch at a time and stops for the user to check before anything is committed, so **every branch is independently shippable** and no branch depends on a node in a later branch. Branch 4 is decided (R-010) and starts as soon as node 1.7 reports `IMAGE_SUPPORTED=true`; a `false`/`unknown` verdict blocks it on that evidence alone, with `permissions.grounding` shipped visible-but-inert. 24 nodes total.

## 1. Settings, tool registry, gate skeleton & audit (unit-green, no Windows automation)  [~]  owner: builder
### 1.1. `permissions.grounding` in both mirrors + Python `PermissionSettings`  [x]  owner: builder
- accept:
  - a) `PermissionSettings` in `src/shared/settings.ts:149-155` carries `grounding: boolean`; `defaultSettings().permissions.grounding === false` (`:221-226`); `normaliseSettings(undefined).permissions.grounding === false` and `normaliseSettings({permissions:{grounding:true}}).permissions.grounding === true` (`:388-393`); `settingsDocument(defaultSettings()).permissions` contains the key (spread at `:413` covers it — asserted, not assumed).
  - b) `config.py` gains `class PermissionSettings(BaseModel)` with the four shipped fields + `grounding: bool = False`, `extra="ignore"`, `populate_by_name=True`, and `Settings.permissions: PermissionSettings = PermissionSettings()`; `load_settings()` on a document with no `permissions` key returns all-default; a document with `{"permissions":{"grounding":true}}` returns `grounding is True`.
  - c) A parity test (`core/tests/control/test_settings.py`) reads `src/shared/settings.ts` as text and asserts every `PermissionSettings` field name and default literal in TS appears in the Python model — the SP-5/SP-9 mirror-parity idiom, no network.
  - d) `uv run mypy .` stays clean; a `permissions` key in a fixture document is no longer dropped.
- how: MODIFY `src/shared/settings.ts` at `:149-155` (interface), `:221-226` (defaults), `:388-393` (normaliser) — do NOT touch `SETTINGS_SECTIONS` (no new section). MODIFY `core/allice_core/config.py` — add `PermissionSettings` above `Settings` (`:220`) and the field at `:229-232`; export it in `__all__` (`:29-45`). MIRROR the docstring style of `MemorySettings` (`:206-218`) and state that `grounding` is read per request, never at boot. CREATE `core/tests/control/__init__.py` and `core/tests/control/test_settings.py`.

### 1.2. Settings → Permissions tab replaces the placeholder for that tab only  [x]  owner: builder
- accept:
  - a) The one placeholder test that currently asserts BOTH remaining placeholder tabs (`settings.ui.test.ts:438-454`, "keeps the placeholder on the tabs that still have no panel") keeps its Skills half (`[role="tab"]` index 4) and loses its Permissions half (index 5); a new case clicks index 5 and asserts the real panel is rendered with `PLACEHOLDER_MESSAGE` absent.
  - b) The panel renders five switches: Computer control, Screen capture, Webcam, Vision grounding, "Always confirm destructive actions" — each with the copy that explains the gate (`grounding` explains it costs one vision request and is off by default; the destructive switch explains that irreversible actions ignore it).
  - c) Toggling any switch calls `session.persist(next)` exactly once with the whole document and the new value; a rejected persist (stub throws) leaves the switch showing the OLD value and shows the existing toast/banner pattern.
  - d) `pnpm biome check .`, `pnpm exec tsc --noEmit`, `pnpm test` green; `tabs/placeholder.ts` still exists (Skills uses it).
- how: CREATE `src/pages/settings/tabs/permissions.ts` — MIRROR `tabs/memory.ts` (immediate-persist controls, `panel__header`/`hint`) and `tabs/avatar.ts` (switch rows). MODIFY `src/pages/settings/shell.ts` — import at `:13-17`, branch `if (id === "permissions")` before the `renderPlaceholderTab` fallback at `:78`. MODIFY `src/pages/settings/settings.ui.test.ts` — split `:438-454` (Skills half stays, Permissions half becomes a real-panel assertion) and add the toggle/persist cases; reuse the existing `__TAURI_INTERNALS__` + `plugin:store|set` stub (`:301-303`, `:815-822`) rather than inventing a second harness.

### 1.3. Tool registry with capabilities, irreversibility and a typed signature  [x]  owner: builder
- accept:
  - a) `ToolSpec` carries `name`, `description`, `capabilities: frozenset[Capability]`, `irreversible: bool`, `destructive: bool`, and the callable whose signature becomes the model's JSON schema.
  - b) `Capability` is a closed `Literal` — `uia.read`, `uia.act`, `input.send`, `screen.capture`, `shell.run`, `fs.read`, `fs.write`, `fs.delete`, `proc.run` — and `Registry.register` rejects an unknown string at import time (table-driven test).
  - c) `registry.dispatch(tool, args)` on a registry with no gate configured runs the tool and returns an `Observation(status, summary, detail, data)`; a tool raising `TimeoutError`/`Exception` yields `status="error"` with a redacted detail and never propagates.
  - d) Registering the same name twice raises; `registry.specs()` is stable in declaration order (the planner registers tools in that order).
  - e) `control_tool` preserves the wrapped function's signature through `functools.wraps` — a test asserts `inspect.signature(spec.callable)` equals the original's, and that `ToolSpec.callable.__wrapped__` is the undecorated function (this is exactly what makes 3.6's `agent.tool(...)` schema generation correct).
- how: CREATE `core/allice_core/control/__init__.py` (module docstring + the DPI rule + `if sys.platform == "win32": _set_dpi_awareness()` guarded by `ctypes`; NO third-party import at module load), `control/capabilities.py` (the `Capability` literal + `Capability.__all__`), `control/registry.py` (`@dataclass(frozen=True, slots=True) class ToolSpec`, `Observation`, `Registry`, `control_tool(...)` decorator that stores the spec on the function). MIRROR the module style of `memory/db.py` (module logger, `__all__`, no import-time side effects beyond the DPI call).

### 1.4. Audit log: JSONL beside the settings document  [x]  owner: builder
- accept:
  - a) `audit_path() == paths.data_dir() / "audit.jsonl"`; a test monkeypatches `ALLICE_DATA_DIR` and asserts the file lands there; `core/tests/test_paths.py` still passes (no `"Allice"` literal in the new module).
  - b) `AuditLog.append(record)` writes exactly one line per call, each a complete JSON object, under a `threading.Lock`; 200 concurrent appends from 8 threads produce 200 parseable lines (no interleaving).
  - c) A record carries `ts` (UTC ISO-8601), `taskId`, `step`, `tool`, `capabilities` (sorted), `decision`, `args` (redacted), `outcome`, `detail`, `durationMs`.
  - d) `redact_args` masks the value of any key matching `password|token|key|secret|subscription` and truncates every string to 200 chars; `task_summary` (the panel-visible string) never contains an absolute path, never contains a redacted key's value, and is ≤160 chars — proven table-driven in `test_audit.py`.
  - e) `AuditLog` degrades: an unwritable directory logs once and the append becomes a no-op that returns `False` — an audit failure never fails an action.
- how: CREATE `core/allice_core/control/audit.py` + `control/redact.py`. Use `paths.data_dir()` (never a literal), `path.parent.mkdir(parents=True, exist_ok=True)`, `open(..., "a", encoding="utf-8", newline="\n")`, `json.dumps(..., ensure_ascii=False, separators=(",",":"))`, then one `write` per record inside the lock. MIRROR the logger/`__all__` style of `memory/db.py`. Wire nothing yet — 1.5/3.6 call it.

### 1.5. Permission gate: policy, pending map, timeout → deny  [x]  owner: builder
- accept:
  - a) `policy_for(spec, settings)` is pure and table-tested: `computerControl=False` → `deny` for every capability; `screenCapture=False` → `deny` for any spec carrying `screen.capture`; `irreversible=True` → `confirm` regardless of `destructiveAlwaysConfirm`; `destructive=True` → `confirm` when `destructiveAlwaysConfirm` (default) and `allow` when it is off; otherwise `allow`.
  - b) `Gate.request(...)` inserts the pending request BEFORE it publishes `permission.request` (so a UI that fetches immediately cannot miss it), awaits an `asyncio.Future` with the constructor's `timeout` (`CONFIRM_TIMEOUT_SECONDS = 90` in production, overridable so tests use 50 ms), and on timeout records `decision="timeout"` and returns deny.
  - c) Resolution is exclusive: the first `resolve(request_id, "approved"|"denied")` wins and returns `True`; a second call returns `False` without changing the outcome; an unknown/expired id returns `False`.
  - d) `Gate` takes a `PermissionResolver` protocol (`async def decide(pending) -> Decision | None`). Branch 1 ships `NeverConfirm` (deny after timeout) and `AutoDeny`; the HTTP/UI resolver arrives in branch 2 — this is what makes branch 1 shippable on its own.
  - e) Every decision (allow, confirm→approved/denied/timeout) produces exactly one audit row, and a denied tool never reaches `registry.dispatch` (proved with a dispatch spy).
  - f) `Gate.aclose()` resolves every waiter as `denied` with `decision="cancelled"` and publishes `permission.resolved` for each, so shutdown cannot leave a task parked for 90 s.
- how: CREATE `core/allice_core/control/gate.py` — `Decision` literal (`allow|confirm|deny`), `PendingRequest` dataclass (`requestId, taskId, tool, summary, capabilities, irreversible, expiresAt`), `policy_for`, `Gate` with a plain `dict[str, PendingRequest]` (loop-only; document that it is not thread-safe because only the event loop touches it) and `dict[str, asyncio.Future[bool]]`, `asyncio.wait_for(asyncio.shield(fut))` handled so a timeout does not destroy the future a late POST would resolve. Publish through the injected bus using the names added in 2.1 — import them from `ipc.events` so the strings exist in one place.

### 1.6. Branch-1 gates  [~]  owner: tester
- accept:
  - a) `cd core && uv run ruff check .` → clean; `uv run mypy .` → clean (strict, including `tests/control/` with its `__init__.py`).
  - b) `cd core && uv run pytest -q` → 0 failed; the 518-passed / 7-deselected baseline (GR-012) grows only by the new tests; no deselection changes yet.
  - c) `pnpm biome check .` → clean; `pnpm exec tsc --noEmit` → clean; `pnpm test` → 0 failed, the 369-test / 23-file baseline (GR-012) grows only by the Permissions-tab cases.
  - d) `cd src-tauri && cargo test` → 68 passed and `git status --porcelain src-tauri/` is empty (branch 1 touches no Rust).
  - e) The four new files exist with their acceptance tests named in the report (`test_registry_gate.py`, `test_audit.py`, `test_settings.py`), and a manual check: open Settings → Permissions, toggle Vision grounding, quit, reopen — the switch is still on and `%APPDATA%\Allice\settings.json` contains `"grounding": true`.
- how: run the commands above from the named directories. Record the exact counts, not the baseline numbers. Do not tick (e) without pasting the settings.json excerpt into the worklog.

### 1.7. GR-009 image-capability verdict (live, one real request)  [x]  owner: tester
- accept:
  - a) `cd core && uv run pytest -q -m live tests/control/test_image_capability.py -s` prints exactly one verdict line `IMAGE_SUPPORTED=<true|false>` and, on true, the model's answer to the digit question.
  - b) The test builds a 64×64 PNG with stdlib only (`zlib` + `struct` + `zlib.crc32`), drawing the digit **7** from a 5×7 bitmap scaled ×8 on white, and sends `[PROMPT, BinaryImage(data=png, media_type="image/png")]` to a model built by `build_model(ModelResolver().resolve("vision", load_settings()))` — the same factory grounding will use.
  - c) Verdict rules are explicit: the run is `true` only when the reply names the digit 7; it is `false` when the gateway answers 400/422/415 with an image-related message; any other outcome (a guess that names a different digit, a refusal, a timeout) is `unknown` and the test FAILS with `IMAGE_SUPPORTED=unknown` plus the raw reply, so the ambiguity cannot be recorded as a pass.
  - d) The test skips (not fails) when `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` is unset, and it is deselected by the default `addopts`.
  - e) The transcript is pasted into `.aiw/worklogs/allice-computer-control.md`, and the verdict is carried into the branch-4 gate: `true` → grounding ships as designed; `false`/`unknown` → branch 4 is BLOCKED, `permissions.grounding` stays visible-but-inert with the honest reason from (b), and branches 3 and 5 ship UIA/SendInput-only.
- how: CREATE `core/tests/control/test_image_capability.py` with `pytest.mark.live` and a module-level `pytest.mark.skipif(not has_subscription_key(), reason=...)`. Send through `pydantic_ai`'s `BinaryImage` (`pydantic_ai.messages`) as verified above; do NOT touch `agent.py`'s text-only `to_model_messages`. Register the `live` marker and extend `addopts` in THIS node — branch 1 must ship with a collectible, deselected live test (`-ra -m "not gpu and not embedding and not live"`), because a marker that only exists in a later branch makes `-m live` a collection error. A registered-but-unused marker is harmless; 3.1 then adds `notepad` only.

## 2. Confirmation channel end-to-end (Python pending/decision + Rust confirm window + chat mirror)  [x]  owner: builder
### 2.1. Python: pending requests, decision route, SSE names, shutdown  [x]  owner: builder
- accept:
  - a) `GET /control/pending` answers 200 `{available, detail, requests:[...]}` oldest-first; with `computerControl` off it answers `available:false` + detail and an empty list (never a 4xx).
  - b) `POST /control/requests/{request_id}` with `{"decision":"approve"|"deny"}` resolves a waiting `Gate.request` and answers 200 `{requestId, decision, resolved:true}`; a second POST answers 409; an unknown id answers 404; a malformed body answers 422.
  - c) `permission.request` is published with `{requestId, taskId, tool, summary, capabilities, expiresAt}` and `permission.resolved` with `{requestId, taskId, decision}` where decision ∈ `approved|denied|timeout|cancelled`; both names are exported constants in `ipc/events.py` and listed in `EVENT_NAMES` (documentation parity test).
  - d) `create_app` gains `control: ControlService | None = None` (keyword-only, defaulted) and builds a `ControlService` from `settings_provider` when not injected; the service (with its `gate`) is exposed as `app.state.control` — the same idiom as `app.state.memory` at `app.py:729` — and its pending map and every waiter are resolved as `cancelled` in the lifespan's `finally` (`app.py:694-707`); a `GET /control/pending` after shutdown answers `available:false`.
  - e) An ASGI end-to-end test proves the round trip through `app.state.control.gate`: start a `Gate.request` while a fake task awaits it, read the published `permission.request` off the bus (subscribe before starting), POST approve, and the awaiting coroutine returns `True` — the same test asserts the audit row says `approved` and that a second POST answers 409.
  - f) CORS is untouched (`test_cors_answers_the_app_origins_only` still green); every new route is POST or GET.
- how: CREATE `core/allice_core/control/service.py` (`ControlService` with `available`, `detail`, `pending`, `resolve`, `aclose`; no planner yet — branch 3 fills it). MODIFY `core/allice_core/ipc/events.py` — add `PERMISSION_REQUEST`, `PERMISSION_RESOLVED`, `TASK_STARTED`, `TASK_STEP`, `TASK_DONE`, `TASK_ERROR` next to `:75-92` plus TypedDict payloads and `__all__`. MODIFY `core/allice_core/app.py` — import `ControlService`, add the keyword at `:624-632`, build it next to `memory_service` (`:653-662`), cancel in the lifespan `finally` (`:694-707`), and add the decision closures immediately before `return app` (`:1029`) — `GET /control/pending`, `POST /control/requests/{request_id}` and `GET /control/status` (availability only; the task routes arrive in 3.6) — reusing `_memory_unavailable()`-style helpers and `asyncio.to_thread` for any blocking work. CREATE `core/tests/control/test_control_api.py`.

### 2.2. Rust: the `confirm` window (on demand, always on top, focused)  [x]  owner: builder
- accept:
  - a) `windows.rs` exposes `CONFIRM_LABEL = "confirm"`, `CONFIRM_ENTRY = "confirm.html"`, `CONFIRM_SIZE = (560.0, 320.0)`, `CONFIRM_PENDING: AtomicBool`, `open_confirm_window(&AppHandle) -> tauri::Result<()>` (single-flight + worker thread, copied from `open_settings_window` at `:209-240`) and `#[tauri::command] pub async fn show_confirm(app: AppHandle) -> Result<(), String>`.
  - b) The window is built with `.title("Confirm action")`, `.inner_size(..)`, `.min_inner_size(420, 260)`, `.resizable(false)`, `.always_on_top(true)`, `.center()`, `.focused(true)`, `.decorations(true)`; a second request focuses the existing window instead of creating a second one (pure function + source test).
  - c) `show_confirm` is registered in `generate_handler!` (`main.rs:61-71`) — asserted by a source-reading test, because an unregistered command fails only at runtime.
  - d) `src-tauri/capabilities/confirm.json` exists with `"windows": ["confirm"]` and permissions `["core:default","core:window:allow-close"]`; `default.json` is byte-identical.
  - e) `cd src-tauri && cargo test` green (68 + N), `cargo fmt --check` and `cargo clippy -- -D warnings` clean; the tray's order test still passes untouched.
- how: MODIFY `src-tauri/src/windows.rs` — constants near `:26-42`, functions after `open_settings_window` (`:240`), COPY the worker-thread pattern verbatim (including `SETTINGS_PENDING`-style double-checking and the `eprintln!` failure path). MODIFY `src-tauri/src/main.rs` — add `windows::show_confirm,` to the handler list. CREATE `src-tauri/capabilities/confirm.json` — MIRROR `overlay.json`'s shape. Do NOT touch `tray.rs`: the tray keeps its seven items (R-004/R-009 record the deviation from "tray confirmation", approved by the user on 2026-10-27).

### 2.3. Frontend: the decision page  [x]  owner: builder
- accept:
  - a) `confirm.html` at the repo root boots `src/pages/confirm/main.ts`; `vite.config.ts` gains `confirm: resolve(import.meta.dirname, "confirm.html")` so `pnpm build` emits `dist/confirm.html` (asserted by a build run, not a claim).
  - b) `confirmApi.ts` mirrors `memoryApi.ts`: `get_sidecar_port` → `GET /control/pending` → `POST /control/requests/{id}`, injectable `discoverPort`/`fetch`, never throws, returns `{ok:false, detail}` on any failure.
  - c) `confirm.ts` renders, for the oldest pending request: the tool, the human summary, the capabilities as chips, the task id, and Approve / Deny buttons (Deny focused by default). With no pending request it renders "Nothing to confirm" and closes after 1.5 s.
  - d) Clicking Approve POSTs `{"decision":"approve"}`, then polls `GET /control/pending` every 1000 ms; the page closes via `getCurrentWindow().close()` when its requestId is gone (resolved, expired or cancelled). Deny does the same with `"deny"`.
  - e) A POST failure leaves the buttons enabled and renders the sidecar's detail; the page never closes on a failed POST.
  - f) `pnpm exec tsc --noEmit` + `pnpm biome check .` + `pnpm test` green, with happy-dom tests for: renders the summary, approves, denies, closes when the id disappears, and shows the "nothing to confirm" state.
- how: CREATE `confirm.html` (MIRROR `settings.html`'s shape with `#confirm-root`), `src/pages/confirm/{main.ts,confirm.ts,confirmApi.ts,confirm.css}`. MIRROR `src/pages/settings/memoryApi.ts` for the client and `src/pages/settings/shell.ts`'s DOM-helper idiom (`h`) instead of introducing a framework. MODIFY `vite.config.ts` in `build.rolldownOptions.input` next to `:29-33`. Add the page's vitest file next to it (`confirm.test.ts`), using `// @vitest-environment happy-dom` and a stubbed `window.__TAURI_INTERNALS__`.

### 2.4. Chat side: task panel slot, six event names in all three places, no silent drops  [x]  owner: builder
- accept:
  - a) `ChatEventPayloads` (`api.ts:84-93`) and `CHAT_EVENT_NAMES` (`:98-108`) gain `task.started`, `task.step`, `task.done`, `task.error`, `permission.request`, `permission.resolved`; `decodePayload` (`:599-646`) gains explicit early branches ABOVE the `turnId` guard at `:616` that validate `taskId` (task.*) / `requestId` (permission.*) and the enum-ish fields, returning null on a malformed payload.
  - b) A vitest decodes one real SSE frame per new name through `createBackendClient` with an injected `fetch` and asserts the handler fired — i.e. the allow-list, the decoder and the guard are all proven together (a name that is listed but not decoded, or decoded after the guard, fails this test).
  - c) `chat.ts`'s `mountChat` inserts `<section id="task-panel" class="task-panel" hidden>` between the header and the message list (`:574-575`), and the mount still returns the list (`:578`) so `ChatBackend`/callers are unchanged.
  - d) `taskPanel.ts` renders: a collapsed header with the task text and step count; one row per `task.step` (`index · tool · target · status`); a **read-only** pending-permission row ("Waiting for confirmation — answer in the confirmation window") with a Review button that re-invokes `show_confirm`; a terminal state on `task.done`/`task.error`. Unknown taskIds are ignored. The panel deliberately does NOT post a decision: there is exactly one decision surface (the confirm window), so no second sidecar client exists in the chat page.
  - e) `attachBackend` (`:476-507`) subscribes to all six names and returns their unsubscribers; `permission.request` calls `invoke("show_confirm")` (dynamic import, like the other Tauri calls in `chat.ts`) and a failed invoke is logged, never thrown; the Review button does the same.
  - f) The panel shows only `summary`/`target` strings produced by `redact.task_summary` — never raw args (`test_audit.py` asserts the panel-safe string is what the panel receives).
  - g) `pnpm biome check .`, `pnpm exec tsc --noEmit`, `pnpm test` green; the existing chat DOM tests (`chat.test.ts`, `chat.backend.test.ts`, `chat.focus.test.ts`) pass unmodified.
- how: MODIFY `src/shared/api.ts` in the three places named in (a). CREATE `src/pages/chat/taskPanel.ts` — export `TASK_PANEL_ID`, `renderTaskEvent(root, name, payload)`, `attachTaskPanel(root, backend)`; MIRROR the element helpers in `chat.ts:97-140` and the `#NOTICE_ID` lookup idiom at `:458-467` rather than exporting new internals. MODIFY `src/pages/chat/chat.ts` — panel element in `mountChat` (`:574-575`) and six listeners in `attachBackend` (`:478-500`). MODIFY `src/pages/chat/chat.css` for the panel (collapsed by default, `max-height` + scroll).

### 2.5. Branch-2 gates  [x]  owner: tester
- accept:
  - a) `cd core && uv run ruff check . && uv run mypy .` → clean; `uv run pytest -q` → 0 failed (the round-trip test in 2.1(e) is named in the report).
  - b) `pnpm biome check . && pnpm exec tsc --noEmit && pnpm test` → clean, 0 failed.
  - c) `cd src-tauri && cargo test` → 68 + N passed; `cargo fmt --check` and `cargo clippy -- -D warnings` clean.
  - d) Manual: `pnpm tauri build` (or `pnpm build`) emits `dist/confirm.html`; the capability file is picked up (a build without it fails on `allow-close`).
  - e) Manual, honest note: the window's *live* appearance is first exercised in branch 3 (it needs a real gated action). Until then the channel is proven by the ASGI round trip (2.1e), the page's vitest and the Rust unit tests — state that split in the worklog instead of claiming a visual proof.
- how: run the gates; record counts and the `dist/` listing. Do not claim the window was seen before branch 3.

## 3. Windows primitives and the observed planner–executor  [x]  owner: builder
### 3.1. Dependency viability spike + UIA backend decision + markers + mypy overrides  [x]  owner: builder
- accept:
  - a) `uv add pywinauto pyautogui pyperclip mss` inside `core/` resolves on CPython 3.13; the resolved versions are pinned in `pyproject.toml` in the same change and `uv.lock` changes only for these additions (no existing pin moves — GR-010). `uv tree --invert pywinauto` output is pasted into the report (shows pywin32/comtypes, and whether Pillow arrives via pyscreeze); `[tool.uv] exclude-dependencies` is byte-identical.
  - b) **real import + one real UIA call (the primary path).** `cd core && uv run python -c "from pywinauto import Desktop; ws = Desktop(backend='uia').windows(); print('PYWINAUTO_OK windows=%d' % len(ws)); print('PYWINAUTO_TITLE=%r' % ws[0].window_text())"` prints `PYWINAUTO_OK windows=<n>` with `n >= 1` and a non-empty `PYWINAUTO_TITLE=`. Then a second probe drives one control call against a real app: launch `notepad.exe` via `subprocess.Popen`, resolve it with `Desktop(backend="uia").window(title_re=".*(Notepad|Bloc de notas).*")`, and print `PYWINAUTO_UIA_OK controls=<m>` where `m = len(win.descendants())` and `m >= 3`. Both probes exit 0. Paste both outputs verbatim.
  - c) **fallback on (b) failure — sanctioned, not an escalation (R-013, ESC-7 approved 2026-10-27).** If (b) raises (any `ImportError`/`TypeError`/`AttributeError`/`OSError`/comtypes-OLE error, including a `distutils` import-deprecation on 3.13): do **not** stop and do **not** hand-roll comtypes. Instead `uv add uiautomation` (pinned in `pyproject.toml`; `uv.lock` changes only for this addition), add `uiautomation` and `uiautomation.*` to the mypy override list, and run the **bounded Phase A spike**: one throwaway script at `core/_spike_uia_phase_a.py` (deleted before the node closes, never committed) that must print all three lines below and exit 0:
    ```
    UIA_FALLBACK_ENUM windows=<n>        # n >= 1, from uiautomation.GetRootControl().GetChildren();
                                         #   each entry has a non-empty Name or ClassName and a non-empty BoundingRectangle
    UIA_FALLBACK_INTERACT ok             # SetFocus() on Notepad's editor (Document/Edit control) returned without raising,
                                         #   then SendKeys("hola", waitTime=0.01) sent
    UIA_FALLBACK_READBACK "hola"         # control.GetValuePattern().Value == "hola"
    ```
    If the editor exposes no ValuePattern, the third line may instead be `UIA_FALLBACK_READBACK unsupported title_changed=true`, proven by the Notepad window title gaining its modified marker (`*` / `*Sin título`) after the keystrokes — that is the checkable proof the interaction reached the app. **Phase A passes** iff the enum line shows `windows>=1`, the interact line is `ok`, and the third line proves the text landed by either route; the script's last line is `UIA_FALLBACK_OK`. Paste the whole output plus `uv tree --invert uiautomation` into the node report, and record the verdict as one line `UIA_BACKEND=pywinauto|uiautomation`. `control/uia.py` (3.2) is then implemented against that backend with 3.2's acceptance criteria unchanged (same functions, same observations, same lazy-import and timeout rules); wherever 3.2's prose names `pywinauto` (its `how`, and the `sys.modules` laziness assertion in its (a)), read "the `UIA_BACKEND` chosen here".
  - d) **if Phase A also fails** (any of the three lines absent, `windows==0`, an exception, or a non-zero exit): the node is `[!]` blocked and the branch stops for the user. The report must carry these four artefacts verbatim — no substitution, no summary: (i) `cd core && uv run python -c "import sys; print(sys.version)"`; (ii) the full traceback from (b); (iii) the full `uiautomation` traceback from Phase A; (iv) `uv tree --invert uiautomation`. Only then escalate; a blocked node without those four artefacts is an incomplete report.
  - e) `pyproject.toml` markers gain `notepad: drives the real Notepad through UIA (needs a desktop session; deselected by default)`; `live` (registered by 1.7) is still present and this node asserts BOTH names are registered. `addopts` reaches its final value `-ra -m "not gpu and not embedding and not live and not notepad" --strict-markers`. `uv run pytest -q -m notepad --collect-only` and `uv run pytest -q -m live --collect-only` both collect without a marker error (the second lists 1.7's probe).
  - f) mypy overrides (`:77-98`) gain exactly the packages that were installed — `pywinauto`, `pywinauto.*`, `pyautogui`, `pyautogui.*`, `pyperclip`, `mss`, `mss.*`, plus `uiautomation`, `uiautomation.*` only if (c) ran; `uv run mypy .` clean; `uv run pytest -q` still 0 failed with the same deselected count.
- how: MODIFY `core/pyproject.toml` at `:7-30` (deps), `:77-98` (overrides), `:108-112` (addopts + markers). Run `uv add pywinauto pyautogui pyperclip mss` and, only on failure of (b), `uv add uiautomation` — both write `uv.lock` and both are a capability change, explicitly not the deferred hygiene pass. Run each probe as its own command so a failure is attributable; capture stdout+stderr. Record every spike output verbatim in the node report, and state the `UIA_BACKEND=` decision explicitly before node 3.2 starts — the branch never proceeds on an assumed backend.

### 3.2. UIA layer (serialized, timed out, compact tree)  [~]  owner: builder
- accept:
  - a) `uia_windows()` returns `[{title, pid, class_name, rect}]` for every top-level window; a test asserts Notepad appears after launching it under `-m notepad`, and a non-GPU test asserts the function exists and is lazy (importing `control.uia` must not import pywinauto — proved with `sys.modules`).
  - b) `uia_tree(window, max_lines=200, max_depth=6)` renders ≤200 lines of `ControlType "name" [auto_id] (x,y,w,h)`, truncating values to 80 chars and collapsing anonymous containers; the Notepad tree contains the editor control.
  - c) `uia_set_text` writes into Notepad's editor and `uia_get_text` reads it back (Notepad test); the implementation first tries `set_edit_text` and falls back to `type_keys` when the wrapper rejects it, recording which path was used in the Observation.
  - d) `uia_click(control)` fires a real click (Notepad: open the File menu, assert a menu item is present) — or, if clicking proves flaky under `-m notepad`, the test asserts the resolved control's rect and that `click_input()` returned without raising, and says so.
  - e) Every call goes through ONE `ThreadPoolExecutor(max_workers=1)` with `CoInitialize`/`CoUninitialize` around the work and `UIA_TIMEOUT_SECONDS = 8`; a fake slow call raises `Observation(status="timeout")` and the executor is replaced (unit test with a sleeping fake, no pywinauto).
  - f) A UIA failure produces `Observation(status="error", detail=<redacted>)` and never raises into the planner.
- how: CREATE `core/allice_core/control/uia.py` — lazy `from pywinauto import Desktop` inside `_desktop()`; `_WORKER: ThreadPoolExecutor`; `async def _call(fn, *args, timeout=...)` using `loop.run_in_executor` + `asyncio.wait_for`; tree walking over `element.descendants()` reading `element_info.control_type`, `.name`, `.automation_id`, `.rectangle`. MIRROR `memory/db.py`'s single-connection + lock discipline (one worker, one lock). CREATE `core/tests/control/test_uia_notepad.py` with `pytestmark = pytest.mark.notepad` and a `subprocess.Popen("notepad.exe")` + teardown `terminate()`.

### 3.3. Input layer (SendInput via pyautogui, unicode via clipboard)  [~]  owner: builder
- accept:
  - a) `click_at(x, y, button="left", clicks=1)`, `move_to`, `scroll(amount)`, `hotkey("ctrl","s")`, `type_text(text)` exist and validate arguments (negative coords allowed — multi-monitor, non-int rejected) in a table test with pyautogui monkeypatched.
  - b) `type_text("hola")` on ASCII goes through `pyautogui.write`; `type_text("ñandú")` goes through `pyperclip.copy` + `hotkey("ctrl","v")` — asserted by spies, not by looking at a screen.
  - c) `FAILSAFE` is `True` at import and a simulated `FailSafeException` maps to `Observation(status="aborted", detail="mouse failsafe triggered (cursor in a screen corner)")`; the string is exported as a constant the Permissions tab copy references.
  - d) `input.py` is imported lazily (no pyautogui at `control/__init__` import) and every function is `async` at the tool boundary, with the blocking call in the UIA-style worker or `asyncio.to_thread` for fast primitives.
- how: CREATE `core/allice_core/control/input.py` — module docstring states the failsafe policy and the ASCII/unicode rule; constants `FAILSAFE_ABORT_DETAIL`, `PYAUTOGUI_PAUSE = 0.02`. Do not add `pynput`: it is not needed (SendInput is under pyautogui) and the old plan's mention of it was an alternative, not a requirement.

### 3.4. Screen capture (mss → PNG bytes, monitor-correct)  [x]  owner: builder
- accept:
  - a) `capture(monitor=0)` returns `{png: bytes, width, height, monitor: {left, top, width, height}}`; `png` starts with the PNG signature and decodes with `struct`-level IHDR width/height equal to `width`/`height` (no Pillow needed).
  - b) `monitor=1..n` maps to `mss.monitors[1..n]`; a request for a monitor that does not exist raises `ScreenUnavailable` (a typed error) and the tool returns `available:false` + detail.
  - c) Capture is gated by `permissions.screenCapture` and writes NO file — bytes only (no temp PNGs on disk, which would leak screen content into the data home).
  - d) A 1920×1080 capture returns in <500 ms and its size is logged in the Observation (so the grounding call's payload size is a measured number, not a guess).
- how: CREATE `core/allice_core/control/screen.py` — `import mss` and `from mss.tools import to_png` lazily; `with mss.mss() as sct:` (the context manager closes the device context). MIRROR the "documented units" docstring style of `voice/capture.py` (physical pixels, monitor 0 = union).

### 3.5. Shell layer (allowlisted PowerShell, injection-proof)  [x]  owner: builder
- accept:
  - a) `run(cmdlet, *, timeout=20)` executes only when the first token matches a `ALLOWED_CMDLETS` prefix (`Get-`, `Test-Path`, `Resolve-Path`, `Get-ChildItem`, `Get-Process`, `Get-ItemProperty`) and contains no `;`, `|`, `&`, backtick or `$(`, returning `{stdout, stderr, exitCode, durationMs}`.
  - b) Anything else is dispatched only through `irreversible=True` (always confirm) — proven by a table test over `Remove-Item`, `Stop-Process`, `Set-ItemProperty`, `"Get-Process | Stop-Process"`, `` "Get-Date`; Remove-Item x" ``.
  - c) The command travels as `-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand <base64(utf-16-le)>`; a test asserts the argv contains no user text in cleartext and decodes back to the original.
  - d) A timeout kills the child (`proc.kill()`) and returns `status="timeout"`; stderr is captured and truncated to 2000 chars.
- how: CREATE `core/allice_core/control/shell.py` — `asyncio.create_subprocess_exec` (never `shell=True`), `ALLOWED_CMDLETS: Final[tuple[str, ...]]`, `_encode(command) -> str` (utf-16-le + base64), `SHELL_TIMEOUT_SECONDS = 20`. Note in the docstring that COM automation (Excel/Word) would be a PowerShell script inside the allowlist's `Get-`/`Test-` shape or a new irreversible tool — out of scope here.

### 3.6. Planner: one agent, real tools, step budget, cancel  [x]  owner: builder
- accept:
  - a) `build_agent(routed, registry, gate, service)` returns `Agent[ControlDeps, TaskOutcome]` with `output_type=TaskOutcome`, `deps_type=ControlDeps`, `retries=2`, and one tool registered per `registry.specs()` in order, each with `name=spec.name`, `description=spec.description`, and the wrapped callable preserving the signature (JSON schema asserted for one tool: `{"properties":{"window","control"},...}`).
  - b) Each tool call performs: cancel check → `gate.allow(spec, summary)` → `audit.append` → `registry.dispatch` → `bus.publish("task.step", …)` → returns a compact observation dict (≤500 chars) to the model. A denial returns `{"denied": true, "reason": …}` to the model instead of raising, so the model can re-plan (and the audit records the denial).
  - c) `MAX_TASK_STEPS = 12`: the 13th tool call raises `StepBudgetExceeded`; the task ends with `task.error {detail: "step budget exhausted after 12 steps"}` and the audit's last row says `budget`.
  - d) `POST /control/tasks {"text": "..."}` answers 200 `{taskId, available:true}` and publishes `task.started` before the first model request; with `computerControl` off it answers `{taskId:null, available:false, detail}` and publishes nothing.
  - e) `POST /control/tasks/{task_id}/cancel` sets the event, cancels the asyncio task, publishes `task.done {ok:false}` and answers `{cancelled:true}`; a cancel between two tool calls stops before the next dispatch (proved with a 2-step FunctionModel script and a cancel fired from the first tool).
  - f) `GET /control/status` reports `{available, uia:true|false, grounding:{enabled, available, detail}, planner:{slot:"chat", model:<settings.models.chat>}, stepsInFlight}` with `grounding.enabled` read from settings per request (a switch change applies to the next task, no restart).
  - g) Unit tests use `FunctionModel` only: a 3-step plan completes in order with observations echoed; a model that returns unusable output after `retries` yields `task.error` (never a crash, never a guessed action); a tool raising maps to `status="error"` and the model gets the detail.
  - h) The chat turn is untouched: `agent.py` is not modified, `to_model_messages` stays text-only, and `test_agent_stream.py` passes unmodified.
- how: CREATE `core/allice_core/control/planner.py` — `ControlDeps` dataclass (`task_id, registry, gate, audit, bus, settings, cancel, steps` — `settings` is the zero-arg provider so a switch change applies to the next decision, `steps` is the mutable counter), `TaskOutcome(summary: str, ok: bool)`, `PLANNER_PROMPT` (states: one tool per step, never invent a window title, prefer UIA over coordinates, stop when the goal is met, never repeat a failed step verbatim), `build_agent`, `run_task`. Registration: `agent.tool(_wrap(spec.func), name=spec.name, description=spec.description)` with `functools.wraps` (verified to preserve the schema). MODIFY `control/service.py` — `start_task`/`cancel`/`status`/`in_flight` and the observation policy (`uia_tree` first; if the tree is `None`/`unusable` and `grounding` is enabled, attach `grounding.describe(png)`). MODIFY `core/allice_core/app.py` — three closures (`POST /control/tasks`, `POST /control/tasks/{id}/cancel`, `GET /control/status`) before `return app`, plus the task set in `app.state.pending_tasks` and its cancellation in the lifespan.

### 3.7. Branch-3 gates + the Notepad round trip  [x]  owner: tester
- accept:
  - a) `cd core && uv run ruff check . && uv run mypy .` → clean (strict; the four Windows modules are fully annotated with the override list from 3.1).
  - b) `cd core && uv run pytest -q` → 0 failed, nothing deselected beyond the 7 + the `notepad`/`live` tests (report the exact numbers).
  - c) `cd core && uv run pytest -q -m notepad` → the Notepad test passes on this machine, and the report names which of `set_edit_text`/`type_keys` actually worked and whether the click was a real click or a rect assertion (3.2 d).
  - d) `pnpm biome check . && pnpm exec tsc --noEmit && pnpm test` → clean, 0 failed.
  - e) `cd src-tauri && cargo test` → 68 + N, `cargo fmt --check`, `cargo clippy -- -D warnings` clean.
  - f) Manual: start the app, ask for a 2-step task on Notepad, and confirm the panel shows both steps and `audit.jsonl` has two rows with the task id; state in the report that this is the FIRST live appearance of the confirm window only if a gated action was actually triggered (otherwise leave the note for 5.1).
- how: run the gates; paste the audit excerpt (2 lines) and the panel screenshot path into the worklog. Never mark (c) on a skipped test.

## 4. Vision grounding (vision-slot only, off by default)  [x]  owner: builder
> **Decided and authoritative (R-010, ESC-2/ESC-6 approved 2026-10-27).** The backend is the `vision` slot answering a structured bbox question — no weights, no download, no VRAM, no ONNX. The only gate is node 1.7's verdict: with `IMAGE_SUPPORTED=true` this branch runs as written; with `false` or `unknown` it is BLOCKED on that evidence — no node here runs, branches 3 and 5 ship UIA/SendInput-only, and `permissions.grounding` stays visible-but-inert with the honest detail from 4.1(c). There is no pending question left to answer; a `false` verdict is a measurement, not an escalation.
### 4.1. Grounding service: screenshot → ActionTarget list, one request, no local model  [x]  owner: builder
- accept:
  - a) `describe(png, *, monitor_rect, hint) -> GroundingResult` performs exactly ONE model call on the **vision** slot (`ModelResolver().resolve("vision", settings)`) with `output_type=GroundingResult` and a prompt that asks for `[{label, x, y, w, h}]` in a 0..1000 normalised frame.
  - b) Targets are validated: 0..60 entries, each box non-degenerate after denormalising against `monitor_rect`, labels trimmed to 60 chars, ids assigned 1..n in reading order (top-to-bottom, left-to-right) so the model can say "target 3" and the executor maps it deterministically.
  - c) A rejected image (HTTP 400/415/422) returns `GroundingResult(available=False, detail="the configured vision model rejected the image (<status>)")` and sets `service.grounding_detail` so `/control/status` tells the truth for the rest of the session; a second attempt is not made for that task.
  - d) `permissions.grounding=false` → `describe` is never called (asserted with a spy); the planner's observation policy falls back to `task.error` naming UIA as the blocker.
  - e) No model weights, no ONNX session, no download, no VRAM: a test asserts the module imports nothing beyond `pydantic_ai` (no `mss`, no `onnxruntime`) and that no path under `data_dir()/"models"` is created by a grounding call.
  - f) Cost guard: at most one grounding call per task step, and at most `MAX_GROUNDING_CALLS = 6` per task (covered in 4.2).
- how: CREATE `core/allice_core/control/grounding.py` — `ActionTarget`, `GroundingResult`, `GROUNDING_PROMPT` (explicitly: "return ONLY the interactive elements, one per button/field/menu item; normalise coordinates to a 0..1000 frame"), `describe(...)` using `Agent(model, output_type=GroundingResult).run([GROUNDING_PROMPT + hint, BinaryImage(data=png, media_type="image/png")])` (the exact multimodal form verified for 1.7). Never import onnxruntime here.

### 4.2. Planner observation policy + the gate on grounding  [x]  owner: builder
- accept:
  - a) When a UIA step returns an unusable tree (no text, <3 lines, or `status="error"`), the next observation offered to the model contains `targets:[{id,label,x,y,w,h}]` and the tool set includes `input.click_target(id)` which clicks the target's centre via `input.click_at`.
  - b) `input.click_target` is `destructive=False`, `capabilities={"input.send"}` and still goes through the gate (a click can be irreversible in practice but is not classified as such — documented).
  - c) A task that needs more than `MAX_GROUNDING_CALLS = 6` grounding calls ends with `task.error {detail: "grounding budget exhausted"}` and an audit row `budget`.
  - d) FunctionModel tests cover: UIA usable → no grounding call; UIA unusable + grounding off → `task.error` naming UIA; UIA unusable + grounding on → one grounding call, then a click_target step (asserting the exact physical coordinates passed to the input spy).
  - e) The three gates stay green (`ruff`, `mypy`, `pytest`), and a live run records the grounding request count from `/control/status`.
- how: MODIFY `control/service.py` (observation policy + grounded-call counter) and `control/planner.py` (register `click_target` only when grounding is enabled, so the model cannot call a tool that does not exist). MODIFY `core/tests/control/test_planner.py` with the three cases.

### 4.3. Branch-4 gates  [x]  owner: tester
- accept:
  - a) `cd core && uv run ruff check . && uv run mypy .` → clean; `uv run pytest -q` → 0 failed.
  - b) `cd core && uv run pytest -q -m live` → the image probe is `true` (the precondition for this branch) and, in the same report, `GET /control/status` shows `grounding:{enabled:true, available:true}` during a manual run.
  - c) Manual: `permissions.grounding` on, a target app whose UIA tree is unusable (a custom-drawn window — e.g. a Qt/Skia app if present, otherwise the browser's canvas region), one grounding call, one click on target 1; record the screenshot path, the target list and the click coordinates.
  - d) Branch-4 report states explicitly whether a truly custom-drawn window was available on this machine; if not, criterion 3's "degrades gracefully" half is recorded as `driven programmatically` from the FunctionModel test, not as witnessed.
- how: run the gates and the manual script; paste `/control/status` and the audit rows (`grounding` decision rows) into the worklog.

## 5. Live Phase-4 verification  [x]  owner: tester
### 5.1. Scripted live scenarios (human at the keyboard)  [x]  owner: tester
- accept:
  - a) Scenario 1 — Notepad: "abre el Bloc de notas, escribe 'hola' y guárdalo como hola.txt en el escritorio" completes; the panel shows ≥3 steps; `audit.jsonl` has one row per step; the file exists with the right content (read it back with `Get-Content`).
  - b) Scenario 2 — Explorer: create a folder and rename it through UIA (`uia.act`), with at least one SendInput fallback step visible in the panel (if UIA handles both, record that the fallback was NOT needed rather than inventing a step). **Fifth attempt (GR-031, 2026-10-29) — the pass condition is budget arithmetic, measured rather than assumed:** a call whose tool returned `status:"error"` is now free exactly as `denied` is, so the fourth pass's 2 failed `uia.click` calls (invented `ListItem` names) no longer consume the budget; on that measurement 12 − 2 = 10 charges leaves the rename's `enter` as the 11th of `MAX_TASK_STEPS = 12`, and PASS requires that `enter` to be within the ceiling. Explorer's real cost must be **RE-MEASURED** from this run's `audit.jsonl` — the ~14-action estimate and the fourth pass's 12 charges are historical — and if the measured plan does not fit, the only lever is (g)'s ceiling rule: no workaround and no second mechanism.
  - c) Scenario 3 — destructive deny: ask Allice to delete a prepared throwaway file; the **confirm window appears focused and on top**, Deny is clicked, the file still exists (`Test-Path` true), the panel shows the denial, and the audit row says `decision=denied`.
  - d) Scenario 4 — approve: the same task, Approve; the file is gone and the audit says `approved`.
  - e) Scenario 5 — timeout: a request left unanswered for 90 s resolves as deny (`decision=timeout`) with no action taken.
  - f) The confirm window is created once and reused: a second request focuses the existing window (the taskbar shows one "Confirm action" window, not two), and `Get-Process Allice | Select-Object -ExpandProperty MainWindowTitle` still reports a single main window.
  - g) Scenario 7 - multi-app (added 2026-10-28 under GR-021): ONE natural-language task that touches at least 3 applications before it finishes (e.g. Notepad + Explorer + Calculator), UIA-first, every step visible in the panel and in `audit.jsonl`. This is the clause criterion 1 has never exercised: every prior live pass stayed inside one or two apps. PASS requires the task to reach `task.done {ok:true}` with at least 3 distinct application processes or windows touched; if it stops early, record which app it reached and quote the stopping tool call. **Fifth attempt (GR-031, 2026-10-29) — same rule, re-measured:** GR-024 measured 1 of this scenario's 12 charges as a failed `uia.click` on the zero-area `Desktop` item, so freeing `status:"error"` calls buys that charge back but still leaves `app.launch("calculadora")` as the 13th action — one short — and this scenario's real cost must therefore be **RE-MEASURED** in this run rather than assumed. Only if (b) still exceeds the ceiling may `MAX_TASK_STEPS` rise, to the smallest value that fits the measured plan with **one action of headroom, capped at 20**, and the new value is recorded in the ruling (R-014).
  - **Fifth attempt (GR-031, 2026-10-29):** if (b) or (g) still fails, both criteria are recorded OPEN and SP-6 closes for good.
- how: script the scenarios in the worklog before running (the exact prompt text, the prepared file path, the expected audit rows). Read `%APPDATA%\Allice\audit.jsonl` with `Get-Content -Tail 40`. Label each result `witnessed` / `driven programmatically` / `not run`, as SP-3's node 6.2 does.

### 5.2. Criteria roll-up, honest gaps, and the CORS/paths invariants  [x]  owner: tester
- accept:
  - a) All six success criteria are ticked or explicitly left open with the reason; the mapping table (criterion → proof) is in the worklog.
  - b) The mixed-DPI clause is reported as **not verifiable on this machine** (no display with a non-100% scale factor — SP-4 R-008), with the coordinate mapping proven by unit tests instead; the plan's older "test on this machine's mixed-DPI setup" claim is recorded as withdrawn.
  - c) `core/tests/test_paths.py::test_paths_py_is_the_only_allice_path_computation` passes (audit.py uses `paths.data_dir()`), and `test_cors_answers_the_app_origins_only` passes (all five routes are GET/POST).
  - d) Final gates: `cd core && uv run ruff check . && uv run mypy . && uv run pytest -q`; `pnpm biome check . && pnpm exec tsc --noEmit && pnpm test`; `cd src-tauri && cargo test && cargo fmt --check && cargo clippy -- -D warnings`. Every count is recorded.
  - e) The audit file is reviewed for leaks: no subscription key value, no environment dump, no file contents — the cmdlet command text stays (accountability) but everything `redact_args` masks is masked. One grep for the key's first 8 characters in `audit.jsonl` returns nothing.
- how: assemble the report from the five scenarios; grep the audit file (`Select-String -Path "$env:APPDATA\Allice\audit.jsonl" -Pattern "<key prefix>"`) and paste the empty result.

### 5.3. Application launcher (allowlisted, no arbitrary command line)  [x]  owner: builder
- accept:
  - a) `launch(name)` resolves `name` only against a closed alias table `LAUNCHABLE: Final[Mapping[str, str]]` (executable basenames, not paths): `notepad`/`bloc de notas` -> `notepad.exe`, `explorer`/`explorador` -> `explorer.exe`, `calculator`/`calculadora` -> `calc.exe`, `paint`/`paint` -> `mspaint.exe`. Lookup is case- and whitespace-insensitive; anything else is refused.
  - b) No model-supplied string can reach process creation except as an alias key: a table test proves `"cmd /c calc"`, `"powershell -enc ..."`, `"C:\\Windows\\System32\\cmd.exe"`, `"..\\evil.exe"`, `"notepad.exe /x"` and an empty string are all `Observation(status="error")` with zero spawns (spy on the spawn seam), and the detail lists the allowed aliases.
  - c) `ToolSpec(name="app.launch", capabilities={"proc.run"}, destructive=False, irreversible=False)`; the gate refuses it when `permissions.computerControl` is off (existing policy, `proc.run` has no separate switch) and both a decision row and an outcome row are audited.
  - d) Launching an application whose process is already running does not start a second copy: the Observation reports `status="ok"`, the existing window title and `pid`, with detail naming that it was already running (proven with a fake session listing, so no real second Notepad is needed in the unit test).
  - e) `cd core && uv run ruff check . && uv run mypy . && uv run pytest -q` green; no new dependency (`os.startfile`/`subprocess.Popen` only), and the module imports nothing heavy at `control/__init__` time.
- how: CREATE `core/allice_core/control/apps.py` — `LAUNCHABLE: Final[Mapping[str, str]]`, `async def launch(name) -> Observation`, `_spawn()` seam (the single place `Popen`/`startfile` is called, so tests can spy and no other code path can spawn). Register it in the same place `input`/`shell` tools are registered for the planner (node 3.6's declaration list) with `functools.wraps` as the others. Spanish aliases exist because the user's prompts are Spanish and the model must not have to translate an application name to an executable.

### 5.4. Chat task affordance: type a task, run it as a control task  [x]  owner: builder
- accept:
  - a) The chat composer gains a task affordance (an explicit secondary send action, not an invisible mode) that POSTs the typed text to `/control/tasks` and, when the answer is `available:false`, shows the returned `detail` verbatim in the panel instead of a generic error.
  - b) The affordance adds **no new SSE event name**: `task.started`/`task.step`/`task.done`/`task.error` still render through the existing panel from node 2.4, and a test proves a task started this way shows its steps.
  - c) It is disabled with a visible reason when `/control/status.available` is false, and the state is re-read per composer open (a permissions switch change applies without a reload).
  - d) A chat message and a task are distinguishable before and after sending: `Enter` still sends chat, `Ctrl+Enter` sends as a task, and the panel labels which one a row belongs to.
  - e) `pnpm biome check . && pnpm exec tsc --noEmit && pnpm test` green (+N tests); no Rust change.
- how: MODIFY the chat composer component and its tests only (plus the existing `control` API client helper if a typed wrapper is missing). Reuse the panel from 2.4; do not add a second panel and do not touch `agent.py`'s streaming contract.
## Implementation Blueprint

### Data Models
```python
# core/allice_core/control/registry.py
Capability: TypeAlias = Literal[
    "uia.read", "uia.act", "input.send", "screen.capture",
    "shell.run", "fs.read", "fs.write", "fs.delete", "proc.run",
]

@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    capabilities: frozenset[Capability]
    callable: Callable[..., object]
    irreversible: bool = False   # delete / kill / registry: ALWAYS confirm (criterion 2)
    destructive: bool = False    # overwrite / send / close: confirm by default

@dataclass(frozen=True, slots=True)
class Observation:
    status: Literal["ok", "denied", "timeout", "aborted", "error", "unavailable"]
    summary: str            # panel-safe, <=160 chars, produced by redact.task_summary
    detail: str = ""
    data: Mapping[str, object] = field(default_factory=dict)
    tree_unusable: bool = False
```

```python
# core/allice_core/control/gate.py
Decision: TypeAlias = Literal["allow", "confirm", "deny"]

class PermissionResolver(Protocol):
    async def decide(self, pending: PendingRequest) -> Decision | None: ...  # None = let it time out

@dataclass(frozen=True, slots=True)
class PendingRequest:
    requestId: str          # uuid4().hex
    taskId: str
    tool: str
    summary: str
    capabilities: tuple[str, ...]
    irreversible: bool
    createdAt: float
    expiresAt: float

def policy_for(spec: ToolSpec, settings: Settings) -> Decision:
    # ORDER MATTERS: off-switches first, then irreversibility, then the toggle.
    if not settings.permissions.computer_control:
        return "deny"
    if "screen.capture" in spec.capabilities and not settings.permissions.screen_capture:
        return "deny"
    if spec.irreversible:
        return "confirm"                     # cannot be switched off (criterion 2)
    if spec.destructive and settings.permissions.destructive_always_confirm:
        return "confirm"
    return "allow"
```

```python
# core/allice_core/ipc/events.py — the six new names (payload shapes are TypedDicts like the rest)
TASK_STARTED         = "task.started"          # {taskId, text}
TASK_STEP            = "task.step"             # {taskId, index, tool, target, status, detail?}
TASK_DONE            = "task.done"             # {taskId, ok, steps}
TASK_ERROR           = "task.error"            # {taskId, detail}
PERMISSION_REQUEST   = "permission.request"    # {requestId, taskId, tool, summary, capabilities, expiresAt}
PERMISSION_RESOLVED  = "permission.resolved"   # {requestId, taskId, decision}
```

### Pseudocode (with CRITICAL details)
```python
# 1) gate.request — insert BEFORE publish, shield the future, deny on timeout
async def request(self, spec: ToolSpec, *, task_id: str, summary: str) -> bool:
    pending = PendingRequest(
        requestId=uuid.uuid4().hex, taskId=task_id, tool=spec.name, summary=summary,
        capabilities=tuple(sorted(spec.capabilities)), irreversible=spec.irreversible,
        createdAt=time.time(), expiresAt=time.time() + CONFIRM_TIMEOUT_SECONDS,
    )
    fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    self._pending[pending.requestId] = pending      # CRITICAL: before the event, so a UI that
    self._waiters[pending.requestId] = fut          # fetches on receipt cannot miss it
    await self._bus.publish(PERMISSION_REQUEST, asdict(pending))
    try:
        approved = await asyncio.wait_for(asyncio.shield(fut), CONFIRM_TIMEOUT_SECONDS)
        decision = "approved" if approved else "denied"
    except TimeoutError:
        decision = "timeout"
    finally:
        self._pending.pop(pending.requestId, None)
        self._waiters.pop(pending.requestId, None)
    self._audit.append(decision_row(pending, decision))   # exactly one row per request
    await self._bus.publish(PERMISSION_RESOLVED,
                            {"requestId": pending.requestId, "taskId": task_id, "decision": decision})
    return decision == "approved"
```

```python
# 2) planner.build_agent — one Agent, one tool per spec, verified registration form
def build_agent(routed: RoutedModel, registry: Registry, gate: Gate, bus: EventBus) -> Agent[ControlDeps, TaskOutcome]:
    agent: Agent[ControlDeps, TaskOutcome] = Agent(
        routed.model, deps_type=ControlDeps, output_type=TaskOutcome,
        instructions=PLANNER_PROMPT, retries=2,
    )
    for spec in registry.specs():
        agent.tool(_instrument(spec, gate, bus), name=spec.name, description=spec.description)
    return agent

def _instrument(spec: ToolSpec, gate: Gate, bus: EventBus) -> Callable[..., Awaitable[str]]:
    # functools.wraps keeps the signature (and therefore the JSON schema) — verified in 2.61:
    # schema {properties:{window,control}, required:[window,control]} with RunContext excluded.
    @functools.wraps(spec.callable)
    def wrapper(ctx: RunContext[ControlDeps], *args: object, **kwargs: object) -> Awaitable[str]:
        return _run_tool(ctx, spec, gate, bus, args, kwargs)
    return wrapper

async def _run_tool(ctx, spec, gate, bus, args, kwargs) -> str:
    deps = ctx.deps
    if deps.cancel.is_set():            # check BEFORE anything observable happens
        raise TaskCancelled
    if deps.steps >= MAX_TASK_STEPS:
        raise StepBudgetExceeded(MAX_TASK_STEPS)
    decision = policy_for(spec, deps.settings())
    if decision == "deny":
        return json.dumps({"denied": True, "reason": "this capability is switched off in Settings"})
    if decision == "confirm" and not await gate.request(spec, task_id=deps.task_id,
                                                        summary=task_summary(spec, args, kwargs)):
        return json.dumps({"denied": True, "reason": "the user denied this action"})
    deps.steps += 1
    started = time.perf_counter()
    observation = await deps.registry.dispatch(spec, *args, **kwargs)
    deps.audit.append(...)              # decision + outcome + durationMs, args redacted
    await bus.publish(TASK_STEP, {...}) # panel row; never the raw args
    return json.dumps(observation.compact(), ensure_ascii=False)[:500]
```

```python
# 3) routes — closures, POST for mutations, "degrade as data"
@app.post("/control/tasks", tags=["control"])
async def control_task(request: ControlTaskRequest) -> ControlTaskAccepted:
    if control is None or not control.available:
        return ControlTaskAccepted(taskId=None, available=False, detail=control_detail())
    task_id = uuid.uuid4().hex
    task = asyncio.create_task(control.run(task_id, request.text), name=f"control-task-{task_id}")
    control_tasks.add(task)
    task.add_done_callback(control_tasks.discard)
    return ControlTaskAccepted(taskId=task_id, available=True, detail=None)

@app.post("/control/requests/{request_id}", tags=["control"])
async def control_decide(request_id: str, request: ControlDecisionRequest) -> ControlDecisionResponse:
    resolved = control is not None and control.resolve(request_id, request.decision)
    if control is None or not control.available:
        raise HTTPException(status_code=409, detail="computer control is disabled in this process")
    if resolved:
        return ControlDecisionResponse(requestId=request_id, decision=request.decision, resolved=True)
    raise HTTPException(status_code=409, detail="this request was already decided or has expired")
```

```ts
// 4) api.ts — the decoder branch that must sit ABOVE the turnId guard (api.ts:616)
if (name === "task.started") {
  return typeof value.taskId === "string" && value.taskId.length > 0 && typeof value.text === "string"
    ? { taskId: value.taskId, text: value.text } : null;
}
if (name === "permission.request") {
  return typeof value.requestId === "string" && typeof value.taskId === "string" &&
    typeof value.tool === "string" && typeof value.summary === "string"
    ? { requestId: value.requestId, taskId: value.taskId, tool: value.tool,
        summary: value.summary, capabilities: Array.isArray(value.capabilities)
          ? value.capabilities.filter((c): c is string => typeof c === "string") : [],
        expiresAt: typeof value.expiresAt === "number" ? value.expiresAt : 0 }
    : null;
}
// ...task.step / task.done / task.error / permission.resolved the same way, then the existing guard.
```

```ts
// 5) confirm page — resolve, then poll for someone else's answer
async function decide(id: string, decision: "approve" | "deny"): Promise<void> {
  const posted = await postDecision(id, decision);       // never throws
  if (!posted.ok) { renderProblem(posted.detail); return; }
  for (;;) {
    await sleep(1000);
    const pending = await loadPending();                 // never throws
    if (!pending.ok || !pending.requests.some((r) => r.requestId === id)) {
      await getCurrentWindow().close();                  // needs core:window:allow-close
      return;
    }
  }
}
```

```python
# 6) the GR-009 image probe — a digit the model cannot guess, a PNG built with stdlib only
SEVEN = ("11111", "00001", "00010", "00100", "00100", "00100", "00100")  # 5x7, scaled x8

def png_of_digit(rows: tuple[str, ...], scale: int = 8, pad: int = 12) -> bytes:
    # white 64x64 RGB, digit in black; zlib.compress over filter-0 scanlines; CRC32 per chunk.
    ...

def test_the_vision_slot_accepts_an_image_part() -> None:   # @pytest.mark.live
    model = build_model(ModelResolver().resolve("vision", load_settings())).model
    agent = Agent(model, output_type=str)
    prompt = "This image contains one large black digit on white. Reply with the digit only."
    try:
        result = agent.run_sync([prompt, BinaryImage(data=png_of_digit(SEVEN), media_type="image/png")])
    except Exception as exc:
        if _is_image_rejection(exc):
            print("IMAGE_SUPPORTED=false"); return
        raise
    answer = result.output.strip()
    print(f"IMAGE_SUPPORTED={'true' if answer == '7' else 'unknown'}")
    assert answer == "7", f"the model did not read the digit; verdict is unknown: {answer!r}"
```

## Validation Loop
All commands run from the directory named. Baselines are the pre-change values measured on this tree (2026-10-27): core `518 passed / 7 deselected`, vitest `369 tests / 23 files`, cargo `68 passed`.

```bash
# L1 — syntax, style, types (every branch)
cd core && uv run ruff check .            # baseline: clean
cd core && uv run mypy .                  # baseline: clean, strict (allice_core + tests)
pnpm biome check .                        # baseline: clean
pnpm exec tsc --noEmit                    # baseline: clean (script alias: pnpm typecheck)

# L2 — unit / integration (no network, no model download, no desktop automation)
cd core && uv run pytest -q               # baseline: 518 passed, 7 deselected, 0 failed
pnpm test                                 # baseline: 369 tests / 23 files, 0 failed (vitest run)
pnpm build                                # typecheck + vite build; must emit dist/confirm.html (branch 2+)
cd src-tauri && cargo test                # baseline: 68 passed
cd src-tauri && cargo fmt --check && cargo clippy -- -D warnings   # SP-1 criterion 6; no config file, defaults

# L3 — opt-in, needs this machine's desktop session (branch 3+)
cd core && uv run pytest -q -m notepad    # real Notepad over UIA; the only "-m" that runs (last -m wins)

# L3 — opt-in, needs the subscription key and sends ONE real image request (node 1.7, branch 4)
cd core && uv run pytest -q -m live tests/control/test_image_capability.py -s

# L3 (manual) — live Phase-4 scenarios, branch 5
#   1) Notepad write+save   2) Explorer folder+rename   3) delete -> Deny -> file intact
#   4) delete -> Approve    5) leave the dialog 90 s -> timeout -> nothing happened
#   then: Get-Content "$env:APPDATA\Allice\audit.jsonl" -Tail 40
```

**What each level can and cannot prove.**
- L1/L2 prove everything about the gate, audit, registry, planner loop, panel rendering and the confirm page — with fake tools and `FunctionModel`. No real window, no real key.
- L2 cannot prove UIA behaviour, the failsafe corner, real coordinates, or that the confirm window appears on top. Those are L3 and are marked as such in each node.
- `-m live` is the ONLY place a real image is sent. If it prints `unknown`, the branch-4 gate fails on purpose rather than shipping a guess.

## Anti-Patterns
- ❌ No vendor computer-use APIs as the executor (approved decision 2): UIA-first homegrown loop is the path; a pluggable `ExecutorBackend` stub is the only acceptable groundwork.
- ❌ Don't create `control/api.py` — routes are closures inside `create_app`; a router module would never register.
- ❌ Don't put the confirmation answer on the event bus — it is fan-out only (`bus.py:55-72`). POST is the channel.
- ❌ Don't append/remove tray menu items at runtime for a confirmation; the menu is built once (`tray.rs:84-146`) and its order is pinned by a test.
- ❌ Don't add `tauri-plugin-notification` (or any plugin) for this feature — the chosen channel needs no dependency (R-004).
- ❌ Don't add a settings key to only one side of the mirror; `normaliseSettings` drops it on the next save.
- ❌ Don't add a `control` settings section just to name a planner model; that needs `SETTINGS_SECTIONS`, a migration story and a tab (R-006).
- ❌ Don't reuse `ChatAgent.run_turn` for tasks or give it tools — it hardcodes the chat slot and its wire contract is pinned by tests (`agent.py:202-220`).
- ❌ Don't send an image through `agent.py`'s `to_model_messages`; text-only by design. The probe uses `BinaryImage` directly.
- ❌ Don't call pywinauto/pyautogui from the event loop, and don't fan UIA work across threads (COM init + deadlocks). One worker, one lock, bounded waits.
- ❌ Don't pretend a hung UIA call was cancelled — the thread cannot be killed; report `timeout` and replace the worker.
- ❌ Don't spool screenshots to disk — bytes only; a temp PNG in the data home is a privacy leak.
- ❌ Don't log raw args in the panel; `redact.task_summary` is the only string the panel may render.
- ❌ Don't write `"Allice"` anywhere but `paths.py` — `test_paths.py:112-122` fails the build.
- ❌ Don't add `pynput`; it is unnecessary (SendInput is under pyautogui) and was only ever an alternative.
- ❌ Don't touch `[tool.uv] exclude-dependencies` or bump any existing pin — GR-010 defers hygiene; only new capability deps land here.
- ❌ Don't run the grounding path on the `utility` or `chat` slot — it is the `vision` slot or nothing (`resolver.resolve("vision")`).
- ❌ Don't ship a grounding path that downloads weights in this sub-plan; that backend was rejected by the user on 2026-10-27 (R-010) — do not re-open it silently.
- ❌ Don't mark a node `[x]` on a skipped test or a "should work".

## Assumptions
- Windows 10/11 with a desktop session where this app runs; Notepad and Explorer are present (they are).
- `pywinauto` imports and enumerates windows on CPython 3.13 on this machine — **unverified**, and gated by node 3.1(b). The user has sanctioned the fallback (R-013): if the import/drive fails, the branch continues through a bounded Phase A spike of `uiautomation` (enumeration + one control interaction) instead of stopping; only if Phase A also fails does the node block and escalate, with the four artefacts named in 3.1(d). Raw comtypes/UIA is never hand-rolled.
- `mimo-v2.6-flash` (the vision slot, GR-009) may reject image parts; node 1.7 settles it and both outcomes are designed for.
- The chat window's WebView keeps running while hidden to the tray (it is hidden, never destroyed — `main.rs:112-124`), so it can receive `permission.request` and invoke `show_confirm`.
- A 90 s confirmation window is long enough for a person to read a summary and click; it is a constant, changeable in one place.
- The reference machine has no display with a non-100% scale factor (SP-4 R-008), so mixed-DPI is unit-tested only.
- `pyautogui`'s failsafe corner is reachable on this machine (multi-monitor; the corner is a real screen corner).

## Risks
- **pywinauto on CPython 3.13 (highest).** Its last release predates 3.13; a `distutils`/`comtypes` import failure would take the whole UIA layer with it. Mitigation (approved 2026-10-27, R-013): node 3.1 first proves a real import plus one control call; on failure the branch proceeds through a bounded Phase A `uiautomation` spike (window enumeration + one Notepad interaction, both checkable in 3.1(c)) and implements 3.2 against that backend. Only a second failure blocks the node, and then with the four artefacts 3.1(d) requires. Residual: the fallback changes the library under 3.2, not its acceptance criteria — the tree/click/timeout behaviour still has to be proven on the real app.
- **UIA reliability per app.** Modern Notepad, Chromium and custom-drawn UI differ; the layered fallback (tree → coordinates → optional grounding) is the design, but each app is a new measurement. Mitigation: `-m notepad` proves one real app; branch 5 records which apps worked and which needed the fallback.
- **An image-blind vision model (GR-009).** If 1.7 says `false`, criterion 4's opt-in path is inert and the product ships UIA/SendInput-only. That is an honest outcome, not a failure — but it removes the escape hatch for custom-drawn apps.
- **A hung/mis-clicked GUI session.** A wrong click in a real app can do damage before the audit notices. Mitigations: confirm-first for irreversible/destructive, failsafe corner, an explicit cancel, and `MAX_TASK_STEPS`. Residual: a mis-click on a *non-destructive* control (e.g. "Send") is possible — that is the `destructive` class and defaults to confirm.
- **Window-creation deadlock.** Creating the confirm window from an invoke must follow the worker-thread pattern; a naive `build()` inside the command's dispatch deadlocks the app (the known-issue note `windows.rs:209-216` documents it).
- **One decision surface, two notifications.** The chat panel announces a pending request but does not answer it; the confirm window is the only place a decision is made, so there is one client, one POST and no first-writer-wins race between two UIs. The page still polls `GET /control/pending` so it closes itself on a timeout or a shutdown cancellation.
- **Audit growth.** One row per step, unbounded by design (like `messages`). ~500 B/step is ~500 KB per 1 000 tasks — acceptable; retention is SP-8's.

## Implementation Notes
- **Branch order is load-bearing.** 1 (contract + gate skeleton, unit-green) → 2 (the channel a human can answer) → 3 (the primitives and the loop) → 4 (grounding, conditional) → 5 (live). No branch reads a symbol introduced by a later branch: branch 2's resolver is wired through the protocol branch 1 defined; branch 3's tools go through branch 1's registry and branch 2's channel; branch 4 is opt-in and off by default.
- **Branch 1 is valuable alone:** Settings → Permissions becomes a real tab, `permissions.grounding` exists in both mirrors, the registry/gate/audit are unit-proven, and nothing about Windows automation is claimed.
- **The confirm channel is a window, not the tray** (R-004). `tray.rs` is deliberately untouched, so its order test and its seven items stay as shipped.
- **`MAX_TASK_STEPS = 12`, `CONFIRM_TIMEOUT_SECONDS = 90`, `UIA_TIMEOUT_SECONDS = 8`, `MAX_GROUNDING_CALLS = 6`** live as module constants with a comment naming the node that justified them. The old draft's 15 steps / 30 s were lowered/raised on reasoning, not measurement — record any change after branch 5.
- **`destructive` vs `irreversible`** is the mechanism that keeps `destructiveAlwaysConfirm` a real switch while criterion 2's hard cases stay unconditional (R-005).
- **`taskId` is not `turnId`.** The chat contract is untouched; the panel keys on `taskId` and the decoder's early branches exist because `decodePayload` would otherwise drop every task event (`api.ts:616`).
- **Grounding is a model call, not a model file** (R-007): it uses the same slot the image probe tests, costs one request per observation, and has no VRAM footprint — which is why criterion 4's VRAM language was withdrawn rather than quietly satisfied.
- **What a later sub-plan may want to reuse:** `control/audit.py` and `control/gate.py` are generic (SP-7's skills should route through the same gate rather than inventing a second confirmation path); `control/screen.py` is the only screenshot implementation and SP-7's webcam work must not duplicate it.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:22] Sub-plan created — by: planner — basis: options-report.md §2a + approved decision 2 (hybrid stack, OmniParser fallback, SendInput layer) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:22] Ruling: audit log is JSONL at %APPDATA%\Allice\audit.jsonl (append-only, local) rather than a SQLite table — keeps the memory DB schema stable for its own sub-plan; revisit if querying becomes a need — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-27 19:10] **SP-6 refreshed against the tree as it exists today; the Why's architecture and the criteria's intent stand, the body was rewritten.** A 2026-10-27 survey (every file cited in `## Context & References` was read, not remembered) found the 2026-10-23 draft wrong on eight load-bearing points: (i) there is no `APIRouter` — routes are closures inside `create_app` (`app.py:624-1032`), so `control/api.py` is replaced by five closures + an injectable `control` collaborator mirroring `memory`; (ii) CORS admits only `GET/POST/OPTIONS` (`app.py:720`, pinned by `test_app_ipc.py:227-255`), so cancel and decisions are POSTs; (iii) `permissions` has four fields and **no `grounding`** (`settings.ts:149-155`), and Python's `Settings` has **no `permissions` model at all** (`config.py:220-232`, `extra="ignore"`), so the field is added in both mirrors before any gate code (node 1.1); (iv) the bus has no request→reply, no ack and no correlation id (`bus.py:55-72`), so "await bus reply" was unimplementable as written — a POST resolves the wait (node 2.1); (v) the tray menu is built once and only check marks mutate (`tray.rs:84-146`, order pinned `:234-262`), and there is no notification plugin, dependency or capability anywhere — so "tray confirm" is a window (R-004, ESC-1); (vi) `run_turn` builds a tools-less Agent and hardcodes the chat slot (`agent.py:202-220`), so the planner is a second Agent, built on `@agent.tool` + `RunContext` (R-006); (vii) `-m notepad` errors today because only `gpu`/`embedding` are registered under `--strict-markers` (`pyproject.toml:100-112`); (viii) `pywinauto`/`pyautogui`/`pyperclip`/`mss` are absent from `core/pyproject.toml`, and `exclude-dependencies = ["onnxruntime"]` is a guard to preserve, not to copy around. Text rewritten: `What` (+ a settings-ownership table), `Context & References`, `Task Tree` (5 branches/14 leaves → 5 branches/24 nodes), `Implementation Blueprint`, `Validation Loop`, `Anti-Patterns`, `Assumptions`, `Risks`, `Implementation Notes`, `CONFIDENCE`. Criteria 2 and 4 carry visible corrections; `Why` carries one (tray → confirm window). R-001/R-002 are byte-identical. — by: planner — basis: 2026-10-27 survey of app.py, agent.py, bus.py, events.py, config.py, paths.py, resolver.py, opencode.py, pyproject.toml, conftest.py, test_app_ipc.py, test_paths.py, settings.ts, api.ts, chat.ts, shell.ts, session.ts, tray.rs, windows.rs, main.rs, triggers.rs, capabilities/*, Cargo.toml, package.json, vite.config.ts; live probes of pydantic-ai 2.61 in `core/.venv` (tool registration, RunContext exclusion, FunctionModel loop, `BinaryImage`, per-run `output_type`); Context7 for pywinauto (`set_text` = `set_edit_text` alias), mss (`to_png`, monitor indexing); GR-002, GR-003, GR-009, GR-010, GR-012 · supersedes: SP-6's 2026-10-23 body (nodes, blueprint, references, validation) — not its Why's architecture nor R-001/R-002 · approved-by: n/a (draft, orchestrator-owned index)
- R-004 [2026-10-27 19:10] **The confirmation channel is a dedicated always-on-top `confirm` window plus a read-only row in the chat task panel — not the tray, no new plugin.** Reasons, all from the tree: the tray menu is built once and its order is pinned by a source test (`tray.rs:84-146`, `:234-262`), so an approve/deny pair would have to be appended/removed at runtime; there is no notification plugin in `Cargo.toml`/`package.json` and no `notification:*` permission in `capabilities/default.json`, so option (a) costs a dependency and a capability; the bus cannot carry the answer (`bus.py:55-72`), so the answer must be HTTP either way. Design end to end: the sidecar inserts the request in its pending map **before** publishing `permission.request`; the chat page (alive while hidden to tray — `main.rs:112-124`) invokes `show_confirm`; Rust creates/focuses the window on a worker thread (the `open_settings_window` pattern, `windows.rs:209-240`) with `always_on_top(true).focused(true)`; the page fetches `GET /control/pending`, POSTs `POST /control/requests/{id}`, and polls every 1 s so it also closes itself when the request timed out or was cancelled at shutdown. New surface: one window label, one capability file (`core:default` + `core:window:allow-close`, verified present in `gen/schemas/desktop-schema.json:1430`), one vite entry, one command. Rejected: (a) notification plugin (new dependency + capability + still needs a UI to act in), (d) dynamic tray items (fights the build-once design and its order test), (c) only-in-chat (invisible when the chat window is hidden — precisely when a background task asks). Deviation from approved decision 2's word "tray" is recorded here and escalated as ESC-1 rather than decided silently. — by: planner — basis: tray.rs:84-146/175-208/234-262; windows.rs:209-240/415-435; main.rs:61-71/112-124; capabilities/default.json; Cargo.toml; package.json; api.ts:300-308/599-646; app.py:624-632/679-707 · supersedes: the "tray confirm" transport written in the 2026-10-23 draft (nodes 1.2/5.3 and the Why) · approved-by: n/a — escalated (ESC-1)
- R-005 [2026-10-27 19:10] **Gate semantics: `irreversible` always confirms; `destructive` confirms by default; `destructiveAlwaysConfirm` is a real switch.** Two flags per tool (`registry.ToolSpec.irreversible`, `.destructive`) because the shipped settings section already has `permissions.destructiveAlwaysConfirm` with default `true` (`settings.ts:154`, `:225`, `config` mirror added by node 1.1) — an unconditional rule for every destructive action would make that switch decorative, which this project has already ruled against (SP-4 R-008's "no control that does nothing"). Classification: `fs.delete`, `proc.run` kill paths and registry writes are `irreversible`; file overwrite, message send and window close are `destructive`. `CONFIRM_TIMEOUT_SECONDS = 90` (was 30 in the draft) because a person has to read a summary; a timeout is a deny and is audited as `timeout`. Success Criterion 2 was corrected visibly to match, and criterion 4's VRAM/OmniParser language was withdrawn because the shipped grounding backend is a vision-slot call with no local model (R-007). Every decision — allow, approved, denied, timeout, cancelled — writes exactly one audit row, and a denied tool never reaches dispatch (proved with a spy). Audit path is `paths.data_dir() / "audit.jsonl"` (R-002 stands on format), because `test_paths.py:112-122` fails any module that spells `"Allice"` itself. Redaction rule: the panel only ever renders `redact.task_summary` (≤160 chars, no absolute paths, no masked-key values); the audit keeps redacted args (`password|token|key|secret|subscription` masked, strings ≤200 chars). — by: planner — basis: settings.ts:149-155/221-226/388-393; config.py:220-232; test_paths.py:112-122; app.py:891-903 (degrade-as-data); SP-4 R-008 · supersedes: the draft's "ALWAYS require tray confirmation" wording and its 30 s timeout (criteria 2/4 corrected in place) · approved-by: n/a — criteria corrections flagged for the orchestrator
- R-006 [2026-10-27 19:10] **The planner is one observed tool-calling PydanticAI agent on the `chat` slot; no `control` settings section.** `run_turn` cannot be reused (`agent.py:218-220`: no tools, no output_type; `:202`: chat slot hardcoded; `:139-147`: text-only transport), so `control/planner.py` builds its own `Agent[ControlDeps, TaskOutcome]` with `output_type`, `deps_type`, `retries=2`, and one tool per `registry.specs()` registered as `agent.tool(functools.wraps(fn)(wrapper), name=…, description=…)`. Every claim about that API was verified by running it in `core/.venv` (pydantic-ai 2.61.0) on 2026-10-27: `@agent.tool` injects `RunContext[Deps]` and excludes it from the schema; `@agent.tool_plain` **rejects** a RunContext parameter; dynamic registration with `functools.wraps` produced `{properties:{window,control}, required:[window,control]}`; a `FunctionModel` two-request tool loop completed offline; `agent.run(..., output_type=…)` exists. Rejected: (a) a text-JSON plan parsed by hand (no validation retries, a second parser, and it can only plan blind — GUI work needs observations); (b) `requires_approval=True` on tools (it defers approval into pydantic-ai's pause/resume, while our gate must also run outside the agent and must write the audit row); (c) a new `control` section for `plannerModel`/`maxSteps` (it would need `SETTINGS_SECTIONS`, a Python mirror, a tab and a migration story for one knob — the five edit points are listed in `## What`'s settings table; ESC-4). Fallback when the model emits unusable output: pydantic-ai's validation retries run twice, then the task fails with `task.error` and **no action is taken** — never a guessed step. Budgets: `MAX_TASK_STEPS = 12` enforced in the tool wrapper (raises `StepBudgetExceeded`), cancel checked before every dispatch. — by: planner — basis: live pydantic-ai 2.61 probes (2026-10-27) + agent.py:100/139-147/180-263 + config.py:51-58 + resolver.py:30-68 + GR-009 · supersedes: the draft's `control.plannerModel` settings field and its "plan then execute" Agent sketch · approved-by: n/a — no settings section is added (scope reduction; ESC-4)
- R-007 [2026-10-27 19:10] **Grounding is the `vision` slot answering a structured bbox question, not an OmniParser ONNX service.** The approved architecture's "OmniParser V2-style, only when UIA fails, only when enabled" is preserved in behaviour; the *backend* changes because (1) a resident or lazily-loaded ONNX detector needs multi-GB HF weights, a download UX, a licence note and a VRAM budget, none of which is verifiable here, and (2) the image-capability question (GR-009) has to be settled for the vision slot anyway, so the same call is the cheapest correct backend. Consequence, stated rather than hidden: Success Criterion 4's "loads on demand / VRAM <3.5 GB" is **withdrawn** and replaced by "no local model at all, one vision request per unusable-UIA observation, off by default"; the old "keeps OmniParser resident 24/7" anti-pattern becomes "never add weights to this sub-plan". Gate: node 1.7 must report `IMAGE_SUPPORTED=true` before branch 4 starts; `false` or `unknown` blocks the branch, leaves `permissions.grounding` visible-but-inert with the honest reason, and branches 3/5 ship UIA/SendInput-only. Runtime honesty: a gateway that rejects the image sets `grounding.available=false` + detail for the session and the planner stops asking. Escalated as ESC-2 — if the user requires the ONNX detector, branch 4 is replaced (weights download under `data_dir()/"models"/"omniparser"`, preprocessing dependency, VRAM node, licence note) and criterion 4 is restored with real numbers. — by: planner — basis: config.py:51-58 (vision slot = mimo-v2.6-flash); catalog.ts:78-82 / catalog.py:85-89 (`modality:"text"`, capability unasserted); GR-009 (2026-10-27 11:55: "must settle it with a real image request"); verified `BinaryImage` support in pydantic-ai 2.61; pyproject.toml:52-53 (`exclude-dependencies` guard) · supersedes: Success Criterion 4's OmniParser/VRAM wording (corrected in place) · approved-by: n/a — escalated (ESC-2)
- R-008 [2026-10-27 19:10] **Branch order and conditionality for an execute-one-branch-then-stop workflow.** Five branches, each independently shippable: (1) contract + gate skeleton + audit + the GR-009 probe (offline gates; value: a real Permissions tab and a unit-proven gate); (2) the confirmation channel (Python pending/decision + Rust window + confirm page + chat panel plumbing); (3) the Windows primitives and the observed planner–executor; (4) grounding — `OPEN (escalated)`, blocked on ESC-2 and on 1.7 = `true`; (5) the live Phase-4 scenarios. Nothing in branch N reads a symbol introduced by branch N+1: branch 2's resolver satisfies the protocol branch 1 defined, branch 3's tools go through branch 1's registry and branch 2's channel, branch 4 is additive and off by default. Branch 1 deliberately contains the only live, non-gated command (1.7, `-m live`); 1.7 registers the `live` marker and its `addopts` exclusion so the test is collectible from the branch that creates it, and 3.1 adds `notepad`. Dependency changes (`pywinauto`, `pyautogui`, `pyperclip`, `mss`) land in the node that needs them (3.1) and are a capability change, explicitly not GR-010's hygiene pass; `exclude-dependencies = ["onnxruntime"]` and every existing pin are untouched. — by: planner — basis: GR-010 (hygiene deferred, feature deps allowed); GR-012 (branch-by-branch execution with a stop before commit); pyproject.toml:7-30/52-53/100-112 · supersedes: the draft's branch order (which put the tray confirm in branch 1 and grounding after the loop with no gate) · approved-by: n/a
- R-009 [2026-10-27 19:40] **The confirmation channel is settled: the dedicated always-on-top `confirm` window plus the read-only chat task-panel row is the accepted design.** The user approved ESC-1 on 2026-10-27, so R-004's transport stands as written and the deviation from approved decision 2's word "tray" is authorised by the user rather than left hanging. Reasons unchanged and re-checked in the tree: the tray menu is built once and only check marks mutate at runtime (`tray.rs:84-146`), with its item order pinned by a source-reading test (`:234-262`); there is no notification plugin or capability anywhere (`Cargo.toml`, `package.json`, `capabilities/default.json`); and the bus is fan-out only with no reply channel or correlation id (`bus.py:55-72`), so the decision is an HTTP POST whatever the surface is. Consequence for execution: branch 2 (nodes 2.1–2.4) and scenarios 5.1(c)/(f) are authoritative — no node waits for a further answer, `tray.rs` stays untouched with its seven items, no dependency is added, and the chat panel stays read-only so exactly one decision surface (and one sidecar client) exists. — by: planner — basis: user approval 2026-10-27 (ESC-1) + tray.rs:84-146/234-262 + Cargo.toml + package.json + capabilities/default.json + bus.py:55-72 · supersedes: none (closes ESC-1; R-004's design stands) · approved-by: user
- R-010 [2026-10-27 19:40] **Grounding backend and Success Criteria 3/4 are approved as designed: one structured bbox call on the `vision` slot, no local model, branch 4 authoritative.** The user approved ESC-2 and ESC-6 on 2026-10-27. Criterion 4 keeps the reworded form — "vision grounding is OFF by default, runs only when `permissions.grounding` is on, costs exactly one vision-slot request per unusable-UIA observation, and loads no local model at all (no weights, no VRAM, no download)" — and the OmniParser/VRAM wording stays withdrawn with no restoration path in this sub-plan; there is no OmniParser weight set, no download step and no VRAM measurement to schedule. Criterion 3 stands unchanged: UIA inspection works on standard apps and degrades to the vision fallback when it is enabled, or to a clean `task.error` naming UIA when it is off, always with a recorded reason. Branch 4's heading and note lose the `OPEN (escalated)` marker: the branch is authoritative and its only condition is node 1.7's `IMAGE_SUPPORTED` verdict, so `true` runs it as written and `false`/`unknown` blocks it on that evidence with `permissions.grounding` shipped visible-but-inert and 4.1(c)'s honest detail. A blocked branch is a measurement recorded in the worklog, not a question waiting on the user. — by: planner — basis: user approval 2026-10-27 (ESC-2 + ESC-6) + config.py:51-58 (vision slot = mimo-v2.6-flash) + GR-009 (2026-10-27 11:55) + pyproject.toml:52-53 (`exclude-dependencies` guard) · supersedes: R-007's escalated status only (its backend decision stands verbatim) · approved-by: user
- R-011 [2026-10-27 19:40] **Success Criterion 2's split is approved as written: `irreversible` always confirms, `destructive` confirms by default through `permissions.destructiveAlwaysConfirm`.** The user approved ESC-5 on 2026-10-27, so R-005's two-flag semantics are the accepted wording rather than a proposal: delete / process kill / registry write are `irreversible` and cannot be switched off; file overwrite, message send and window close are `destructive` and honour the switch; non-destructive actions run when `permissions.computerControl` is on. `destructiveAlwaysConfirm` therefore stays a meaningful control (default `true` at `settings.ts:154`, `:225`) instead of becoming decorative, which is the specific failure this split avoids. No text changes beyond the approval reference; `policy_for`'s ordering (off-switches → irreversibility → toggle) is unchanged and remains table-tested in 1.5(a). — by: planner — basis: user approval 2026-10-27 (ESC-5) + settings.ts:149-155/221-226 + R-005 · supersedes: none · approved-by: user
- R-012 [2026-10-27 19:40] **Two planner-side decisions are recorded as decided, not open: pyautogui's failsafe stays ON, and the planner uses the `chat` slot with `MAX_TASK_STEPS` as a module constant — no `control` settings section.** The user approved ESC-3 and ESC-4 on 2026-10-27. (1) `pyautogui.FAILSAFE` remains `True` at import — it is the emergency stop, mapped to `Observation(status="aborted")` with the exported `FAILSAFE_ABORT_DETAIL` string that the Permissions tab copy quotes (node 3.3 c); no configuration disables it. (2) The planner is one PydanticAI agent on the `chat` slot through the injected `ModelProvider` (R-006), the step budget is the constant `MAX_TASK_STEPS = 12`, and there is no `control.plannerModel`/`control.maxSteps`: adding one would need five edits plus a tab branch (`settings.ts:177-185`, `:188-196`, `:201-231`, `:349-404`, `config.py:220-232`) for a single knob. Consequence: the settings-ownership table's note is final, `GET /control/status` reports `planner:{slot:"chat", model:<settings.models.chat>}` as the truth (node 3.6 f), and a future model picker for tasks is a new user request, not a pending item. — by: planner — basis: user approval 2026-10-27 (ESC-3 + ESC-4) + settings.ts:177-185/188-196/201-231/349-404 + config.py:220-232 + node 3.3's failsafe policy · supersedes: none (closes ESC-3/ESC-4; R-006's planner decision stands) · approved-by: user
- R-013 [2026-10-27 19:40] **`pywinauto` gets one sanctioned fallback: a bounded `uiautomation` Phase A spike, and only a second failure blocks the branch.** The user approved ESC-7 on 2026-10-27. Node 3.1 now carries the full decision tree in one node (same id, same branch, branch 3 unchanged in shape): (a) install `pywinauto` with the rest of the capability set and pin it; (b) prove a **real** import plus one real UIA call — `Desktop(backend='uia').windows()` with `n >= 1` **and** `descendants() >= 3` on a live Notepad, both printed as `PYWINAUTO_OK`/`PYWINAUTO_UIA_OK`; (c) on any failure of (b), `uv add uiautomation`, add its mypy override, and run the throwaway `core/_spike_uia_phase_a.py` (never committed) which must print `UIA_FALLBACK_ENUM windows=<n>=1...`, `UIA_FALLBACK_INTERACT ok` (SetFocus on Notepad's editor + `SendKeys("hola")`) and `UIA_FALLBACK_READBACK "hola"` — or `unsupported title_changed=true`, proven by Notepad's modified-title marker when the editor exposes no ValuePattern — ending in `UIA_FALLBACK_OK`; the node records `UIA_BACKEND=pywinauto|uiautomation` and 3.2 implements against it with 3.2's acceptance criteria unchanged. (d) only if Phase A also fails does the node become `[!]`: the report must then carry `sys.version`, the pywinauto traceback, the uiautomation traceback and `uv tree --invert uiautomation` verbatim, and the branch stops for the user. Raw comtypes/UIA remains forbidden as a hand-rolled path. Consequence for the documents: the Assumptions and Risks entries that promised "branch 3 stops and escalates" are rewritten to describe the two-step gate, and nothing about marker registration, mypy overrides or the `exclude-dependencies` guard relaxes. — by: planner — basis: user approval 2026-10-27 (ESC-7) + node 3.1's original hard gate + pyproject.toml:77-98/108-112 · supersedes: none (amends node 3.1's escalation clause and the matching Assumptions/Risks text; no ruling is replaced) · approved-by: user
- R-014 [2026-10-29 13:10] **Node 5.1 is reopened for a fifth and final live attempt, with its scope fixed in advance; criteria 1 and 3's Explorer half are decided by that one run.** Authorisation: GR-031 (user decision 2026-10-29), which reopens SP-6 and defers SP-8 behind it. The scope is GR-024's own measurements rather than a new hypothesis, and it is exhaustive — nothing else may be changed mid-run: (1) **a call whose tool returned `status:"error"` becomes free**, exactly as `denied` already is, because it never ran; the measured justification is the fourth pass's **2 of 12** charges in (b) and **1 of 12** in (g) spent on `uia.click` calls that failed against invented `ListItem` names and the zero-area `Desktop` item, so nothing ran and nothing should have been charged; (2) **Explorer's real cost is RE-MEASURED** in that run rather than assumed from the ~14-action estimate; (3) **only if (b) still exceeds the ceiling** may `MAX_TASK_STEPS` rise — to the smallest value that fits the measured plan with one action of headroom, **capped at 20** (GR-023's already-approved rule, left unspent by GR-024), with the value actually used recorded in the successor ruling; (4) **one attempt at (b) and (g)** — no workarounds, no new mechanism invented mid-run; (5) **if either still fails**, both criteria are recorded OPEN, SP-6 closes for good, and SP-8 proceeds with them as accepted gaps. The arithmetic that makes (1) worth the attempt is GR-024's: (b) 12 − 2 failed = 10 charges puts the rename's `enter` at 11 of 12, while (g) 12 − 1 failed = 11 still leaves `app.launch("calculadora")` as the 13th action and one short — which is why (3) exists. Untouched by this reopen: GR-023's mechanisms (the `MAX_TASK_REFUSALS = 6` refusal ceiling, a refused call being free, zero-area items hidden from the rendered tree with `data["hiddenZeroArea"]` keeping the record), `MAX_TASK_STEPS = 12` and `MAX_TASK_REFUSALS = 6` as module constants (R-012: no `control` settings section), scenarios (a), (c), (d), (e) and (f), nodes 5.2/5.3/5.4, the Success Criteria wording, R-001…R-013, and the `> Status:` line (orchestrator-owned). — by: planner — basis: GR-031 (user decision 2026-10-29) + GR-024's measured fourth-pass results (2026-10-28: (a) PASS; (b) FAIL one charged call short with 2 failed clicks; (g) FAIL at 2 of 3 apps with 1 failed click on the zero-area `Desktop` item) + GR-023's ceiling rule · supersedes: none (GR-031 supersedes GR-024's closure of SP-6 at the set level; this ruling carries that decision into node 5.1 and changes no ruling in this plan) · approved-by: user (2026-10-29)

CONFIDENCE: 8/10 — the five approved resolutions (ESC-1 … ESC-7) removed every open question this plan carried into the tree, and each branch now has one observable gate (branch 4: 1.7's verdict; branch 3: 3.1's `UIA_BACKEND` line, with the sanctioned fallback replacing the old hard stop). The residual two points are measurements, not unknowns: `pywinauto`/`uiautomation` behaviour on CPython 3.13 on this machine (3.1 records it) and whether `mimo-v2.6-flash` accepts an image (1.7 records it, and branch 4 is blocked without a `true`).
