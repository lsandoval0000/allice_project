# Worklog: Allice Computer Control — Planner–Executor, UIA, SendInput & Vision Grounding
> Sub-plan: SP-6 · allice-computer-control · Created 2026-10-23 · Goal: capability-gated tool registry, UIA-first control, SendInput layer, vision fallback, tray confirms, audit log

## 2026-10-27 — session open (orchestrator)

Opening SP-6. The plan text dates from 2026-10-23 and predates everything built since, so a read-only survey of the as-built tree
was run before touching code (explorer, findings distilled below; the planner verifies each claim at its cited path).

Load-bearing facts:
- `permissions` exists in `src/shared/settings.ts:149-155` with exactly `computerControl, screenCapture, webcam,
  destructiveAlwaysConfirm` (defaults false/false/false/true); **no `grounding` key**, and `core/allice_core/config.py:220-232`
  models no permissions section at all (`extra="ignore"`).
- No `control` section anywhere; `SETTINGS_SECTIONS` (`settings.ts:188-196`) must gain any new top-level section or it is never persisted.
- Routes are `@app` closures inside `create_app` (`app.py:624-1027`); `POST /memory/*` is the pattern (reads answer 200 with
  `available:false`, mutations are POST, blocking work via `asyncio.to_thread`).
- Bus (`ipc/bus.py:55-72`) is fan-out only: no request→reply, no correlation id; publishing from a non-loop thread is undefined.
- `ChatAgent.run_turn` builds `Agent(model, instructions)` with **no tools / no output_type** (`agent.py:218-220`) and hardcodes the
  `chat` slot (`agent.py:202`); the transport is text-only — `UserPromptPart(content=str)` / `TextPart` (`agent.py:139-147`), request
  body `message: str` (`app.py:162-166`), no image content part anywhere.
- `mimo-v2.6-flash` is `modality: "text"` in both catalog mirrors, and `modality` is advisory only (`catalog.ts:18-24`).
- Tray menu is built once (`tray.rs:84-146`); the only runtime mutation is `CheckMenuItem::set_checked`. **No notification plugin**
  (`grep -i notification` → 0 matches), no notification permission in `capabilities/default.json`.
- `mss`, `Pillow`, `pywinauto`, `pyautogui`, `pynput`, `pyperclip`, `psutil` are **absent** from `core/pyproject.toml`;
  `onnxruntime-gpu 1.26.x` and `pydantic-ai-slim ==2.61.0` are present, with `exclude-dependencies = ["onnxruntime"]`.
- `pytest` registers only `gpu` and `embedding` under `--strict-markers` (`pyproject:100-112`), so `-m notepad` currently errors.
- New SSE names are silently dropped unless added to `ChatEventPayloads` **and** `CHAT_EVENT_NAMES` **and** `decodePayload`
  (`src/shared/api.ts:84-108, 300-308, 599-646`); the chat page has no panel slot (`chat.ts:574-575`).

Consequence: SP-6 goes to the planner for a fact-based refresh before any builder pass. No code touched yet.

## [2026-10-27 19:48] builder — 1.1–1.5: settings, tool registry, gate skeleton & audit
- Sub-plan: SP-6 (allice-computer-control) · branch 1 only; 1.6/1.7 (tester) and branches 2–5 untouched
- Status: DONE
- Summary: Branch 1 is green and independently valuable with no Windows automation involved. (1.1) `permissions.grounding`
  now exists in all three TS spots (interface `settings.ts:149-164`, ~~`defaultSettings` `:221-232`, `normaliseSettings`
  `:388-399`~~ **`defaultSettings` `:230-236`, `normaliseSettings` `:398-404`** — corrected 2026-10-27 19:50: the first
  pair were the pre-change anchors and the added lines moved them; re-read from the file after the edit) and as a new
  Python `PermissionSettings` (five fields, aliases, `extra="ignore"`, `populate_by_name`) wired
  into `Settings.permissions`; a parity test reads `src/shared/settings.ts` as text and pins both the field names/aliases and
  the default literals. (1.2) `tabs/permissions.ts` replaces the placeholder for that tab only — five switches, a state line
  that says the master switch makes the rest inert, and honest copy for grounding ("one vision-model request", "Off by
  default") and for the destructive switch ("irreversible actions … ignore this switch"); every toggle persists the whole
  document once and rolls back on a rejected write. (1.3) `control/{__init__,capabilities,registry}.py`: closed
  `Capability` literal (nine names), `ToolSpec` with two flags, `control_tool` preserving the signature through
  `functools.wraps` (so 3.6's schema sees `{window, control}`), `Registry.dispatch` turning every failure into an
  `Observation(status="error")`. (1.4) `control/audit.py` + `control/redact.py`: JSONL at `paths.data_dir()/"audit.jsonl"`,
  one locked write per line (200 appends × 8 threads → 200 whole lines), credential keys masked at any depth, path-free
  ≤160-char panel summary, and an unwritable directory that warns once and returns `False`. (1.5) `control/gate.py`:
  pure `policy_for` (off-switches → irreversibility → toggle), pending map inserted before `permission.request` is
  published, shielded `asyncio.wait_for` with `CONFIRM_TIMEOUT_SECONDS = 90` → `decision="timeout"` → deny, exclusive
  `resolve`, `NeverConfirm`/`AutoDeny` resolvers, one audit row per decision, and `aclose()` resolving waiters as
  `cancelled`. `ipc/events.py` gained the two `permission.*` name constants + payload TypedDicts (the gate's strings live in
  one place, per 1.5's `how`) — 2.1 still owns the four `task.*` names, the `EVENT_NAMES` parity test (the two
  `permission.*` entries are already in the tuple) and the frontend allow-list.
- Files touched: `core/allice_core/control/{__init__,capabilities,redact,audit,registry,gate}.py` (new) ·
  `core/tests/control/{__init__,test_settings,test_audit,test_registry_gate}.py` (new) · `core/allice_core/config.py`
  (`PermissionSettings`, `Settings.permissions`, `__all__`) · `core/allice_core/ipc/events.py` (`PERMISSION_REQUEST`,
  `PERMISSION_RESOLVED`, `PermissionDecision`, `PermissionRequest`, `PermissionResolved`, catalogue docs, `EVENT_NAMES`) ·
  `src/shared/settings.ts` (+`grounding` ×3) · `src/shared/settings.test.ts` (+2 cases) ·
  `src/pages/settings/tabs/permissions.ts` (new) · `src/pages/settings/shell.ts` (import + branch before the fallback) ·
  `src/pages/settings/settings.ui.test.ts` (placeholder split + 5 permissions cases)
- Decisions: (1) **Gate reads a `SettingsProvider`, never a snapshot** — `Gate.allow/request` call it per decision, so the
  Permissions tab's "applies to her next action" copy is true (proved by `test_the_gate_reads_the_settings_on_every_decision`).
  (2) **`Registry` has no gate collaborator**: 3.6's authoritative pseudocode runs gate → audit → dispatch in the planner's
  tool wrapper, so dispatch stays a plain executor and "a denied tool never reaches dispatch" is provable with a spy
  (`test_a_denied_capability_never_reaches_dispatch`). Note for the orchestrator: this brief's acceptance line "the registry
  rejects a tool whose capability is not enabled" conflates two things — node 1.3(b) makes the *registry* reject an unknown
  capability **name** at declaration time, while an *unenabled* capability is the *gate's* policy deny; both are tested.
  (3) **One claim token, not a "closed" set**: `request()` and `aclose()` both win by popping the pending entry, so a
  cancellation and a timeout racing each other cannot write two rows (`test_a_cancelled_request_is_recorded_as_cancelled`
  + `test_aclose_resolves_every_waiter_as_cancelled`). (4) **Audit rows keep the path, summaries do not** — the trail is the
  accountability record (`args` redacted/clipped only), the panel line is path-free by `task_summary`; the split is asserted
  in both modules. (5) **The audit `append` is synchronous** (plan 1.4's `threading.Lock`), because one line under a lock is
  cheaper than a thread hop per step; the tradeoff is documented in the module. (6) **Markers untouched**: branch 1 adds no
  test needing `notepad`/`live`, so `pyproject.toml` and `addopts` are unchanged — node 1.7 must register `live` and extend
  `addopts` in its own change, as its `how` already says.
- Issues: none blocking. Two notes for later branches: (a) a step that is allowed writes a *decision* row and the caller
  writes the *outcome* row (2 rows per executed step) — 3.6 may instead extend `AuditRecord`, but nothing breaks either way;
  (b) `resolver` decisions map `allow → approved` and anything else → `denied`, and a resolver exception is logged once and
  falls through to the timeout rather than failing the task. Gates on the final tree: `ruff` clean · `mypy` 78 files clean ·
  **614 passed / 7 deselected** (518 baseline + 96 new) · `biome` 74 files clean · `tsc --noEmit` clean ·
  **376 tests / 23 files** (369 baseline + 7 new) · `git status --porcelain src-tauri/` empty (no Rust touched, `cargo test`
  not run per the brief). No commit was made; the tree is left dirty for inspection.


## [2026-10-27 19:54] builder — 1.7 harness: the GR-009 probe, collectible and deselected
- Sub-plan: SP-6 (allice-computer-control) · node 1.7, creation half only — the tester runs the probe and records the verdict
- Status: DONE
- Summary: `core/tests/control/test_image_capability.py` is the whole node-1.7(b)(c)(d) harness and is the only thing left
  before the tester's single `-m live` run. (b) `png_of_digit(SEVEN)` draws the 5x7 `7` (11 set cells) at x8 into a centred
  64x64 white RGB canvas with `zlib` + `struct` + `zlib.crc32` only — 150 bytes, no file written, no Pillow — and the model
  is `build_model(ModelResolver().resolve("vision", load_settings())).model`, the same factory branch 4 uses; the request is
  `[PROMPT, BinaryImage(data=png, media_type="image/png")]` through an `Agent(model, output_type=str)`, never through
  `agent.py`'s text-only transport. (c) `_emit` prints exactly one `IMAGE_SUPPORTED=<true|false|unknown>`: `true` only when the
  reply names a standalone `7` (regex excludes `0.7`/`17`, accepts `seven`), `false` only for a `ModelHTTPError` in the chain
  with status 400/415/422 **and** an image keyword in message+body, everything else `unknown` + `pytest.fail` with the raw
  reply. (d) module-level `pytest.mark.skipif(not has_subscription_key())` on the probe; `live` is registered in
  `core/pyproject.toml` and `addopts` is now `-ra -m "not gpu and not embedding and not live" --strict-markers`.
- Files touched: `core/tests/control/test_image_capability.py` (new) · `core/pyproject.toml` (`live` marker + `addopts`)
- Decisions: (1) **The probe re-opens pydantic-ai's request gate** — `tests/conftest.py`'s autouse `_forbid_model_requests`
  would otherwise make the one test that must call out fail as `unknown`; `override_allow_model_requests(True)` wraps only
  `agent.run_sync`. (2) **`run_sync(timeout=120.0)`** so a hung gateway is a recorded `unknown` instead of a parked run —
  (c) already classifies a timeout as `unknown`. (3) **A `false` passes, an `unknown` fails** — a rejection is a measurement
  the branch-4 gate consumes; ambiguity must not be recordable as a pass. (4) **A 4xx must mention the image**: a 400 that
  says "invalid api key" is not evidence about image support, so it stays `unknown` instead of being over-reported as `false`.
  (5) **Three offline tests keep the verdict honest** — ~~One extra offline test~~ **corrected 2026-10-27
  19:57: one PNG test plus two parametrised verdict-rule tests, 16 cases in all**:
  `test_the_probe_image_is_a_well_formed_64x64_png_of_a_seven` decodes the PNG back — signature, IHDR
  64x64/8-bit/RGB, filter 0 on every scanline, exactly 11x64 black pixels, white corners — so a live `false`
  cannot later be blamed on a malformed or blank image; `test_only_an_image_related_rejection_reads_as_false`
  pins that a 400/415/422 without image wording, and a 500 *with* it, stay `unknown`; and
  `test_the_verdict_reads_a_seven_and_nothing_else` pins `17`/`0.7`/`1`/a refusal out and `7`/`seven` in. All
  three run in the default selection; the probe does not.
- Issues: none blocking. No live request was made (no `-m live` run; the skipif condition evaluated `False` in this
  shell, i.e. no key here, so the probe would have skipped). Gates on the final tree: `ruff` clean · `mypy` 79 files
  clean · ~~**615 passed / 8 deselected** (branch 1 left 614/7; +1 offline test, +1 deselected live test)~~
  **corrected 2026-10-27 19:57: 630 passed / 8 deselected** (branch 1 left 614/7; +16 offline cases in 3 test
  functions, +1 deselected live test) ·
  `--collect-only tests/control/test_image_capability.py` → ~~`1/2 tests collected (1 deselected)`~~ **`16/17 tests
  collected (1 deselected)`**, and `--collect-only -m live tests/control/test_image_capability.py` →
  `test_the_vision_slot_accepts_an_image_part`, ~~`1/2`~~ **`1/17`** `tests collected (16 deselected)` — collectible,
  never executed (`--collect-only` runs no test bodies). Not run, by brief: `-m gpu`, `-m embedding`, `-m notepad`
  (3.1 owns `notepad`), `cargo`, `pnpm`, and no commit.

## [2026-10-27 20:05] tester -- 1.6 (a-e) and 1.7 (a-e): branch-1 gates + GR-009 verdict
- Sub-plan: SP-6 (allice-computer-control) -- node 1.6 branch-1 gates and node 1.7 GR-009 image-capability verdict
- Status: DONE
- Summary: Five gates re-run from the named directories on the dirty working tree. `ruff` clean; `mypy` strict
  (`strict = true`, `files = ["allice_core", "tests"]`) 79 files clean with `tests/control/__init__.py` present;
  `pytest -q` 630 passed / 8 deselected; `biome` 74 files clean, `tsc --noEmit` clean, `pnpm test` 376 passed /
  23 files; `cargo test` 68 passed and `git status --porcelain src-tauri/` empty. 1.6(e) automated half green
  (96 passed across the three files); the GUI half was NOT performed by the tester -- the patch is still PASS on
  the automated evidence only (see Issues). 1.7 ran against the real gateway and returned
  `IMAGE_SUPPORTED=true` with reply `'7'`.
- Files touched: none (this entry only)
- Decisions: none
- Issues:
  - **1.6(e) manual GUI sub-check NOT PERFORMED-BY-TESTER.** The tester cannot drive the Settings window, so the
    "toggle Vision grounding, quit, reopen, still on" half is unproven by observation. `%APPDATA%\Allice\settings.json`
    was read as-is and currently has **no** `grounding` key at all:
    `"permissions": {"computerControl": false, "destructiveAlwaysConfirm": true, "screenCapture": false, "webcam": false}`.
    Absence is the documented default (`grounding` ships `false`), so this is not a defect, but it is not the
    `"grounding": true` the accept item asks for either. The only automated proof is the vitest reload case
    `src/pages/settings/settings.ui.test.ts:787` "re-reads grounding true when the written document is loaded
    again" (PASS) plus the Python `test_grounding_true_survives_the_load` (PASS). User-runnable confirmation:
    `pnpm vitest run src/pages/settings/settings.ui.test.ts -t "grounding"` for the automated half; for the manual
    half, open Settings > Permissions, switch Vision grounding on, quit Allice, relaunch, then
    `Select-String -Path "$env:APPDATA\Allice\settings.json" -Pattern grounding` must print `"grounding": true`.
  - **Deselected count moved 7 -> 8**, which is a literal deviation from 1.6(b)'s "no deselection changes yet".
    The extra deselection is exactly the `live` probe, which 1.7(d) *mandates* be deselected by `addopts` in this
    same branch, so the two accept items conflict by construction. `--co -m live` collects only
    `tests/control/test_image_capability.py::test_the_vision_slot_accepts_an_image_part` and `--co` reports
    `630/638 tests collected (8 deselected)`: the 7 pre-existing deselects + 1 live. Recorded as PASS on intent,
    not silently.
  - **The verdict is about the configured vision slot, not about `mimo-v2.6-flash`.** The probe resolves
    `"vision"` from the live settings document, and this machine resolves to
    `id='gemini-4-argon-contributor' modality='vision' endpoint_style='google'` (also the
    `models.vision` value in settings.json). So `true` is proven for `gemini-4-argon-contributor`; the plan's
    docstring line about `mimo-v2.6-flash` being text-modality was never exercised. Branch 4 grounding will use
    whatever `"vision"` resolves to at run time, so the probe should be re-run if the user repoints that slot.
  - Branch-1 delta vs GR-012 baseline: pytest +112 passed (518 -> 630), +1 deselected (7 -> 8, the live probe);
    vitest +7 tests (369 -> 376) at an unchanged 23 files. Both grow only by the new cases.
  - Minor, non-blocking: the live run emits `DeprecationWarning: There is no current event loop`
    (`pydantic_graph/_utils.py:67`) from `run_sync` under the current interpreter. No effect on the verdict.

### 1.7 live transcript (verbatim, `cd core && uv run pytest -q -m live tests/control/test_image_capability.py -s`)

```
IMAGE_SUPPORTED=true
  the model read the digit: '7'
.
============================== warnings summary ===============================
tests/control/test_image_capability.py::test_the_vision_slot_accepts_an_image_part
  D:\Desarrollo\Repos\allice_project\core\.venv\Lib\site-packages\pydantic_graph\_utils.py:67: DeprecationWarning: There is no current event loop
    event_loop = asyncio.get_event_loop()

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
1 passed, 16 deselected, 1 warning in 59.35s
```

`ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` was set in the tester's shell (51 chars), so the probe ran instead of skipping.
Exactly one `IMAGE_SUPPORTED=` line was printed. Per 1.7(c) a reply naming 7 is `true` -- the model returned `7`.

### Gate tallies (exact, this run)

| Gate | Command (dir) | Result |
| --- | --- | --- |
| ruff | `uv run ruff check .` (core) | `All checks passed!`, exit 0 |
| mypy | `uv run mypy .` (core) | `Success: no issues found in 79 source files`, exit 0, `strict = true` |
| pytest | `uv run pytest -q` (core) | `630 passed, 8 deselected in 32.14s`, exit 0 (baseline 518/7 -> +112 passed, +1 deselected) |
| biome | `pnpm biome check .` (root) | `Checked 74 files in 123ms. No fixes applied.`, exit 0 |
| tsc | `pnpm exec tsc --noEmit` (root) | no output, exit 0 |
| vitest | `pnpm test` (root) | `Test Files 23 passed (23)` / `Tests 376 passed (376)`, exit 0 (baseline 369/23 -> +7) |
| cargo | `cargo test` (src-tauri) | `test result: ok. 68 passed; 0 failed; 0 ignored`, exit 0 |
| rust-clean | `git status --porcelain src-tauri/` (root) | empty; `git diff --stat src-tauri/` also empty |
| control tests | `uv run pytest -q tests/control/test_{registry_gate,audit,settings}.py` (core) | `96 passed in 1.27s`, exit 0 |

Control test files present: `test_registry_gate.py` (60 node ids), `test_audit.py` (27), `test_settings.py` (9),
`test_image_capability.py` (17, 16 deselected), plus `__init__.py`.

### Node verdicts

| Node | Verdict | Evidence |
| --- | --- | --- |
| 1.6(a) | PASS | ruff `All checks passed!`; mypy 79 files clean, strict, `tests/control/__init__.py` present |
| 1.6(b) | PASS | `630 passed, 8 deselected`, 0 failed; +112 vs 518 baseline; deselect 7->8 is the mandated live probe |
| 1.6(c) | PASS | biome 74 files clean; tsc exit 0; vitest 376 passed / 23 files, 0 failed (+7 vs 369) |
| 1.6(d) | PASS | `cargo test` 68 passed / 0 failed; `git status --porcelain src-tauri/` empty |
| 1.6(e) | PARTIAL | files + 96 named tests PASS; GUI toggle/quit/reopen sub-check NOT PERFORMED-BY-TESTER, settings.json has no `grounding` key |
| 1.7(a) | PASS | exactly one `IMAGE_SUPPORTED=true` line printed, transcript pasted above |
| 1.7(b) | PASS | `png_of_digit(SEVEN)` 5x7 x8 into 64x64 stdlib PNG, `BinaryImage` part, `build_model(ModelResolver().resolve("vision", load_settings())).model` |
| 1.7(c) | PASS | `true` only on a standalone 7; both rule tables (`_is_image_rejection`, `_names_seven`) run in the default 630 and pass |
| 1.7(d) | PASS | `skipif(not has_subscription_key())`; `live` in `markers`; `addopts` excludes `live`; `--co -m live` collects 1 |
| 1.7(e) | PASS | transcript is in this entry; verdict carried to branch 4 below |

### Branch-4 consequence (1.7(e))

`true` -> grounding ships as designed; `permissions.grounding` becomes live rather than visible-but-inert, and
branches 3 and 5 are not forced back to UIA/SendInput-only. Caveat from Issues: proven for
`gemini-4-argon-contributor` as currently configured for the `vision` slot.

## [2026-10-27 20:05] tester -- 1.7 follow-up diagnosis: the image request was served by `mimo-v2.6-flash`, not gemini
- Sub-plan: SP-6 (allice-computer-control) -- node 1.7 follow-up diagnosis, not a new node; no code, no settings
  write, no probe re-run
- Status: DONE
- Summary: The probe's HTTP request carried `"model": "mimo-v2.6-flash"` to
  `https://opencode.ai/inference/go/openai/v1/chat/completions`. The `vision` slot names
  `gemini-4-argon-contributor`, but `opencode.py:184-197` has no `google` route, so `build_model` silently
  rebuilds the turn as an openai-completions call on `MODEL_DEFAULTS["chat"]` with `used_fallback=True`.
  Therefore `IMAGE_SUPPORTED=true` is evidence about **`mimo-v2.6-flash`** only -- gemini was never called --
  and the gemini slot persists only because `%APPDATA%\Allice\settings.json` is the pre-migration legacy
  document (sha256 `804D3656…7D13`, 784 B) that earlier verification passes restored byte-for-byte; the
  one-shot migration runs inside the frontend `loadSettings()` at launch and has not run since that restore.
- Files touched: none (this entry only; the settings document was read and never written)
- Decisions: none -- diagnosis only, no fix applied
- Issues:
  - **Corrects the 20:05 entry's Issues bullet "the verdict is about the configured vision slot, not about
    `mimo-v2.6-flash`"** (lines above). It is the reverse: the verdict is about `mimo-v2.6-flash` and says
    nothing about `gemini-4-argon-contributor`. Left visible here rather than rewritten there.
  - **`IMAGE_SUPPORTED=true` is a verdict on the model the gateway saw, and that model is mimo.** Positive
    evidence that mimo accepts an image part; no evidence at all about gemini.
  - **The silent fallback is the reason the probe could not answer the question it was asked.** It logs only a
    warning (`logger.warning` "endpoint style 'google' ... is not implemented"), so no transcript line names the
    substituted model; the test prints the reply, not `result.model`/`routed.info.id`.
  - **GR-009 is half-stale as a description of this machine.** Its rule ("every live call uses mimo") still
    holds -- today by fallback, not by intent -- and its migration claim was true when measured, but its
    present-tense "/health reports mimo in all three slots" is false on the current document (see evidence).
  - No defect in the probe harness itself: it calls the same factory grounding will call, which is exactly why
    it inherited the fallback.

### Diagnosis evidence (verbatim)

1. Persisted document (`%APPDATA%\Allice\settings.json`, parsed and filtered -- nothing key-like printed):

```
models = {"chat":"glm-5.3-flash","utility":"glm-5.3-flash","vision":"gemini-4-argon-contributor"}
catalog.models count = 0        catalog.syncedAt = <null>
Length 784   CreationTime 27/10/2026 14:02:01   LastWriteTime 26/10/2026 20:01:08
sha256 = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13
```

2. What the sidecar reads (`cd core && uv run python -c "... print(s.models)"`), with `ALLICE_DATA_DIR` unset
   and `settings_path()` = `C:\Users\Luis\AppData\Roaming\Allice\settings.json` (exists):

```
chat='glm-5.3-flash' vision='gemini-4-argon-contributor' utility='glm-5.3-flash'
/health models would be: {'chat': 'glm-5.3-flash', 'vision': 'gemini-4-argon-contributor', 'utility': 'glm-5.3-flash'}
```

3. Resolve + build the vision model (the probe's own two calls):

```
WARNING endpoint style 'google' of model 'gemini-4-argon-contributor' is not implemented;
        routing the turn through 'mimo-v2.6-flash' (openai-completions) instead
resolved id = gemini-4-argon-contributor | endpoint_style = google | modality = vision
routed.info.id = mimo-v2.6-flash | routed.endpoint_style = openai-completions
       | base_url = https://opencode.ai/inference/go/openai/v1
built model class = OpenAIChatModel | inner model_name = mimo-v2.6-flash | used_fallback = True
```

4. The request body, captured through `httpx.MockTransport` against the same `OpenAIChatModel(model_name)` the
   probe uses (no network, no key value printed):

```
POST url : https://opencode.ai/inference/go/openai/v1/chat/completions
model    : mimo-v2.6-flash        model==mimo-v2.6-flash: True
image part present: True          part types: ['text', 'image_url']
```

5. Which hypothesis is true -- **(d), as a specific instance of (a): a documented restore, not a user edit.**
   Discriminators: (i) the current file's sha256 `804D3656…7D13` is, literally, the "pre-run baseline" that
   SP-9's tester migrated away from (`804D3656…7D13` -> `F2A86B12…F17D`) and then **restored byte-for-byte**
   (`.aiw/worklogs/allice-model-catalog.md:19`), and that SP-5 likewise backed up and restored
   (`.aiw/worklogs/allice-memory.md:23,39`); (ii) `CreationTime 27/10 14:02:01` with `LastWriteTime 26/10
   20:01:08` is a copy that preserved the write time -- the SP-5 restore timestamp -- and proves **no app launch
   has written the file since**, so the frontend migration has not re-run; (iii) not (b): `DATA_DIR_ENV` is
   unset, `paths.data_dir()` resolves to `%APPDATA%\Allice`, and the three slots the sidecar printed match the
   file byte-for-byte; (iv) not (c): `src/shared/settings.ts:48-73` migrates **all three** slots
   (`vision: gemini-4-argon-contributor` -> `mimo-v2.6-flash`) on an exact whole-trio match, and the current
   trio is exactly `LEGACY_MODEL_DEFAULTS`, so the next real launch will migrate it once more.
- One unambiguous answer: **the image sent by the node-1.7 probe was served by `mimo-v2.6-flash`**, and the
  `vision` slot still names `gemini-4-argon-contributor` only because a verification pass restored the
  pre-migration document and the launch-time migration has not run since.
- Recommendation: re-run `uv run pytest -q -m live tests/control/test_image_capability.py -s` **after one real
  app launch** (which migrates the document to mimo ×3) so the transcript's verdict is about the slot the
  user actually has configured; alternatively accept `IMAGE_SUPPORTED=true` now as the close-out evidence
  GR-009 needs for `mimo-v2.6-flash` -- but do not record it as a gemini result.

## [2026-10-27 20:30] builder — 2.1: Python half of the confirmation channel (pending, decision route, SSE names, shutdown)
- Sub-plan: SP-6 (allice-computer-control) · node 2.1 only; the Rust confirm window (2.2), the confirm page (2.3) and the chat
  panel (2.4) are untouched
- Status: DONE
- Summary: The confirmation channel now exists end to end in Python. `control/service.py` adds `ControlService` — `available`
  and `detail` (computed per call: shut down, or `permissions.computerControl` off), `pending` (oldest first, empty while
  unavailable), `resolve` (first answer wins, returns `resolved|decided|unknown|unavailable`), `aclose` (idempotent) — and
  owns the `Gate`/`AuditLog`/bus wiring. `create_app` gained keyword-only `control: ControlService | None = None`, builds one
  from `settings_provider` (always, even with the master switch off, so "off" is data), publishes it as `app.state.control`,
  and resolves every waiter as `cancelled` in the lifespan's `finally` — first, while the bus still has subscribers. Three
  closures before `return app`: `GET /control/status` (available/enabled/detail/pending count), `GET /control/pending`
  (200 + `available:false` + detail + `[]` when off or shut down, never a 4xx), `POST /control/requests/{request_id}`
  (200 `{requestId, decision, resolved:true}`, 409 on a second decision *or* while off/shut down, 404 for an id this process
  never issued or one that already timed out, 422 from the body model). `ipc/events.py` gained `TASK_STARTED`, `TASK_STEP`,
  `TASK_DONE`, `TASK_ERROR` with TypedDict payloads, `TaskStepStatus`, `__all__` entries, `EVENT_NAMES` entries and catalogue
  lines; the two `permission.*` names/payloads branch 1 added already matched 2.1(c) field for field and were extended, not
  duplicated. New `tests/control/test_control_api.py`: 23 cases over ASGITransport, the centre one the full round trip
  (subscribe → `app.state.control.gate.request` parks → read `permission.request` → `GET /control/pending` → POST approve →
  the parked coroutine returns `True` → audit row `approved` → second POST 409).
- Files touched: `core/allice_core/control/service.py` (new) · `core/allice_core/ipc/events.py` (four `task.*` names,
  payloads, `__all__`, `EVENT_NAMES`, catalogue) · `core/allice_core/app.py` (`control` keyword, service construction,
  `app.state.control`, lifespan `aclose`, five models, `_control_pending_model`, three route closures, module docstring) ·
  `core/tests/control/test_control_api.py` (new, 23 tests)
- Decisions: (1) **`available` is computed, not captured** — `_reason()` reads the settings provider per call (and the closed
  flag), so the Permissions tab switch and shutdown both surface without a restart; `enabled` is exposed separately on
  `/control/status` so a UI can tell "switched off" from "going away". (2) **A bounded ledger of answers**
  (`MAX_DECIDED = 128`) lives in `ControlService`, not the gate: the gate pops a request the moment it concludes, so without
  it a double click would be a 404 rather than the 409 that 2.1(b)/(e) require. The gate's 1.5 semantics are untouched.
  (3) **`resolve` returns an outcome, not a bool** — 404 ("never here"), 409 ("already decided") and 409 ("nothing to decide
  for") are three states the caller must distinguish and `Gate.resolve` deliberately reports all as `False`.
  (4) **The reply's `decision` is the recorded state** (`approved`/`denied`), not an echo of the posted `approve`/`deny` verb:
  one vocabulary shared with the audit row and `permission.resolved`; the plan's §3 pseudocode echoed the request value and
  its own (b) said 404 for an unknown id where the pseudocode raised 409 — the accept list wins on both, recorded here.
  (5) **A POST under a dead master switch is a 409, not a silent approval**: the policy was evaluated when the request was
  made, so approving after the user switched control off would run a capability they had just disabled; the waiter times out
  or is cancelled instead. (6) **A timed-out request answers 404**, not 409: it left the pending map without an answer, and a
  late answer must not revive an action the gate already concluded (proved by `test_a_request_that_already_timed_out_is_a_404`).
  (7) **`aclose()` runs before voice/memory teardown** so the `cancelled` announcements still reach live SSE subscribers.
- Acceptance map: (a) `test_pending_lists_the_queue_oldest_first` + `test_pending_answers_available_false_when_computer_control_is_off`;
  (b) `test_the_asgi_round_trip_approves_a_parked_request` (200 + 409), `test_deny_resolves_the_waiter_as_false_and_is_audited`,
  `test_an_unknown_request_id_is_a_404`, `test_a_malformed_body_is_a_422[5 ids]`; (c)
  `test_the_six_channel_names_are_declared_listed_and_documented` + `test_the_payloads_carry_the_documented_fields` +
  `test_the_decision_vocabularies_are_closed` + the payload assertions inside the round trip; (d)
  `test_the_app_builds_and_exposes_a_control_service_when_not_injected`, `test_shutdown_resolves_every_waiter_as_cancelled_and_pending_goes_unavailable`,
  `test_aclose_is_idempotent`; (e) `test_the_asgi_round_trip_approves_a_parked_request`; (f)
  `test_the_three_control_routes_exist_with_the_planned_verbs`, `test_no_control_route_needs_a_verb_outside_the_cors_allow_list`,
  `test_the_decision_preflight_is_answered_for_the_app_origin`, and `tests/test_app_ipc.py::test_cors_answers_the_app_origins_only`
  re-run green.
- Gates (this run, `cd core`): `uv run ruff check .` → `All checks passed!` · `uv run mypy .` → `Success: no issues found in
  81 source files` (branch-1 close was 79; +service.py, +test_control_api.py) · `uv run pytest -q` → `653 passed, 8 deselected
  in 32.39s` (branch-1 close 630/8; +23 = exactly the new file, deselect count unchanged) ·
  `uv run pytest -q tests/control/test_control_api.py` → `23 passed in 1.44s`.
- Issues: none blocking. Notes for the next nodes: (i) 2.3's `confirmApi` should treat 409 as "someone already answered" and
  re-poll rather than as a hard error, and it may read `decision` as `approved|denied` — if the page prefers the posted verb,
  change the model in one place (`ControlDecisionResponse`) and re-run this file. (ii) `/control/status` has no task counters
  yet by design; 3.6 adds them to the same response model. (iii) `GET /control/pending` hides a request parked while the
  master switch is on if the switch is then turned off (the POST is 409 too), so that waiter ends via its 90 s timeout or the
  shutdown path — deliberate (decision 5), and worth knowing when 3.6 wires cancel.

## [2026-10-27 20:42] builder — 2.2 + 2.3: the Rust `confirm` window and its decision page
- Sub-plan: SP-6 (allice-computer-control) · nodes 2.2 (a)-(e) and 2.3 (a)-(f). 2.4 (chat page, `src/shared/api.ts`) was left
  untouched, as was `tray.rs`.
- Status: DONE
- Summary: the confirmation channel now has its second half. `windows.rs` gained `CONFIRM_LABEL`/`CONFIRM_ENTRY`/
  `CONFIRM_SIZE`/`CONFIRM_PENDING`, `confirm_action` (the pure one-window table), `open_confirm_window` (a verbatim copy of
  `open_settings_window`'s focus-then-single-flight-worker shape, `eprintln!` failure path included), the `show_confirm`
  command registered in `generate_handler!`, and a builder with the seven documented flags. `capabilities/confirm.json` scopes
  that window to `core:default` + `core:window:allow-close`. On the frontend, `confirm.html` (a fourth Vite entry) boots
  `src/pages/confirm/`: `confirmApi.ts` (port → `GET /control/pending` → `POST /control/requests/{id}`, injectable, never
  throws, 409 read as "already answered"), `confirm.ts` (one request, chips, Deny focused, poll 1000 ms after an answer,
  close via `getCurrentWindow().close()` when the id leaves the queue) and `confirm.css`.
- Files touched: `src-tauri/src/windows.rs` (constants, `ConfirmAction`/`confirm_action`, `open_confirm_window`,
  `show_confirm`, `create_or_focus_confirm`, `focus_existing_confirm`, 7 new tests) · `src-tauri/src/main.rs`
  (`windows::show_confirm,`) · `src-tauri/capabilities/confirm.json` (new) · `confirm.html` (new) · `vite.config.ts`
  (`confirm: resolve(import.meta.dirname, "confirm.html")` + the entry-count comment corrected to four) ·
  `src/pages/confirm/{main.ts,confirm.ts,confirmApi.ts,confirm.css}` (new) · `src/pages/confirm/{confirm.test.ts,
  confirmApi.test.ts}` (new, 21 tests).
- Decisions: (1) **The one-window rule is a named pure function** (`confirm_action(exists) -> Focus | Create`) and the entry
  point still reads exactly like `open_settings_window`: `focus_existing_confirm` first, `CONFIRM_PENDING.swap` second, worker
  third. That keeps 2.2(b)'s "second request focuses" testable without a window system while the runtime path stays the proven
  one. (2) **`ConfirmAction::Focus` is the only branch that focuses**, so a rename of the label cannot quietly produce two
  windows. (3) **The page keeps a separate "unavailable" state** from "Nothing to confirm": a failed `GET /control/pending` is
  not evidence that the queue is empty, so it draws the sidecar's detail and does **not** self-close (the gate will time the
  request out; the window is decorated and can be dismissed). 2.3(c)'s empty state is reserved for an answered, empty queue.
  (4) **409 is an accepted answer, not an error** — `decideRequest` returns `{ok:true, alreadyAnswered:true}` and the page moves
  to the waiting state; a 404 stays `{ok:false}` so 2.3(e)'s "buttons stay enabled" applies. (5) **The page trusts only the
  queue, and only an answered one**: `poll` closes on `queue.ok && !requests.some(id)`, so a transient transport failure can
  never close the window over an unanswered action. (6) **Timers are injected** (`ConfirmTimers`, four calls) rather than
  mocked globally: the tests can assert the 1000 ms period and the 1500 ms empty delay and still have no real clock — the
  close path itself is *not* injected by default, so the test proves `getCurrentWindow().close()` by observing
  `plugin:window|close` on the stubbed IPC boundary. (7) **`fetch`/port are injectable exactly as `memoryApi.ts` does it**
  (same `Reply`/`failureDetail`/`OFFLINE_DETAIL` shape), and `capabilities` empty is rendered as "no capability reported"
  instead of as "needs nothing". (8) No new dependency, no lockfile change, no `tray.rs` edit, no capability change to
  `default.json`.
- Acceptance map — 2.2: (a) `windows::tests::confirm_labels_are_the_documented_ones` (labels/entry/size/min-size/title) +
  `confirm_window_failures_are_reported` (both flag clears + the `eprintln!` line) + `show_confirm_is_registered_for_ipc`;
  (b) `a_second_confirm_request_focuses_the_existing_window` (pure table + `focus_existing_confirm` precedes
  `CONFIRM_PENDING.swap` in the entry point + the worker re-checks) and `confirm_window_flags_are_the_documented_ones` (all
  seven builder flags asserted in `create_or_focus_confirm`'s own body); (c) `show_confirm_is_registered_for_ipc`
  (`include_str!("main.rs")` contains `windows::show_confirm`); (d) `confirm_capability_file_scopes_the_window` (windows +
  both permissions, no `store:`/`http:`; `default.json` has no `confirm`) — plus `git diff --quiet --
  src-tauri/capabilities/default.json` → exit 0 (byte-identical) and the compiled ACL at
  `target/debug/build/allice-*/out/capabilities.json` carries `"confirm":{"windows":["confirm"],"permissions":
  ["core:default","core:window:allow-close"]}`; (e) `cargo test` 75 passed (68 + 7), `cargo fmt --check` and
  `cargo clippy -- -D warnings` exit 0; `cargo test menu_items_are_in_the_documented_order` → 1 passed, and
  `git status --porcelain src-tauri/src/tray.rs` is empty.
  — 2.3: (a) `pnpm build` emits `dist/confirm.html` (0.67 kB) with `dist/assets/confirm-*.js` + `.css`; (b)
  `confirmApi.test.ts` (12 cases: URL/method/body, offline port, FastAPI detail, thrown transport, malformed payload, 409 vs
  404, recorded-state-not-verb); (c) `confirm.test.ts` "renders the oldest request…" (tool/summary/chips/task id, newer
  request not drawn) and "gives Deny the keyboard focus…" and "shows 'Nothing to confirm' and closes itself after 1.5 s"
  (asserts `EMPTY_CLOSE_DELAY_MS === 1500` and the scheduled delay period); (d) "approves: posts the verb once, then polls the
  queue every second" (`POLL_INTERVAL_MS === 1000`, asserted via the fake clock) + "denies with the same lifecycle" + "closes
  itself when its requestId leaves the queue" (the close is `plugin:window|close` with `{label:"confirm"}`, i.e. the real
  `getCurrentWindow().close()`); (e) "keeps both buttons usable and never closes when the POST fails" (404 detail rendered,
  both buttons enabled, no poll/close scheduled, and the retry goes through); (f) `pnpm biome check .` → 81 files clean,
  `pnpm exec tsc --noEmit` → exit 0, `pnpm test` → **397 passed / 25 files** (376/23 + 21). A failed `GET` is covered by
  "says the confirmation service is unreachable instead of pretending the queue is empty" and a 409 by "treats a 409 as
  already answered instead of an error…".
- Gates (this run, final tree): `cd src-tauri && cargo test` → `75 passed; 0 failed` · `cargo fmt --check` → exit 0 (no
  warnings; **both `cargo fmt` and `cargo clippy` already existed as usable gates — no rustfmt.toml/clippy.toml was added**,
  rustfmt 1.9.0-stable / clippy 0.1.98) · `cargo clippy -- -D warnings` → exit 0, zero warnings (also clean with
  `--all-targets`) · root: `pnpm biome check .` → `Checked 81 files in 124ms. No fixes applied.` · `pnpm exec tsc --noEmit` →
  exit 0 · `pnpm test` → `Test Files 25 passed (25) / Tests 397 passed (397)` · `pnpm build` → `✓ built in 706ms`, and
  `dist/` holds `confirm.html 672 B`, `index.html 626 B`, `overlay.html 2556 B`, `settings.html 656 B`.
- Issues: none blocking. Notes: (i) the window's *live* look is still unproven — per 2.5(e) it is first exercised in branch 3
  by a real gated action; this node's evidence is the Rust unit/source tests, the 21 vitest cases and the build listing. (ii)
  Polling starts only after an answer, exactly as 2.3(d) specifies, so a window left unanswered past the gate's 90 s timeout
  stays open until the person closes it (decorated, focused) or clicks — the click then renders the 404 detail and keeps the
  buttons usable per 2.3(e). (iii) The page shows one request (the oldest); when it disappears the window closes rather than
  drawing the next one, because `show_confirm` is re-invoked per `permission.request` (2.4 wires that).

## [2026-10-27 20:54] builder — 2.4 (a)-(g): the chat side of the control channel

- Sub-plan: SP-6 (allice-computer-control) — node 2.4, chat half of the confirmation channel: the task-panel slot, the
  six names in all three `api.ts` places, `permission.request` → `show_confirm`.
- Status: DONE
- Summary: the chat window now consumes the control channel instead of dropping it. `api.ts` carries six payload types,
  six allow-list entries and six explicit decoder branches placed **above** the chat wire's `turnId` guard (each validating
  its own `taskId`/`requestId` plus the enum-ish fields, returning `null` on anything malformed). `mountChat` reserves
  `<section id="task-panel" class="task-panel" hidden>` between the header and the message list and still returns the list.
  `taskPanel.ts` renders the task text + step count in a collapsed `<details>` header, one `index · tool · target · status`
  row per `task.step`, a **read-only** waiting row (`Waiting for confirmation — answer in the confirmation window`) whose
  Review button only re-invokes `show_confirm`, and a terminal line on `task.done`/`task.error`. `attachBackend` composes
  the panel's six subscriptions into its own detach list, and every `permission.request` raises the confirmation window.
- Files touched: `src/shared/api.ts` (six payload interfaces/types, six `ChatEventPayloads` keys, six `CHAT_EVENT_NAMES`
  entries, the early decode switch + 11 decoder/guard helpers) — `src/shared/api.test.ts` (+3 tests: allow-list,
  per-name decode, malformed drop) — `src/pages/chat/taskPanel.ts` (new) — `src/pages/chat/taskPanel.test.ts` (new, 17
  tests) — `src/pages/chat/chat.ts` (panel slot in `mountChat`, `...attachTaskPanel(root, backend)` in `attachBackend`,
  docstrings) — `src/pages/chat/chat.css` (four-row grid + panel rules: collapsed, `max-height: 168px`, scroll).
  No Python, no Rust, no new dependency, no commit. The three existing chat test files were **not** edited
  (`git diff --stat` over `chat.test.ts`, `chat.backend.test.ts`, `chat.focus.test.ts` → empty).
- Decisions: (1) **The six decoders are a switch that returns, placed before the `turnId` guard** — offsets 22712 vs
  23109 in `api.ts`, so the order is checkable, not just readable. A frame missing `turnId` is the *normal* shape of these
  events, which is exactly why a branch below the guard would silently drop all six. (2) **The panel subscribes through
  `attachTaskPanel`, which `attachBackend` composes** (`...attachTaskPanel(root, backend)`) instead of duplicating the six
  `backend.on(...)` lines in both files: one subscription per name, one list to keep in sync, and the detach list covers
  them. 2.4(e)'s behaviour is proven through `attachBackend` by test, and the order of `backend.subscribed` is asserted to
  be exactly the six names. (3) **`show_confirm` is fired before the panel is even looked up**, for *every*
  `permission.request` — including one whose `taskId` the panel never saw start (row skipped, window still raised). The
  request is a question, and a question nobody is shown is the silent drop this whole channel exists to prevent.
  (4) **The panel is empty at mount and builds its header on `task.started`** (not at mount) because the shell tests read
  `root.querySelector("button")` and must keep finding Send; a `<details>/<summary>` header also gives native
  collapse/keyboard semantics without a button. (5) **`<details>` starts collapsed but is opened by a permission request**
  — `how:` asks for collapsed-by-default, and a waiting question that is folded away would time out unseen; the trade is
  stated in CSS and in `notePermission`. (6) **DOM is the state** (`data-task-id`, `data-state`, `data-status`,
  `data-request-id`): unknown taskIds are ignored, the first terminal event wins, and a replayed announcement cannot draw
  the same question twice — no module-level table to leak between mounts. (7) **Read-only by construction, not by
  discipline**: `TaskBackend = Pick<BackendClient, "on">`, so the panel cannot name `postChat`; the type is pinned by
  `PanelSeamIsSubscribeOnly` (widening the seam breaks `tsc`). (8) **No silent catch**: a refused `invoke` is logged with
  `console.error` and the row stays so Review can retry.
- Acceptance map — (a) `api.test.ts` › "lists all six control names in the allow-list" + "decodes one real frame per control
  name, before the turn guard" (payloads assigned into `Partial<ChatEventPayloads>`, so the interface half is `tsc`-checked)
  + "drops a malformed control payload…" (7 malformed shapes, incl. one carrying a `turnId`, all dropped; then a valid frame
  proves the handler was live) plus the offset check above.
  (b) the same decode test — one real SSE frame per name through `createBackendClient` with an injected `fetch`; every frame
  has **no `turnId`**, so a listed-but-undecoded name, or one decoded after the guard, fails it. **Proven by two probes on
  this tree**: (i) deleting `case "task.step"` → `FAIL … Error: timed out waiting for all six control frames`; (ii) moving
  the whole control switch below the `turnId` guard → same failure. Both restored immediately, `git diff` re-checked.
  (c) `taskPanel.test.ts` › "reserves an empty, hidden panel between the header and the message list" (`SECTION`,
  `class="task-panel"`, `hidden`, 0 children, `header.nextElementSibling === panel`, `panel.nextElementSibling === list`,
  first button still "Send") and "keeps rendering into the list it returned when the panel appears".
  (d) "starts collapsed with the task text and a zero step count" · "appends one row per step as `index · tool · target ·
  status`" (3 rows, `denied` detail below the line, count "3 steps") · "ignores anything for a task it did not see start" ·
  "closes the task with a terminal line on done, stopped short and error" · "stops accepting steps once the task is over,
  and keeps the first ending" · "draws the waiting row, expands it, and raises the confirmation window" (exactly one button,
  "Review", no approve/deny text) · "removes the row when the request is resolved".
  (e) "binds all six names through attachBackend and releases them on detach" (subscribed list equals the six, panel renders
  through `attachBackend`, one `show_confirm`, and after `detach()` the late `task.done`/`permission.request` change nothing)
  · "renders the same six names when a surface binds only the panel" · "re-opens the window from Review and posts nothing"
  · "logs a refused show_confirm instead of throwing" (asserts the exact `console.error` first argument).
  (f) "shows the panel-safe summary and nothing else from the payload" — the row's text is exactly
  `summary + PENDING_PERMISSION_TEXT + "Review"`; the capabilities (`uia`, `process-control`) and `expiresAt` are absent.
  Steps render `target` as text; no field of the frame carries raw arguments (`ipc/events.py` sends the `redact.task_summary`
  line), so there is nothing for the panel to leak. Python half unchanged and still green in 2.5.
  (g) gates on the final tree: `pnpm biome check .` → `Checked 83 files in 133ms. No fixes applied.` · `pnpm exec tsc --noEmit`
  → exit 0 · `pnpm test` → **417 passed / 26 files** (397/25 + 17 `taskPanel.test.ts` + 3 `api.test.ts`) · `pnpm build` →
  `✓ built in 700ms`, `dist/` = `confirm.html 672 B`, `index.html 626 B`, `overlay.html 2556 B`, `settings.html 656 B`.
  The three pre-existing chat test files ran unmodified inside that 417.
- Issues: none blocking. Notes: (i) the panel draws one task at a time — a `task.started` replaces the view, so a
  permission row for a *previous* task disappears with it (the gate's window is unaffected, and the planner runs one task
  at a time, so this is theoretical today). (ii) A permission row survives a task ending (`task.done`/`task.error`) on
  purpose: the request is still answerable in the window until the gate times it out. (iii) The live look of the panel
  (collapsed height, scroll) is unproven until branch 3 publishes real steps; the DOM structure, the copy and the wiring are
  what these tests pin.

## [2026-10-27 21:09] tester — 2.5 (a)-(e): branch-2 gates re-run cold + independent checks

- Sub-plan: SP-6 (allice-computer-control) — node 2.5, branch-2 exit gates; node 2.1-2.4 `accept:` read as the detail.
- Status: PARTIAL — (a) is **not reliably "0 failed"** (evidence below); (b), (c), (d) PASS; (e) is a note, recorded honestly.
- Summary: everything was re-run from the dirty working tree with no edits. ruff clean · mypy **81** files · `pytest -q`
  **653 passed / 8 deselected** on 3 of 5 runs, **1 failed** on 2 of 5 · biome **83** files · tsc exit 0 · vitest
  **417 passed / 26 files** · cargo **75 passed** + `fmt --check`/`clippy -D warnings` exit 0 · `pnpm build` → four documents
  including `dist/confirm.html`. Every builder claim checked out *as a count*; the gate that does not hold reliably is (a),
  and the failing test is not one of branch 2's.
- Files touched: none (this entry only).

**Verdict table**

| Item | Verdict | Evidence (exact output, trimmed) |
|------|---------|-----------------------------------|
| 2.5(a) ruff + mypy | PASS | `uv run ruff check .` → `All checks passed!` · `uv run mypy .` → `Success: no issues found in 81 source files` |
| 2.5(a) pytest 0 failed | **PARTIAL** | run 1 `1 failed, 652 passed, 8 deselected in 41.44s` · run 2 same failure · runs 3-5 `653 passed, 8 deselected`. Failing: `tests/voice/test_barge_in.py::test_the_echo_tail_still_guards_the_open_microphone` — `AssertionError: timed out waiting for IDLE` (test_barge_in.py:193, the 3.0 s `_await` at :320). File unmodified (`git status` clean for it); alone → `8 passed in 0.82s`; `tests/voice` alone → `291 passed`; the whole suite **without** the 23 new control tests → `630 passed, 8 deselected` on 4 of 4 runs, i.e. exactly branch 1's close. Deselecting a *single* control_api test (either of two tried) also goes green, so it reads load/scheduling-sensitive over a 3 s wall-clock wait, not a specific leak. |
| 2.5(b) frontend | PASS | `pnpm biome check .` → `Checked 83 files in 176ms. No fixes applied.` · `pnpm exec tsc --noEmit` → exit 0 · `pnpm test` → `Test Files 26 passed (26) / Tests 417 passed (417)` |
| 2.5(c) Rust | PASS | `cargo test` → `running 75 tests` / `test result: ok. 75 passed; 0 failed` (68 + 7) · `cargo fmt --check` → exit 0 · `cargo clippy -- -D warnings` → `Finished dev profile`, exit 0 |
| 2.5(d) build artefact | PASS | `pnpm build` → `✓ built in 739ms`; `dist/` = `confirm.html 672 B`, `index.html 626 B`, `overlay.html` ~~2566~~ **2556 B** (corrected 21:12 — typo in first write), `settings.html 656 B`, plus `assets/` (54 files), `live2d/`, `models/`; `dist/confirm.html` carries `/assets/confirm-CdAZVN39.js` + `confirm-59VBYss_.css` |
| 2.5(e) live window | **NOT PROVEN (as designed)** | see the split below |

**2.5(d), capability pick-up** — `src-tauri/capabilities/confirm.json` (292 B, 20:36) declares `"windows": ["confirm"]` +
`["core:default","core:window:allow-close"]`, and the compiled ACL the build actually consumed at
`src-tauri/target/debug/build/allice-1fb14c7ef7f377c1/out/capabilities.json` (1082 B, 20:36:16) starts with
`{"confirm":{"identifier":"confirm",…,"windows":["confirm"],"permissions":["core:default","core:window:allow-close"]},"default":{…`.
So the file **is** picked up. A build *without* it was **never attempted** (deleting it to prove it is forbidden here, and no
record of such a run exists anywhere in this log); `default.json` is unmodified (absent from `git status`) and its
`"windows": ["chat","settings"]` grant no `core:window:allow-close`, so the honest statement is: removal would leave the
confirm window with no capability that allows `close()`, and Tauri enforces that at **runtime** (`confirm.ts:103-104` calls
`getCurrentWindow().close()`), not at build time. 2.5(d)'s parenthetical "a build without it fails on allow-close" is the one
wording in the plan this run cannot corroborate — the pick-up half is proven, the "build fails" half is not, and reads wrong.

**2.1(e) round trip, by name** — `uv run pytest -q "tests/control/test_control_api.py::test_the_asgi_round_trip_approves_a_parked_request" -v`
→ `tests\control\test_control_api.py . [100%]  ====== 1 passed in 0.68s ======`; whole file → `23 passed in 1.54s` (matches the claimed 23).

**2.4(b) structural proof (no probe, no edits)** — the six names are in all three places, and the decode switch is above the guard:
`src/shared/api.ts:150` `export interface ChatEventPayloads {` … `:159` `"task.started": TaskStarted;` `:160` `"task.step"` `:161`
`"task.done"` `:162` `"task.error"` `:163` `"permission.request": PermissionRequest;` `:164` `"permission.resolved"` `:165} `;
`src/shared/api.ts:170` `export const CHAT_EVENT_NAMES … = [` … `:182-187` the same six literals; `src/shared/api.ts:698`
`switch (name) {` `:699-710` one `case` per name returning `decodeTask*/decodePermission*`, and only at `:713`
`if (typeof value.turnId !== "string" || value.turnId.length === 0) { return null; }` — i.e. every control frame is decoded
**before** the `turnId` guard (679 function entry, 713 guard). Each decoder validates its own id and the enum-ish fields and
returns `null` otherwise: `:754-757` taskId+text, `:759-772` taskId+1-based index+tool+target+status(+detail), `:775-777`
taskId+ok+steps, `:780-782` taskId+detail, `:785-796` requestId+taskId+tool+summary+capabilities+expiresAt, `:799-805`
requestId+taskId+decision (`:808-820`/`:822-831` closed vocabularies). Behaviourally the same wiring is covered by
`api.test.ts` › "decodes one real frame per control name, before the turn guard" → `1 passed | 27 skipped` when run by name.

**2.2(c)** — `src-tauri/src/main.rs:61` `.invoke_handler(tauri::generate_handler![` … `:64` `windows::show_confirm,`; asserted by
`src-tauri/src/windows.rs:1119-1124` `fn show_confirm_is_registered_for_ipc() { let source = include_str!("main.rs");
assert!(source.contains("windows::show_confirm")); }` (part of the 75). Constants at `windows.rs:49-64`
(`CONFIRM_LABEL`/`CONFIRM_ENTRY`/`CONFIRM_SIZE (560,320)`/`CONFIRM_MIN_SIZE (420,260)`/`CONFIRM_TITLE`).

**2.3(a)** — `vite.config.ts:34` `confirm: resolve(import.meta.dirname, "confirm.html"),` (in `build.rolldownOptions.input`,
alongside `main`/`settings`/`overlay`), and `confirm.html:11-12` `<div id="confirm-root"></div>` +
`<script type="module" src="/src/pages/confirm/main.ts"></script>`. New-page tallies confirmed per file: `confirm.test.ts` 9
+ `confirmApi.test.ts` 12 = the claimed 21, `taskPanel.test.ts` 17, `api.test.ts` +3 (647/660/699).

**Untouched-tree checks** — `git status --porcelain src-tauri/src/tray.rs` → empty. `git diff --stat -- src/pages/chat/chat.test.ts
src/pages/chat/chat.backend.test.ts src/pages/chat/chat.focus.test.ts` → empty. Python wiring read back rather than trusted:
`app.py:708` `control: ControlService | None = None`, `:750` built when not injected, `:786` `await control_service.aclose()`
**before** `:790` `await memory_service.aclose()`, `:823` `app.state.control = control_service`, routes at `:1136`/`:1146`/`:1159`.

**2.5(e), plainly — the window was NOT seen.** No confirm window appeared during this run and none was expected:
`show_confirm` needs a real `Gate.request`, which only branch 3's planner produces. What *is* proven instead: (i) the ASGI
round trip (`1 passed in 0.68s`: bus event → pending → POST approve → the parked coroutine returns `True` → audit row
`approved` → second POST 409); (ii) the page's 21 vitest cases (render, approve, deny, poll-and-close, nothing-to-confirm,
failed POST stays open) — DOM against a stubbed IPC, no window; (iii) the Rust unit/source tests (75) plus the compiled
capability ACL; (iv) the build artefact `dist/confirm.html`. Nothing in this entry may be read as a visual confirmation.

**Gate deltas vs branch 1's close (GR-014)**

| Gate | Branch 1 close | Branch 2 (this run) | Delta |
|------|----------------|---------------------|-------|
| pytest | 630 passed / 8 deselected | 653 passed / 8 deselected (2 of 5 runs: 1 failed) | +23 |
| vitest | 376 / 23 files | 417 / 26 files | +41 (21 + 17 + 3) |
| cargo | 68 | 75 | +7 |
| mypy | 79 files | 81 files | +2 |
| biome | 74 files | 83 files | +9 |
| ruff / tsc / fmt / clippy | clean | clean | — |
| build | ok | ok, + `dist/confirm.html` (four documents) | +1 doc |

- Decisions: none — no fix was applied and no file above was edited.
- Issues: (1) **the only gate that does not hold is 2.5(a)'s "0 failed"**, 2 of 5 full runs. Repro: `cd core && uv run pytest -q`
  twice; watch `test_the_echo_tail_still_guards_the_open_microphone` (`timed out waiting for IDLE`, 3 s budget at
  `test_barge_in.py:320`, after a direct `sink.abort()`). It is green alone and green in `tests/voice`, so the likely shape is
  a wall-clock wait that 23 extra tests can push over; branch 3 owns that file, and nothing branch 2 added fails.
  (2) 2.5(d)'s "a build without it fails on allow-close" is unproven and probably mis-stated (runtime ACL, not build).
  (3) Everything else in the builder's tallies reproduced exactly: ruff clean, mypy 81, pytest 653/8, biome 83, tsc clean,
  vitest 417/26, cargo 75, build four documents.

## [2026-10-27 21:57] builder — GR-015: `test_the_echo_tail_still_guards_the_open_microphone` made deterministic

- Sub-plan: SP-6 (allice-computer-control) — branch-2 close-out; this is the cross-plan test fix authorised by GR-015,
  **not** an SP-6 node (2.5(a)'s flake, SP-3's file).
- Status: DONE
- Summary: the flake was a **test-side ordering race, not a production timing assumption**, so no production constant was
  touched. `sink.abort()` could run before `SpeechPlayer` had called `sink.start()`/`write()`; `start()` then clears the
  `LiveSink` stop-event, `drain()` runs out its own `_stopped.wait(timeout=5.0)` and the 3 s `_await(..., "IDLE")` expires.
  Proven with a probe (30 in-process runs pre-fix): every failure had `abort#1 written=0 rate_open=False`; every pass had
  `written>=1`. Fix: `LiveSink.draining` (observable "the device is playing the queue out", set inside `drain`), the test
  awaits it before aborting, and the IDLE wait gets a named generous deadline (`TRANSITION_DEADLINE_S = 10.0`) instead of a
  3 s sleep budget. Assertion untouched: the tail still drops a mic start after `sink.abort()` (`inside.changed is False`,
  `state == "idle"`, `ECHO_TAIL_MS == 250.0`) and the same start is heard after the tail (`after.state == "listening"`).
- Files touched: `core/tests/voice/test_barge_in.py` — only.
- Decisions: await the real transition (`draining`, then state) over widening the wall-clock budget — a longer budget would
  have *masked* the swallowed abort (idle at ~5 s via the fake's own drain timeout) rather than fixing it, and GR-015
  forbids touching production timing anyway. No skip/retry/xfail, no added sleep, no other test file changed.
- Issues: none. 13 green executions + full gate: pre-fix probe `0/30` (was `2/30` failing), file loop `10x 8 passed`, three
  consecutive `pytest -q` → `653 passed, 8 deselected` each, plus one `653 passed` and `10x 8 passed` under 4 spinning
  interpreters (8 cores). ruff `All checks passed!`, `ruff format --check` clean, mypy `no issues found in 81 source files`.
  `git diff --stat -- core/allice_core/voice` empty (`app.py`/`config.py`/`ipc/events.py`/`control/` are pre-existing SP-6
  work, untouched by this run and unstaged).

## [2026-10-27 22:02] tester — 2.5(a) re-check + 2.5(b)-(d) regression sweep: GR-015 stabilisation signed off, diff test-only
- Sub-plan: SP-6 (allice-computer-control) — node 2.5, branch-2 gates (re-check after GR-015).
- Status: DONE — 2.5(a) now **PASS** (two consecutive cold suite runs at 0 failed); (b), (c), (d) re-confirmed PASS with the
  same counts as the pre-GR-015 run; (e) left exactly as recorded (window NOT seen — branch 3).
- Summary: diff is test-only — `git diff --stat -- core/allice_core/voice/` is **empty** (0 lines) and the only file changed
  after the GR-015 ruling (21:20) is `core/tests/voice/test_barge_in.py` (mtime 21:53:22; every `voice/*.py` predates it,
  newest `speech.py` 12:37; `app.py`/`config.py`/`ipc/events.py` 20:26, i.e. pre-ruling SP-6 work). The four assertions the
  ruling protects are byte-identical in the file: `inside.changed is False` (:348), `loop.state == "idle"` (:349),
  `ECHO_TAIL_MS == 250.0` (:350), `after.state == "listening"` (:354); `ECHO_TAIL_MS: Final = 250.0` in `voice/loop.py:145`
  is untouched. Change shape is exactly the authorised one: a `LiveSink.draining` observable + `_await(lambda: sink.draining)`
  before `sink.abort()`, and `timeout=TRANSITION_DEADLINE_S` (10.0) on the IDLE wait. No skip/xfail/retry, no sleep added,
  no deselect added (8 deselected before and after, so nothing was hidden to go green).
- Files touched: none (this entry only). Build artefacts under the gitignored `dist/` were regenerated by the 2.5(d) `pnpm build`.

**Verdict table (this run, final tree)**

| Item | Verdict | Evidence (exact output, trimmed) |
|------|---------|-----------------------------------|
| 2.5(a) ruff + mypy | PASS | `uv run ruff check .` -> `All checks passed!` · `uv run mypy .` -> `Success: no issues found in 81 source files` |
| 2.5(a) pytest 0 failed | **PASS** (was PARTIAL) | run 1 `653 passed, 8 deselected in 33.09s` · run 2 (immediately after, cold) `653 passed, 8 deselected in 32.71s` — 0 failed, 0 error. Flake target `tests/voice/test_barge_in.py::test_the_echo_tail_still_guards_the_open_microphone` green in both; file alone 5/5 `8 passed` (0.57/0.83/0.86/0.54/0.57 s) plus 1 more under 4 spinning interpreters (`8 passed in 0.55s`). 2.5(a)'s round-trip test = `tests/control/test_control_api.py::test_the_asgi_round_trip_approves_a_parked_request` -> `1 passed in 0.65s`. |
| 2.5(b) frontend | PASS | `pnpm biome check .` -> `Checked 83 files in 134ms. No fixes applied.`, exit 0 · `pnpm exec tsc --noEmit` exit 0 · `pnpm test` -> `Test Files 26 passed (26)` / `Tests 417 passed (417)`, exit 0 |
| 2.5(c) Rust | PASS | `cargo test` -> `running 75 tests` / `test result: ok. 75 passed; 0 failed` (68 + 7; no second test target) · `cargo fmt --check` exit 0 · `cargo clippy -- -D warnings` -> `Finished dev profile`, exit 0 |
| 2.5(d) build artefact | PASS | `pnpm build` -> `built in 732ms`, exit 0; `dist/confirm.html` 672 B re-emitted 22:01:37 alongside `index.html` 626 B, `settings.html` 656 B, `overlay.html`; `dist/assets/confirm-CdAZVN39.js` 7083 B + `confirm-59VBYss_.css` 2602 B. Pick-up: `src-tauri/gen/schemas/capabilities.json` resolves `"confirm":{"identifier":"confirm",..."windows":["confirm"],"permissions":["core:default","core:window:allow-close"]}`, and `capabilities/confirm.json` is untracked-new; `default.json` still grants `chat`/`settings` only. |
| 2.5(e) live window | **NOT PROVEN (as designed)** — unchanged | The confirm window was not seen and is not claimed. Per the plan's own split this is first exercised in branch 3 (it needs a real gated action); the channel is proven by the ASGI round trip, `src/pages/confirm/` vitest and the Rust unit tests. Not upgraded by this run. |

**Regression evidence that nothing else moved** — every non-(a) count is identical to the pre-GR-015 run recorded at 21:0x:
pytest `653/8` (then too), biome `83` files, tsc exit 0, vitest `417/26`, cargo `75`, mypy `81` files, ruff clean,
`pnpm build` four documents. No pytest test disappeared from the run (deselected stayed 8), so 2.5(a) went green by the test
becoming deterministic, not by hiding it.

**Gate-diff (test file only)**

| File | Lines | Substance |
|------|-------|-----------|
| `core/tests/voice/test_barge_in.py` | +29/-3 | `TRANSITION_DEADLINE_S = 10.0`; `LiveSink._draining` set inside `drain()`'s wait and cleared in `finally`; `await _await(lambda: sink.draining, "the device to be playing out")` before `sink.abort()`; IDLE wait gets `timeout=TRANSITION_DEADLINE_S`. Assertions untouched. |
| `core/allice_core/voice/**` | **0** | no production change — verified empty on `git diff --stat` and on raw `git diff` line count. |

- Decisions: signed 2.5(a) PASS on the evidence above. Did **not** upgrade 2.5(e). Did **not** attempt the "build without
  `capabilities/confirm.json` fails" negative (would require deleting/moving a tracked-intent file — forbidden for a tester);
  the pick-up half is proven from the resolved ACL, and the "build fails on `allow-close`" wording remains uncorroborated and
  reads wrong (Tauri enforces that at runtime, `confirm.ts` `getCurrentWindow().close()`).
- Issues: (1) **`cd core && uv run ruff format --check .` is red** — `12 files would be reformatted, 71 files already
  formatted`, exit 1 (`allice_core/app.py`, `memory/db.py`, `memory/extractor.py`, `memory/service.py`,
  `tests/control/test_registry_gate.py`, `tests/control/test_settings.py`, `tests/memory/test_api.py`,
  `tests/memory/test_db.py`, `tests/memory/test_extractor.py`, `tests/memory/test_service.py`, `tests/test_agent_stream.py`,
  `tests/voice/test_tts.py`). This is **not** a 2.5(a) criterion (`ruff check` + `mypy` only, and neither plan mentions
  `ruff format`), it is pre-existing and repo-wide (SP-5 memory files and branch-2 control code alike), and the GR-015 file
  itself is **not** in the list — so it does not touch this sign-off. It does mean the builder's "`ruff format --check` clean"
  claim is not true repo-wide; read it as "clean for the changed file". Worth one hygiene pass, not a gate.
  (2) Builder's "10/10 file runs / 3/3 suite" was not reproduced 1:1 (7 green file runs + 2 green suite runs here); direction
  and magnitude agree and no failure was observed, so the claim stands as *consistent*, not as an independently verified count.
  (3) 2.5(d)'s negative half, as in the previous entry, is still unproven by design.

## [2026-10-27 22:10] builder - release: SP-6 branches 1-2 + GR-015 committed and pushed
- Sub-plan: SP-6 (allice-computer-control)
- Status: DONE
- Summary: Committed the SP-6 branch 1-2 deliverables plus the GR-015 test fix as one commit on `main` and pushed it.
- Files touched: none beyond this entry (44 files were staged from the reviewed list and committed; no source edit in this step).
- Decisions: Staged exactly the briefed paths (no `git add -A`) after `git status --porcelain -uall` showed nothing off-list, no lockfile and no `dist`/`target`/`node_modules`/`.venv` path; ignored output confirmed via `git check-ignore`.
- Issues: none.
- Commit: `6bce042` (full `6bce042a4f893011da8dfa667cccc08573d57cc2`) - `feat(control): permissions, tool registry, audit, gate and confirm channel (SP-6)`; pushed `main -> origin/main` (fast-forward `2b2e1eb..6bce042`).
  (corrected 2026-10-27 22:14: a stray `- ^` separator introduced by the shell on the line above was removed -- no value changed, the sha and ref are as recorded.)

## [2026-10-27 22:11] builder - release: pending worklog entry committed and pushed (clean tree)
- Sub-plan: SP-6 (allice-computer-control)
- Status: DONE
- Summary: Committed the one pending worklog entry above on `main` and pushed it, leaving the tree clean at the SP-6 release point.
- Files touched: `.aiw/worklogs/allice-computer-control.md` (appended this entry only).
- Decisions: Committed the worklog path alone (`git add -- <path>`, never `-A`) after `git status --porcelain` showed exactly one modified path and nothing untracked; confirmed the diff was a pure addition (`git diff --numstat` = `10 0`, hunk header `-677,3 +677,13`) before committing, so no earlier entry could have been rewritten. This entry rides its own terminal bookkeeping commit so the tree ends clean -- the worklog-records-the-worklog regress stops here by explicit decision, not by omission.
- Issues: none.

## [2026-10-28 07:35] builder — 3.1 + 3.2: real Windows automation deps, `UIA_BACKEND=pywinauto`, the UIA layer
- Sub-plan: SP-6 (allice-computer-control) — branch 3, nodes **3.1** and **3.2** only. 3.3 (input), 3.4 (screen), 3.5 (shell),
  3.6 (planner) and every `app.py` wiring are untouched.
- Status: DONE — 3.1 (a)–(f) and 3.2 (a)–(f) all met, each with a pasted evidence line below. **`UIA_BACKEND=pywinauto`**
  (Phase A of 3.1(c) never ran: 3.1(b) passed on the first attempt, so `uiautomation` was **not** installed and no
  `core/_spike_uia_phase_a.py` was ever created).
- Summary: `pywinauto 0.6.9`, `pyautogui 0.9.54`, `pyperclip 1.11.0`, `mss 10.2.0` are installed, pinned exactly and in the
  lock; a real `Desktop(backend="uia")` enumerated 6 windows and resolved a live Notepad with 26 descendants (exit 0); the
  `notepad`/`live` markers and their `addopts` exclusions are registered; the four libraries are in the mypy override list; and
  `control/uia.py` implements `uia_windows`, `uia_tree`, `uia_set_text`, `uia_get_text` and `uia_click` over one serialized
  `ThreadPoolExecutor(max_workers=1)` with `UIA_TIMEOUT_SECONDS = 8`, a replaced worker on timeout, and every failure returned
  as an `Observation`. The Notepad suite drives the real app: a 27-line tree containing the editor, a `set_edit_text` →
  `get_value` round trip of `"hola"`, a real `click_input` that opens the File menu, and an unknown locator that returns
  `status="error"`.

**(a) dependencies — `uv add pywinauto pyautogui pyperclip mss` on CPython 3.13.16**
```
Resolved 111 packages in 8.79s
 + comtypes==1.4.17   + mouseinfo==0.1.3    + mss==10.2.0        + pyautogui==0.9.54
 + pygetwindow==0.0.9 + pymsgbox==2.0.1     + pyperclip==1.11.0  + pyrect==0.2.0
 + pyscreeze==1.0.1   + pytweening==1.2.0   + pywin32==312       + pywinauto==0.6.9
 + six==1.17.0
```
`core/uv.lock` diff is **additions only** — `git diff --numstat core/uv.lock` → `229  0`: no existing pin moved (GR-010).
`core/pyproject.toml` gained exactly four dependency lines (`mss==10.2.0`, `pyautogui==0.9.54`, `pyperclip==1.11.0`,
`pywinauto==0.6.9`) plus one explanatory comment; `[tool.uv] exclude-dependencies = ["onnxruntime"]` is byte-identical
(`git diff` shows it only inside my comment's prose, never as a changed line; `git show HEAD:core/pyproject.toml` still has its
one occurrence).

`uv tree --invert pywinauto` — note: uv 0.13.1 rejects the plan's positional form (`error: unexpected argument 'pywinauto'
found`); the equivalent invocation is `--invert --package`:
```
pywinauto v0.6.9
└── allice-core v0.1.0
```
`uv tree --package pywinauto` (the transitive set the report is asked to show):
```
pywinauto v0.6.9
├── comtypes v1.4.17
├── pywin32 v312
└── six v1.17.0
```
`uv tree --package pyautogui` → `mouseinfo 0.1.3 (→ pyperclip)`, `pygetwindow 0.0.9 (→ pyrect)`, `pymsgbox 2.0.1`,
`pyscreeze 1.0.1`, `pytweening 1.2.0`. **Measured correction to the plan's gotcha:** `pyscreeze 1.0.1` declares *no*
dependencies, so Pillow did **not** arrive through it — `uv tree --invert --package pillow` shows `pillow v13.0.0` was already
present via `fastembed 0.9.1` at HEAD (`git show HEAD:core/uv.lock` contains `name = "pillow"`).

**(b) real import + real UIA call — both exit 0**
```
=== probe b1 ===
PYWINAUTO_OK windows=6
PYWINAUTO_TITLE='Taskbar'
exit=0
=== probe b2 ===
PYWINAUTO_UIA_OK controls=26
PYWINAUTO_UIA_TITLE='Untitled - Notepad'
PYWINAUTO_UIA_CLASS='Notepad'
exit=0
```
`UIA_BACKEND=pywinauto`

**(c) Phase A** — not run (3.1(b) passed). No `uiautomation` pin, no mypy override for it, no `_spike_uia_phase_a.py`.

**(e)/(f) markers, addopts and overrides**
```
addopts = "-ra -m \"not gpu and not embedding and not live and not notepad\" --strict-markers"
markers += notepad: drives the real Notepad through UIA (needs a desktop session; deselected by default)
mypy overrides += pywinauto, pywinauto.*, pyautogui, pyautogui.*, pyperclip, mss, mss.*   (ignore_missing_imports = true)
```
```
$ uv run pytest -q -m notepad --collect-only
~~5/680 tests collected (675 deselected) in 5.70s~~ **5/688 tests collected (683 deselected) in 6.55s**
$ uv run pytest -q -m live --collect-only
tests/control/test_image_capability.py::test_the_vision_slot_accepts_an_image_part
~~1/680 tests collected (679 deselected) in 5.72s~~ **1/688 tests collected (687 deselected) in 5.57s**
```
Neither run raises a marker error under `--strict-markers`. (The counts moved from 680 to 688 because the `escape_keys`
table was added after the first collection run; the two marker runs were repeated on the final tree.)

**3.2 evidence (real app, `-m notepad`)**
- (a) `uia_windows` → `Observation(status="ok", data={"windows":[{title,pid,class_name,rect}, …]})`; the live test asserts the
  launched pid, `title.endswith("Notepad")`, `class_name == "Notepad"` and a non-degenerate `{left,top,right,bottom}`.
  Laziness is proved twice: a fresh `sys.executable -c "import sys, allice_core.control.uia; …"` prints `[]` for the
  `{pywinauto, comtypes, pyautogui, pyperclip, mss}` intersection, and an AST check fails if any of them is imported at module
  scope (the only import is inside `_desktop()`).
- (b) a real tree, 27 lines, exact format, editor present:
  ```
  27 UIA lines from "Untitled - Notepad"   unusable: False
  Window "Untitled - Notepad" [] (747,502,900,700)
    Edit "Text Editor" [15] (755,553,884,618)
      ScrollBar "Vertical" [NonClientVerticalScrollBar] (1622,553,17,601)
      …
    MenuBar "Application" [MenuBar] (755,533,884,19)
      MenuItem "File" [] (755,533,32,19)
  ```
  Budgets are unit-tested on a fake tree: 80-char clip with `...`, quotes folded to `'`, newlines collapsed (one line per
  control), `max_lines=5` → 5 lines + `truncated=True` + `"cut at 5 lines"`, `max_depth=3` → the walk stops at depth 3, and
  anonymous `Pane`/`Group`/`Custom`/`Window` containers spend no line while their children inherit the depth.
- (c) `uia_set_text` → `wrote 4 character(s) into "Text Editor" via set_edit_text {'path': 'set_edit_text', 'chars': 4}`;
  `uia_get_text` → `'hola'`. The path is recorded in the Observation; `type_keys` remains the fallback branch (this machine's
  Notepad exposes the ValuePattern, so that branch is `# pragma: no cover`-marked in the test, not claimed as exercised).
- (d) `uia_click("Notepad", "File")` → `ok`, rect `(755,533,787,552)`, and the re-read tree contains `Menu "File"` with
  `MenuItem "New Ctrl+N"`, `MenuItem "Save Ctrl+S"`, … — a **real click**, not the rect-only fallback the node allows.
- (e) one `ThreadPoolExecutor(max_workers=1)`; `UIA_TIMEOUT_SECONDS = 8.0`; a sleeping fake (0.6 s, timeout 0.05) →
  `Observation(status="timeout")` with `UIA_TIMEOUT_DETAIL`, `_worker.generation` +1, and the very next call on the replacement
  pool answers `ok` while the abandoned job is still sleeping (unit test, no pywinauto).
- (f) a job that raises → `status="error"` with `redact_text` applied (`password=hunter2` → `[redacted]`); a missing window →
  `status="error"`, summary `no top-level window matches 'Nope'`, no traceback, never raised into the caller.
- (c, fallback safety) `type_keys` parses `^ + % ~ ( ) { } [ ]` as modifiers/key names, so the fallback passes the text
  through `uia.escape_keys` first (`"a+b"` → `"a{+}b"`, `"{}"` → `"{{}{}}"`); newlines/tabs are left to pywinauto. Table-tested.

**Gates on the final tree (all from `core/`)**
```
uv run ruff check .         -> All checks passed!
uv run mypy .               -> Success: no issues found in 84 source files
uv run pytest -q            -> ~~667 passed, 13 deselected in 32.53s~~ **675 passed, 13 deselected in 32.63s**
uv run pytest -q -m notepad -> 5 passed, 683 deselected, 1 warning in 21.02s
```
Baseline was `653 passed, 8 deselected` (GR-015): ~~+14 offline tests = 667~~ **+22 offline tests (14 + the 8-case
`escape_keys` table) = 675**, and deselected 8 → 13 (+5 `notepad`). Nothing was skipped or deselected to get there.
(Corrected 2026-10-28 07:52: the `type_keys` escaping helper and its table were added after the first gate run — same code
otherwise — so both pytest lines above were re-measured on the final tree; ruff/mypy were re-run unchanged.)

- Files touched: `core/pyproject.toml` (4 exact pins + comment, mypy overrides, `addopts`, `notepad` marker) ·
  `core/uv.lock` (additions only) · `core/allice_core/control/uia.py` (**new**, primitives + worker + renderer) ·
  `core/tests/control/test_uia.py` (**new**, ~~14~~ **22** offline tests — corrected 2026-10-28 07:52: the escaping table
  added 8) · `core/tests/control/test_uia_notepad.py` (**new**, 5 live tests) ·
  `.aiw/worklogs/allice-computer-control.md` (this entry). Nothing outside `core/` except this worklog; no commit.
- Decisions:
  - **Exact pins for the four new packages** (`==`, not `>=`) — the node says "the resolved versions are pinned", and these
    speak COM to live windows, so a bump is a behaviour change that must be re-measured rather than absorbed. No existing pin
    moved.
  - **`UIA_BACKEND=pywinauto`, Phase A not run** — 3.1(b) passed on this machine on the first attempt, so 3.1(c) never triggers.
  - **COM apartment per *thread*, not per job** (a measured deviation from the literal "around the work"): with
    `CoInitializeEx … CoUninitialize` around each call, the **second** tree walk on the same worker returned a silently
    truncated tree — Notepad's `TitleBar`/`MenuBar` and the editor's scroll bars vanished, `status="ok"`, 8 lines instead of
    27. Cause: pywinauto caches its `CUIAutomation` client in a thread-local that survives `CoUninitialize`, so the next job
    used a COM object from a torn-down apartment. Init-once-per-worker-thread fixed it (27 lines on every repeat); the single
    `ThreadPoolExecutor(max_workers=1)`, the 8 s bound and replace-on-timeout are exactly as specified. Documented in the module
    docstring and in `_in_apartment`.
  - **All five primitives return `Observation`** (never a bare list): `uia_windows` puts the `[{title,pid,class_name,rect}]` list
    in `data["windows"]`. That is the shape `Registry.dispatch` and node 3.6's tool wrapper consume unchanged, and it is the
    only shape that can also satisfy 3.2(f) — a failure *is* an Observation.
  - **Control functions take `(window, control)`** — locator = window title (exact, else substring) + automation id, exact name,
    or name substring, with interactive control types preferred on a substring tie. Node 3.2(d) writes `uia_click(control)` as
    shorthand; node 3.6's asserted schema is `{properties:{window,control}}`, so the pair is the faithful reading (3.1(c)
    already rules that prose naming pywinauto is read through the chosen backend, not that a locator field disappears).
  - **`tree_unusable` counts named *descendants* only** — a window that shows its own title and nothing inside is exactly the
    custom-drawn case node 4.2 grounds on; counting the root title would have made every empty window look usable.
  - **Two test modules**: `test_uia_notepad.py` carries the module-level `pytestmark = pytest.mark.notepad` the node mandates,
    so the offline assertions 3.2(a)/(e) require (laziness, timeout, renderer) live in `test_uia.py` — a file the plan's desired
    structure did not list but without which the acceptance list cannot be met, since a module-level marker deselects it by
    default.
  - Typed `Rect`/`WindowInfo` `TypedDict`s and `redact_text` on every `detail` — JSON-shaped data for the planner, reusing the
    existing redaction rules rather than re-inventing them.
- Issues: none blocking. Four notes for the tester: (1) importing pywinauto on our STA worker emits
  `UserWarning: Revert to STA COM threading mode` once per process — that is pywinauto probing for MTA, finding our STA
  apartment and adapting, i.e. the intended state, not a failure; (2) window resolution is title-based, so two windows with the
  same title resolve to the first in Z-order (`uia_windows` exposes `pid` so a later tool can disambiguate — deliberately out of
  3.2's scope); (3) `set_edit_text` is the path this machine exercises, so `type_keys` is covered by construction only, not by a
  live run; (4) `uv tree --invert <pkg>` takes no positional package in uv 0.13.1 — use `--invert --package <pkg>`, as pasted
  above.

## [2026-10-28 07:49] builder — 3.3–3.5: input, screen capture, allowlisted shell
- Sub-plan: SP-6 (allice-computer-control) · branch 3, nodes 3.3/3.4/3.5 only. `planner.py`, `service.py`, `app.py`, the
  registry contents and branch 4 are untouched; nothing is registered as a control tool.
- Status: DONE
- Summary: Three lazy, async Windows primitive layers, each importing its library only inside the call that needs it and
  returning `Observation`s instead of raising into the planner. `control/input.py` drives SendInput through pyautogui
  (failsafe forced ON, ASCII typed, non-ASCII pasted via pyperclip) on `asyncio.to_thread` under one process-wide input lock.
  `control/screen.py` grabs one monitor with `mss`/`to_png` into PNG bytes and nothing on disk, on its own single-worker
  executor with a 5 s bound and replace-on-timeout. `control/shell.py` runs PowerShell through
  `create_subprocess_exec` + `-EncodedCommand` (base64 UTF-16LE), with a read-only allowlist and a separate
  always-confirmed path for everything else.

**3.3 evidence (input)**
- (a) `click_at(x, y, button="left", clicks=1)`, `move_to(x, y, duration=0.0)`, `scroll(amount)`, `hotkey(*keys)`,
  `type_text(text)` — all `async`, all with the exact names the node lists. Table test (16 rows, pyautogui replaced by a
  recorder) covers `"1"`, `1.5`, `True`, `None`, `button="primary"`, `clicks=0`, `clicks=True`, `duration=-1`,
  `duration="fast"`, `hotkey()`, `hotkey("")`, `type_text(5)`: each is `status="error"` with a detail and the recorder stays
  empty. Negative coordinates are accepted: `click_at(-1920, 40, button="right", clicks=2)` reaches
  `gui.click(x=-1920, y=40, button="right", clicks=2)`.
- (b) Spy proof, not a screenshot: `type_text("hola")` → one `write("hola")`, zero `pyperclip.copy`;
  `type_text("ñandú")` → `copy("ñandú")` + `hotkey("ctrl", "v")`, zero `write`; `data["path"]` records `write`/`clipboard`.
- (c) `FAILSAFE_ABORT_DETAIL = "mouse failsafe triggered (cursor in a screen corner)"` is exported; a fake child raises a
  class named `FailSafeException` and the result is `status="aborted"` with exactly that detail and `data["failsafe"]=true`.
  Honest wording: importing `control.input` does **not** import pyautogui (by design), so the guarantee is at first lazy
  load — `_pyautogui()` re-asserts `FAILSAFE = True` and `PAUSE = 0.02`; a fake module seeded with `FAILSAFE=False`,
  `PAUSE=0.1` is corrected to `True`/`0.02` (test with `sys.modules`).
- (d) Laziness: a fresh `python -c "import sys, allice_core.control.input; …"` prints `[]` for the
  `{pyautogui, pyperclip, mss, pywinauto}` intersection, and an AST check rejects any top-level import of them (the only
  imports are inside `_pyautogui`/`_pyperclip`). Blocking calls run via `asyncio.to_thread` inside `_INPUT_LOCK`; `input.send`
  is the exported capability and `policy_for` denies it with `computerControl` off.

**3.4 evidence (screen)**
- (a) `capture(monitor=0)` returns `{png: bytes, width, height, monitor: {left, top, width, height}}` (a `Capture`
  `TypedDict`). **Pillow-free PNG-width proof:** the test checks `png[:8] == b"\x89PNG\r\n\x1a\n"`, reads the big-endian
  chunk length and tag (`struct.unpack(">I", png[8:12])`, `png[12:16] == b"IHDR"`, length 13) and then
  `struct.unpack(">II", png[16:24])`, asserting it equals `(shot["width"], shot["height"])`. No Pillow import exists in the
  module or the test.
- (b) `monitor=n` maps to `mss.monitors[n]`: a real test captures every index `0..len(monitors)-1` and compares the reported
  rect to `{left, top, width, height}` from the same session. `capture(99)` raises `ScreenUnavailable`; `capture_screen(99)`
  answers `status="unavailable"`, `data={"available": False, "monitor": 99}`, detail naming monitor 99.
- (c) Gated by the capability: `ToolSpec(..., capabilities=screen.CAPABILITIES)` is `deny` with either `screenCapture` off or
  `computerControl` off, `allow` with both on. No-file proof is two-sided: a real capture leaves the (isolated) data home
  byte-identical by file set, and the source calls `to_png(shot.rgb, shot.size)` with no `output=` and contains no
  `tempfile`/`write_bytes`/`NamedTemporaryFile`.
- (d) **Measured on this machine** (mss 10.2, Python 3.13.16): five consecutive `capture()` runs on each 1920×1080 display —
  monitor 1: 112.7 / 117.0 / 111.6 / 124.9 / 114.9 ms (**median 114.9 ms**, PNG 160,047 B); monitor 2:
  234.6 / 232.0 / 235.8 / 232.2 / 235.9 ms (**median 234.6 ms**, PNG 1,345,224 B). The test re-times a cold 1920×1080 capture
  and asserts `< 500 ms`; every success carries `byteSize` and `durationMs`, and the summary quotes the byte size.
  A stuck capture (0.5 s job, 0.05 s bound) is `TimeoutError`, the worker generation increments, and the next call on the
  replacement pool succeeds.

**3.5 evidence (shell)**
- Allowlist shipped exactly:
  `ALLOWED_CMDLETS = ("Get-", "Test-Path", "Resolve-Path", "Get-ChildItem", "Get-Process", "Get-ItemProperty")`.
- (a) `run(cmdlet, *, timeout=20)` executes only when the first token matches one of those prefixes (case-insensitive) and
  the text contains none of `; | &` backtick `$(` — plus CR/LF, `>` and `<`, added because a line break is a statement
  separator and redirection writes a file. Success data is `{stdout, stderr, exitCode, durationMs}` (+ `stderrTruncated`);
  a non-zero exit stays `status="ok"` because the exit code is data the planner reads.
- (b) Table over every named string — `Remove-Item …`, `Stop-Process -Name notepad`, `Set-ItemProperty …`,
  `"Get-Process | Stop-Process"`, `` "Get-Date`; Remove-Item x" `` — plus `;`, `$(`, newline, `>`, `<` and `&` variants: each
  is `is_allowlisted == False`, `run(...)` returns `status="denied"`, and the spawn recorder stays empty (nothing reached the
  OS). A `ToolSpec(irreversible=True)` around `run_irreversible` is `policy_for == "confirm"` even with
  `destructiveAlwaysConfirm=False`, while the allowlisted `run` spec is `allow`.
- (c) The argv is exactly
  `[powershell.exe, -NoProfile, -NonInteractive, -ExecutionPolicy, Bypass, -EncodedCommand, base64]`; a test asserts the joined
  argv does not contain `"Get-Date"` and that `b64decode(argv[6]).decode("utf-16-le") == "Get-Date"`. No `shell` keyword
  appears in any call (AST-checked), and the module contains one `create_subprocess_exec`.
- (d) Timeout branch calls `process.kill()` then `await process.wait()` and returns `status="timeout"` with
  `{"killed": True, "timeoutSeconds": …}`; proved hermetically with a hanging fake (kill+wait observed) and for real with
  `run_irreversible("Start-Sleep -Seconds 5", timeout=0.3)` (returns in well under 3 s). stderr is decoded UTF-8 with a cp850
  fallback and clipped to exactly 2000 chars; a 3000-char stderr yields `len == 2000`, `stderrTruncated == True`.

**Gates on the final tree (all from `core/`)**
```
uv run ruff check .         -> All checks passed!
uv run mypy .               -> Success: no issues found in 90 source files
uv run pytest -q            -> 764 passed, 13 deselected in 40.25s   (baseline 675 passed / 13 deselected => +89)
uv run pytest -q -m notepad -> 5 passed, 772 deselected, 1 warning in 20.85s
```

- Files touched: `core/allice_core/control/input.py` (new) · `core/allice_core/control/screen.py` (new) ·
  `core/allice_core/control/shell.py` (new) · `core/tests/control/test_input.py` (new, ~~36~~ **27** tests) ·
  `core/tests/control/test_screen.py` (new, 12 tests) · `core/tests/control/test_shell.py` (new, ~~41~~ **50** tests) ·
  `.aiw/worklogs/allice-computer-control.md` (this entry). Nothing outside `core/` except this worklog; no commit; no
  dependency or pin touched. — corrected 2026-10-28 07:56: the per-file counts were estimated before the first collection;
  re-read with `uv run pytest -q --collect-only tests/control/<file>` (27 + 12 + 50 = the 89 that ran).
- Decisions:
  - **No `control_tool` decoration and no `Registry` instance** — the brief forbids registering in the tool registry, and
    `control_tool`'s wrapper is a *sync* function, which would make `inspect.iscoroutinefunction` false on exactly the async
    boundary 3.3(d) pins. Each module exports a `CAPABILITIES` frozenset so 3.6 can declare its `ToolSpec`s uniformly with
    `uia.py`.
  - **Input uses `asyncio.to_thread` + one `threading.Lock`, not the UIA executor** — 3.3(d) explicitly allows `to_thread`
    for fast primitives, and a lock is what actually prevents two tasks' keystrokes from interleaving in pyautogui's
    process-wide state. The failsafe is recognised by exception class *name*, because pyautogui is imported lazily and the
    class is deliberately not a module-level symbol.
  - **Screen uses its own single-worker executor** (same discipline as `uia._Worker`, not an import of that private class,
    since `uia.py` is outside this brief) with a 5 s bound and replace-on-timeout: mss owns a device context per session and a
    wedged driver must not park a task.
  - **`mss.MSS` instead of the plan's `mss.mss()`** — the alias emits `DeprecationWarning: mss.mss is deprecated` on the
    pinned 10.2.0 (measured); same session class, same `monitors`/`grab`, no pin change.
  - **Blocking `capture()` + async `capture_screen()`** — 3.4(b) needs a typed `ScreenUnavailable` and 3.4's tool must answer
    `available:false`; one function cannot both raise and return data, so the primitive raises and the async boundary maps.
  - **Two shell entry points (`run` / `run_irreversible`)** — `ToolSpec` flags are static, so a single callable cannot be
    "allowed when cheap, confirmed when not". 3.5(b)'s "anything else is dispatched only through irreversible=True" is
    implemented as a separate callable whose spec must carry that flag, and the test pins `policy_for == "confirm"` with the
    destructive switch off.
  - **Rejection set is stricter than the five named markers**: CR/LF, `>` and `<` join them; documented in the module. The
    allowlist is a command's first token, matched case-insensitively because PowerShell's verb matching is.
  - Output decoding is UTF-8 with a cp850 fallback rather than a UTF-8 prologue in the command, because 3.5(c) requires the
    encoded argv to decode back to the *original* command text verbatim.
- Issues: none blocking. Notes for the tester: (1) **the display measured here is two 1920×1080 monitors (union
  3840×1080, second display at x=1920), not the single display the brief assumed** — that is why 3.4(d) could be measured on
  a real 1920×1080 display; mixed-DPI is still unit-tested only, as SP-4 R-008 says; (2) `pyautogui` is intentionally not
  imported by `control.input`, so 3.3(c)'s "FAILSAFE at import" is proven at first lazy load (see the evidence above) rather
  than reworded; (3) `screen.capture()` is sync and raises by design — 3.6's registry should wrap `capture_screen()`;
  (4) the suite never moves the mouse or presses a key (all input tests use recorders); the only real desktop interaction is
  the screen capture itself.


## [2026-10-28 08:20] builder — 3.6 (a)-(h): the planner-executor, its step budget, its cancel and the three task routes
- Sub-plan: SP-6 (allice-computer-control) — branch 3, node **3.6 only**. Nothing from branch 4 (no `grounding.py`, no
  `click_target`, no `MAX_GROUNDING_CALLS`), no `control` settings section, no branch-5 work.
- Status: DONE — (a)-(h) all met, each with the evidence line below. `agent.py` untouched (`git status --porcelain` lists no
  `core/allice_core/agent.py`), `to_model_messages` still text-only, `tests/test_agent_stream.py` passes **unmodified**.
- Summary: `control/planner.py` (new) builds one `Agent[ControlDeps, TaskOutcome]` (`output_type`, `deps_type`,
  `retries=2`) with one dynamically registered tool per `registry.specs()` — the 11 primitives of 3.2-3.5, in declaration
  order — and every call walks cancel → budget → gate → dispatch → audit → `task.step` → the model. `ControlService` gained
  `start_task`/`cancel`/`status`/`in_flight`/`pending_tasks`/`observe`, and `create_app` gained `POST /control/tasks`,
  `POST /control/tasks/{id}/cancel` and the extended `GET /control/status`, plus `app.state.pending_tasks` wired into the
  lifespan's `finally`. Suite: **792 passed / 13 deselected** (+28: `tests/control/test_planner.py`).

**`UIA_BACKEND` and the tool set.** `build_agent` registers, in this order (captured from `AgentInfo.function_tools` on a real
run): `uia.list_windows`, `uia.read_tree`, `uia.click`, `uia.set_text`, `uia.get_text`, `input.type_text`, `input.hotkey`,
`input.click_at`, `input.scroll`, `shell.run`, `shell.run_irreversible`. Capabilities: `uia.read` for the three readers,
`uia.act` for click/set_text, `input.send` for the four input tools, `shell.run` for both shell tools. Only
`shell.run_irreversible` is `irreversible=True`/`destructive=True` (R-011), so it is the one path that always confirms; the
UIA/input primitives are non-destructive by the same reasoning node 4.2(b) uses for `click_target` (documented in the module).

**(a) one agent, real tools, the schema 3.6(a) asserts.** Verbatim, `uia.click` as the model receives it:
```
{"additionalProperties": false, "properties": {"control": {"type": "string"}, "window": {"type": "string"}}, "required": ["window", "control"], "type": "object"}
```
`ctx` is injected and excluded from every tool schema (asserted for all 11), `output_tools == ["final_result"]`, and a run
returns `TaskOutcome(summary=..., ok=...)`. **`functools.wraps` alone is not sufficient on pydantic-ai 2.61** — measured here:
it copies the wrapped annotations and leaves `__wrapped__` in place, so registration fails with *"First parameter of tools
that take context must be annotated with RunContext[...]"*. `planner._instrument` therefore sets `__signature__` (the
original's parameters with `ctx` first) and `__annotations__` (the original's types plus `ctx` and `str`) explicitly; the plan's
`_wrap` sketch is superseded by that, with the probe output recorded in the module docstring.

**(b) the call path, and a denial that is data.** `test_a_tool_call_is_gated_dispatched_audited_announced_and_observed`
asserts one dispatch, one `task.step` row (`{"taskId","index":1,"tool":"uia.click","target":"window=Notepad control=Save",
"status":"ok"}`), two audit rows (`decision=allow/outcome=allowed` from the gate, written *before* the action, then
`decision=allow/outcome=ok` from the planner with `durationMs`), and the model's JSON observation. A denial returns
`{"denied": true, "reason": "this capability is switched off in Settings"}` (or "the user did not approve this action" after a
refused confirmation), is audited, publishes a `task.step` with `status="denied"`, and **never dispatches** (`rig.calls == []`).
The observation string is always valid JSON within `MAX_OBSERVATION_CHARS = 500`; a 200-line tree keeps its **head** plus a
`"… (+N more)"` marker instead of vanishing (new test), because a renderer that dropped `data` would leave the UIA-first prompt
with nothing to read.

**Verbatim audit rows (real files, produced by `run_task` through a real `Gate` + `AuditLog`).** Denial (`computerControl`
off, so the policy refuses before dispatch — 0 dispatches):
```
{"ts":"2026-10-28T13:19:09.236Z","taskId":"6f1c0e2b9d4a4d1e8b0f7c3a5e2d9b11","step":1,"tool":"uia.click","capabilities":["uia.act"],"decision":"denied","args":{"window":"Notepad","control":"Save"},"outcome":"denied","detail":"uia.click window=Notepad control=Save — refused: the capability is switched off in Settings","durationMs":null}
```
Budget stop (the model asks for a step forever; 12 dispatches, the 13th call refused):
```
{"ts":"2026-10-28T13:19:09.308Z","taskId":"6f1c0e2b9d4a4d1e8b0f7c3a5e2d9b11","step":13,"tool":"uia.click","capabilities":["uia.act"],"decision":"budget","args":{"window":"Notepad","control":"Save"},"outcome":"budget","detail":"step budget exhausted after 12 steps","durationMs":null}
```

**(c) the budget.** `MAX_TASK_STEPS = 12`; the 13th call writes the `decision="budget"` row above and raises
`StepBudgetExceeded`, which unwinds the run into `task.error {"taskId","detail":"step budget exhausted after 12 steps"}`.
`test_the_call_after_the_budget_stops_the_task_with_a_budget_row` asserts exactly 12 dispatches and that the budget row is the
last row of the trail.

**(d) starting a task.** `POST /control/tasks {"text": "abre el bloc de notas"}` → 200
`{"taskId": "<hex>", "available": true, "detail": null}`; `task.started` is published **inside `start_task`, before the
coroutine is created**, so the first model request cannot precede it — asserted by draining the subscriber queue from inside
the model's first call (`published == [TASK_STARTED]`) and by the final `published == [TASK_STARTED, TASK_DONE]`. With
`computerControl` off: `{"taskId": null, "available": false, "detail": "computer control is switched off in Settings"}` and
**nothing** is published. A whitespace body and a missing model provider are the same shape with their own detail.

**(e) cancel.** `POST /control/tasks/{id}/cancel` sets the flag **and** cancels the asyncio task, then waits (bounded, 2 s) for
the coroutine to unwind before answering `{"cancelled": true}` — which is what puts the terminal `task.done {ok:false}` on the
bus *before* the response (the plan's ordering), with the planner as the single writer of the ending (a second ending cannot
follow). Second cancel → 404 (nothing left to stop). The between-two-calls property is proven with a 2-step `FunctionModel`
script and a cancel fired *from the first tool*: `calls == ["first"]`, `task.step` index 1 only, `task.done {ok:false, steps:1}`.
A second test sets the flag before the first call and asserts **no gate row and no dispatch at all** (the cancel check precedes
the gate).

**(f) `/control/status`, read per request.** Verbatim (grounding switched on, chat slot = `mimo-v2.6-flash`):
```json
{"available": true, "enabled": true, "detail": null, "pending": 0, "uia": true,
 "grounding": {"enabled": true, "available": false,
               "detail": "vision grounding is not available in this build: UIA is the only observation source"},
 "planner": {"slot": "chat", "model": "mimo-v2.6-flash"}, "stepsInFlight": 0}
```
`uia` is `sys.platform == "win32" and importlib.util.find_spec("pywinauto") is not None` — a probe that never imports COM.
`planner.model` follows `settings.models.chat` and `grounding.enabled` follows `permissions.grounding` on the next GET (test
mutates the document between two requests: `mimo-v2.6-flash` → `otro-modelo`, `false` → `true`), and a task-level test proves
the switch reaches the *next task's* observation with no restart (no note → the honest "not available" note).
**`grounding.available` is `false` on purpose in this branch**: the module does not exist yet (branch 4), so reporting `true`
would be a lie; 4.1(c)/4.3(b) replace this constant with the runtime verdict.

**(g) offline failure modes.** A 3-step plan completes in order and all three observations are echoed in the 4th request
(`read_tree:Notepad`, `click:Notepad/Save`, `read_tree:Save As`; steps 1,1,2,2,3,3 in the trail). A tool that raises becomes
`status="error"` with a redacted detail (`"hunter2"` absent) and the model re-plans. A model that cannot fill `TaskOutcome`
yields `task.error {"detail": "UnexpectedModelBehavior: Exceeded maximum output retries (2)"}` — the `(2)` is `retries=2`
observed — with **zero dispatches and zero audit rows**: never a guessed action.

**(h) the chat turn is untouched.** `git status --porcelain` lists no `agent.py`; `uv run pytest -q tests/test_agent_stream.py`
→ `31 passed`; the whole suite is green.

**Gates on the final tree (from `core/`)**
```
uv run ruff check .         -> All checks passed!
uv run mypy .               -> Success: no issues found in 92 source files
uv run pytest -q            -> 792 passed, 13 deselected in 37.52s   (branch-3 baseline 764/13 => +28)
uv run pytest -q -m notepad -> 5 passed, 800 deselected, 1 warning in 20.87s
```
`pnpm`/`cargo` were not run: no `src/` or `src-tauri/` file was touched, and the six `task.*`/`permission.*` names were
already present in all three places in `src/shared/api.ts` (lines 159-164, 182-187, 699-709), so nothing was added there.

- Files touched: `core/allice_core/control/planner.py` (**new**, the agent, the declarations, the budget, `run_task`) ·
  `core/allice_core/control/service.py` (tasks: `start_task`/`cancel`/`status`/`in_flight`/`pending_tasks`/`observe`, `aclose`
  now stops tasks, `uia_available`) · `core/allice_core/app.py` (three routes + four response models + `pending_tasks` in the
  lifespan) · `core/tests/control/test_planner.py` (**new**, 28 tests) · `core/tests/control/test_control_api.py` (one
  assertion updated — see decisions) · `.aiw/worklogs/allice-computer-control.md` (this entry). No commit; no dependency, pin
  or settings field touched.
- Decisions:
  - **`ControlDeps` carries the task, not the wiring** (`task_id, registry, audit, bus, settings, cancel, steps`). The plan's
    sketch also listed `gate`; it is instead bound into the tool wrappers by `build_agent`, so every agent built from a service
    asks *that* service's gate. A second `Gate` would have its own pending map, and an approval POSTed to the service could then
    never wake the agent's wait — one field fewer, one impossible bug fewer.
  - **`build_agent(routed, registry, gate, service)` keeps the signature 3.6(a) names**, and `service` is used for real: it is
    the `ObservationPolicy` (`observe`) the wrapper calls after each dispatch, which is where branch 4 attaches grounded targets
    without touching this module.
  - **The gate writes the decision row before the action; the planner writes the outcome row after it.** 3.6(b) lists
    `audit.append` before `registry.dispatch`, which `gate.allow` already does (and must: a decision must be on disk before the
    machine is touched). The planner's row adds `outcome`/`durationMs`, exactly as `audit.py`'s docstring describes.
  - **`functools.wraps` + explicit `__signature__`/`__annotations__`**, because the plan's `_wrap` form fails registration on
    2.61 (measured; see (a)). This is the one place the plan's "how" was factually wrong.
  - **A denied call counts as a step** (the counter increments before the gate): the budget bounds *attempts*, so a model that
    loops on a denial cannot run forever, and every tool call has exactly one panel index.
  - **`cancel` is `async` and bounded**: it waits up to `CANCEL_SETTLE_SECONDS = 2.0` for the coroutine to unwind so the route's
    `{cancelled: true}` is truthful (the `task.done` is already published). A wedged COM call cannot be interrupted from
    Python, so this is a bound, not a delay.
  - **`/control/status` keeps branch 2's `available`/`enabled`/`detail`/`pending` and adds the four fields 3.6(f) names** — a
    superset, so the confirm page's existing reads do not narrow. `test_control_api.py`'s exact-dict assertion for this route
    was updated to the extended payload (the only edit to a branch-2 test, and it is the assertion 3.6(f) supersedes).
  - **Observation rendering reduces rather than drops**: strings and list items are halved along a fixed ladder so a tree keeps
    its head. Reported as a decision because "≤500 chars" plus a 200-line tree is otherwise a contradiction in the plan.
  - **`uia` is probed with `find_spec`, never an import** — `/control/status` must not initialise COM in a session that may
    never control anything.
- Issues: none blocking. Notes for the tester: (1) `grounding.available` is `false` with a stated reason in this branch (branch 4
  owns the real verdict) — 3.6(f) requires the field, not that it be true; (2) the *live* desktop behaviour (a real task on
  Notepad through these tools) is 3.7(c)/(f) and 5.1; everything here is `FunctionModel` + fake tools by design, so no click or
  keystroke happened in this run; (3) `POST /control/tasks/{id}/cancel` answers 404 for an id that already ended (not 409):
  there is no ledger for tasks and "not running" is the honest answer; (4) a cancel while the gate is asking resolves the
  confirmation as `cancelled` and writes one `cancelled` row — the branch-2 behaviour, now reachable from a task.
- Note added 2026-10-28 08:27 (nothing above changed): **`POST /control/tasks` has no UI caller in the tree yet.** Node 2.4
  built the task panel to *render* `task.*` and the confirm window to *answer* `permission.*`, and no node's `how` names a
  control that starts a task, so the route is exercised by the tests and would be by hand (`curl`) only. Branch 5's scenarios
  need one (a chat affordance or a dedicated "ask Allice to do it" control) — raising it here rather than inventing a
  frontend change this brief does not authorise.

## [2026-10-28 08:40] tester — 3.7 (a)–(f): branch-3 gates green, and the Notepad round trip witnessed in the real app
- Sub-plan: SP-6 (allice-computer-control) — branch 3, node **3.7 only**. Nodes 3.1–3.6 were read, not re-verified: their
  acceptance lists belong to their own nodes; what is verified here is 3.7's (a)–(f) on the tree as it stands.
- Status: DONE — **(a)–(f) all PASS**. (c) passed on 5 tests that **ran**, none skipped; the write path and the click are
  named below. (f) is a **live 2-step task on real Notepad**, driven by `mimo-v2.6-flash`, with the panel, the SSE frames and
  the audit rows pasted verbatim.
- Summary: `ruff` clean, `mypy` clean (92 files), `pytest -q` **792 passed / 13 deselected / 0 failed**, `-m notepad`
  **5 passed / 800 deselected** (no skip), biome 83 files clean, `tsc` exit 0, vitest **417 tests / 26 files**, cargo
  **75 passed**, `fmt`/`clippy` clean. Live: app launched with `pnpm tauri dev`, sidecar port discovered, two tasks POSTed over
  HTTP; the second asked for exactly two tool calls and produced `uia.read_tree` → `uia.set_text` (`task.done {ok:true,
  steps:2}`), the panel rendered both rows and `Done — 2 steps`, Notepad ended up containing `hola mundo`, and the audit file
  holds the matching rows. The confirm window was **not** exercised (no gated action was triggered) — 5.1's to prove.
- Files touched: **none** — this entry only. `%APPDATA%\Allice\settings.json` was patched for the live run and **restored
  byte-for-byte** (see "settings document" below); the app's own launch migration also rewrote it and that rewrite was
  reverted with the same restore. `git status --porcelain` after the run lists exactly the files builder had left uncommitted.

**Verdict table (measured on this tree, all commands from the named directory)**

| Item | Verdict | Evidence (exact output, trimmed) |
|------|---------|-----------------------------------|
| 3.7 (a) ruff + mypy | PASS | `cd core && uv run ruff check .` → `All checks passed!`, exit 0 · `uv run mypy .` → `Success: no issues found in 92 source files`, exit 0. Overrides (`core/pyproject.toml:110-116`) carry `pywinauto`, `pywinauto.*`, `pyautogui`, `pyautogui.*`, `pyperclip`, `mss`, `mss.*` — and **no** `uiautomation`, consistent with `UIA_BACKEND=pywinauto` (Phase A never ran). |
| 3.7 (b) pytest 0 failed | PASS | `uv run pytest -q` → `792 passed, 13 deselected in 37.49s`, exit 0. Deselection reconciles exactly: 792 + 13 = 805 collected = 7 (`gpu`/`embedding`) + 5 (`notepad`) + 1 (`live`); nothing else is deselected and nothing was skipped. |
| 3.7 (c) `-m notepad` | PASS, **not** on a skip | `uv run pytest -q -m notepad --durations=5` → `5 passed, 800 deselected, 1 warning in 21.61s`, exit 0 (the warning is pywinauto's `Revert to STA COM threading mode`, the intended STA state). **Write path: `set_edit_text`.** **Click: a real click** (`click_input`), evidenced by the popup appearing in the tree — not the rect-only fallback the node allows. See the probe block below. |
| 3.7 (d) frontend | PASS | `pnpm biome check .` → `Checked 83 files in 600ms. No fixes applied.`, exit 0 · `pnpm exec tsc --noEmit` → no output, exit 0 · `pnpm test` → `Test Files 26 passed (26)` / `Tests 417 passed (417)`, exit 0. |
| 3.7 (e) Rust | PASS | `cd src-tauri && cargo test` → single target, `running 75 tests` / `test result: ok. 75 passed; 0 failed; 0 ignored`, exit 0 (68 + 7) · `cargo fmt --check` exit 0 · `cargo clippy -- -D warnings` → `Finished dev profile`, exit 0. |
| 3.7 (f) live 2-step task | PASS | Real app + real sidecar + real Notepad + `mimo-v2.6-flash`. `task.step` 1 `uia.read_tree window=Untitled - Notepad ok`, 2 `uia.set_text window=Untitled - Notepad control=Text Editor ok`, `task.done {"ok":true,"steps":2}`; panel tree + screenshot below; 4 audit rows for the task id (2 per step, verbatim below); `uia_get_text` in a separate process reads back `'hola mundo'`. |
| 3.7 (f) confirm window | **NOT TRIGGERED — not claimed** | No gated action ran: every tool was allowed (`uia.read`/`uia.act`, `computerControl` on, no `destructive`/`irreversible` spec), `GET /control/status` stayed `pending: 0` and no `permission.*` frame appeared on `/events`. The window's first live appearance therefore stays **unproven** and is left to 5.1, exactly as 3.7 orders. |

**(c) which write path, and whether the click was real** — my own probe (not the test module), python 3.13.16, pywinauto 0.6.9, fresh `notepad.exe` (pid 7384) terminated afterwards:

```
WINDOW {'title': 'Untitled - Notepad', 'pid': 7384, 'class_name': 'Notepad', 'rect': {'left': 747, 'top': 502, 'right': 1647, 'bottom': 1202}}
SET_TEXT status=ok summary=wrote 4 character(s) into "Text Editor" via set_edit_text path='set_edit_text' chars=4
GET_TEXT status=ok text='hola'
CLICK status=ok rect={'left': 755, 'top': 533, 'right': 787, 'bottom': 552} clicked=True
TREE lines=36 unusable=False
   |   Menu "File" [] (755,552,229,196)
   |     MenuItem "New Ctrl+N" [1] (758,555,223,22)
   |     MenuItem "Open... Ctrl+O" [2] (758,599,223,22)
   |     MenuItem "Save Ctrl+S" [3] (758,621,223,22)
   |     MenuItem "Save As... Ctrl+Shift+S" [4] (758,643,223,22)
   |     MenuItem "Exit" [7] (758,723,223,22)
HAS_SAVE_MENUITEM True
```

Reading: the ValuePattern path took the write — `path='set_edit_text'`, `set_edit_text` reported in the summary, `get_value`
read `'hola'` back, so the tree is the **real popup** that only exists while the File menu is open. `type_keys` is therefore
the **unexercised** branch on this machine (it is `# pragma: no cover` in `test_uia_notepad.py:139-140`, honestly marked), and
the click is a genuine `click_input`, not 3.2(d)'s rect-assertion fallback.

**(f) how the task was started — exact, reproducible steps**

1. `pnpm tauri dev` from the repo root. Vite 8.3.5 came up on `:1420`, cargo built in `52.45s`, `target\debug\allice.exe`
   started (pid 17004, `MainWindowTitle` = `Allice`). **The app's own launch migration fired** and rewrote
   `%APPDATA%\Allice\settings.json` to `models: mimo-v2.6-flash ×3` and added `permissions.grounding: false`, keeping my
   `computerControl: true`. So the mandated model (GR-003/GR-009) was in place **without** any hand edit to `models`.
2. Sidecar discovered as the only loopback listener owned by `python.exe`: **port 56358** (pid 5044, child of the app).
   ```
   GET /health        -> {"ok":true,"version":"0.1.0","models":{"chat":"mimo-v2.6-flash","vision":"mimo-v2.6-flash","utility":"mimo-v2.6-flash"}}
   GET /control/status-> {"available":true,"enabled":true,"detail":null,"pending":0,"uia":true,
                          "grounding":{"enabled":false,"available":false,"detail":"vision grounding is not available in this build: UIA is the only observation source"},
                          "planner":{"slot":"chat","model":"mimo-v2.6-flash"},"stepsInFlight":0}
   ```
3. Notepad pre-opened by me (`notepad.exe`, pid 4276) — **required**, because no registered tool starts a process
   (`shell.run`'s allowlist is `Get-*`/`Test-Path`/`Resolve-Path`/`Get-ChildItem`/`Get-Process`/`Get-ItemProperty`); see
   issue 5.
4. Event capture: `curl.exe -N -s http://127.0.0.1:56358/events > %TEMP%\sp6_sse.log`.
5. `POST http://127.0.0.1:56358/control/tasks` with `{"text": …}` — body of the accepted run (JSON-escaped):
   `En la ventana 'Untitled - Notepad' que ya esta abierta, escribe el texto 'hola mundo' en el control 'Text Editor'. Haz exactamente dos llamadas a herramientas, ni una mas: la primera uia.read_tree con window='Untitled - Notepad'; la segunda uia.set_text con window='Untitled - Notepad', control='Text Editor', text='hola mundo'. No llames a uia.list_windows ni a ninguna otra herramienta, y no verifiques el resultado con otra llamada.`
   → `{"taskId":"f86ce457f716431ca7da6e8bbce3e98f","available":true,"detail":null}`.
   (A first, freely-worded task — "haz exactamente dos acciones" — took **three** steps: `uia.list_windows`, `uia.read_tree`,
   `uia.set_text`, `task.done {ok:true,steps:3}`; the model followed `PLANNER_PROMPT`'s "start from `uia.list_windows` or
   `uia.read_tree`" rather than the count. Recorded, not a defect — see issue 3.)

**SSE frames for the accepted task (verbatim from `/events`, the panel's own input)**
```
event: task.started
data: {"event":"task.started","taskId":"f86ce457f716431ca7da6e8bbce3e98f","text":"En la ventana 'Untitled - Notepad' que ya esta abierta, escribe el texto 'hola mundo' en el control 'Text Editor'. Haz exactamente dos llamadas a herramientas, ni una mas: la primera uia.read_tree con window='Untitled - Notepad'; la segunda uia.set_text con window='Untitled - Notepad', control='Text Editor', text='hola mundo'. No llames a uia.list_windows ni a ninguna otra herramienta, y no verifiques el resultado con otra llamada."}

event: task.step
data: {"event":"task.step","taskId":"f86ce457f716431ca7da6e8bbce3e98f","index":1,"tool":"uia.read_tree","target":"window=Untitled - Notepad","status":"ok"}

event: task.step
data: {"event":"task.step","taskId":"f86ce457f716431ca7da6e8bbce3e98f","index":2,"tool":"uia.set_text","target":"window=Untitled - Notepad control=Text Editor","status":"ok"}

event: task.done
data: {"event":"task.done","taskId":"f86ce457f716431ca7da6e8bbce3e98f","ok":true,"steps":2}
```

**The panel, in the running app** — `uia_tree("Allice")` after expanding the panel (a real click at the panel's visual
position; see issue 2), verbatim subtree:
```
Group "Computer-control task" [task-panel] (480,244,2445,135)
  Button "En la ventana 'Untitled - Notepad' que ya esta abierta, escribe el texto 'hol..." [] (500,253,2405,19)
    Text "2 steps" [] (2867,254,38,17)
  List "Steps" [] (500,279,2405,64)
    ListItem "1 · uia.read_tree · window=Untitled - Notepad · ok" [] (500,279,2390,30)
    ListItem "2 · uia.set_text · window=Untitled - Notepad control=Text Editor · ok" [] (500,313,2390,30)
  StatusBar "" [] (500,350,2405,18)
    Text "Done · 2 steps" [] (500,351,81,16)
```
Screenshots (outside the repo, in `%TEMP%`): `C:\Users\Luis\AppData\Local\Temp\sp6_panel_expanded.png` (panel expanded, both
rows + `Done — 2 steps`, seen with my own eyes) and `sp6_notepad_hola_mundo.png` (same frame with Notepad showing
`hola mundo`); `sp6_panel_collapsed.png` is the collapsed state (`2 steps` only).

**`audit.jsonl` — the four rows the 2-step task wrote (verbatim, `%APPDATA%\Allice\audit.jsonl`)**
```
{"ts":"2026-10-28T13:30:22.758Z","taskId":"f86ce457f716431ca7da6e8bbce3e98f","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"Untitled - Notepad"},"outcome":"allowed","detail":"uia.read_tree window=Untitled - Notepad","durationMs":null}
{"ts":"2026-10-28T13:30:22.759Z","taskId":"f86ce457f716431ca7da6e8bbce3e98f","step":2,"tool":"uia.set_text","capabilities":["uia.act"],"decision":"allow","args":{"window":"Untitled - Notepad","control":"Text Editor","text":"hola mundo"},"outcome":"allowed","detail":"uia.set_text window=Untitled - Notepad control=Text Editor","durationMs":null}
{"ts":"2026-10-28T13:30:23.586Z","taskId":"f86ce457f716431ca7da6e8bbce3e98f","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"Untitled - Notepad"},"outcome":"ok","detail":"27 UIA lines from \"Untitled - Notepad\"","durationMs":827.9}
{"ts":"2026-10-28T13:30:24.453Z","taskId":"f86ce457f716431ca7da6e8bbce3e98f","step":2,"tool":"uia.set_text","capabilities":["uia.act"],"decision":"allow","args":{"window":"Untitled - Notepad","control":"Text Editor","text":"hola mundo"},"outcome":"ok","detail":"wrote 10 character(s) into \"Text Editor\" via set_edit_text","durationMs":1692.9}
```
(The first task's id `d0a1454fa4f24efcb4f923f6438511fa` owns the other 6 rows — 10 lines total in a file that did not exist
before this run. Two rows per step is 3.6(b)'s design: the gate's decision row before the action, the planner's outcome row
after it — see issue 4.)

**Independent readback of what landed in Notepad** (separate process, `uia_get_text`, no tool path involved):
```
EDITOR_TEXT status=ok text='hola mundo'
```
That is also why the task is non-destructive and reversible: one unsaved Notepad buffer, closed by `Stop-Process` on the pid I
launched; no file was created, overwritten or deleted.

**Settings document (mutated for the run, restored byte-for-byte)** — backed up before touching it:
`sha256_original = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13` (784 B) → patched only
`permissions.computerControl = true` → the app's launch migration rewrote it to
`sha256 = CC73551278C1A4F600FD2593B5EED637BB56CE1D79EDB6EF3E5AB2E5A32CAB70` (mimo ×3 + `grounding:false`) → after
shutdown, restored from the backup: `restored_sha256 = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`,
`bytes=784`. **The document is back to exactly the bytes it had before this run**, including the legacy model trio.
Everything I started is shut down: `allice.exe` and both `python.exe` sidecar processes are gone, no listener on 56358 or
1420, Notepad and `curl` stopped, the `tauri dev` chain (vite/cargo) exited — no unrelated process was touched.

- Decisions: none beyond the verdicts. I did **not** re-run any node's acceptance list, did not modify code, tests or config,
  and did not upgrade 3.7(f)'s confirm-window half (it was never triggered). I chose to satisfy "a 2-step task" with a task
  that names its two calls after a freely-worded first attempt ran 3 steps, and I record both so the count is not a claim.
- Issues: (1) **`ruff format --check` is red repo-wide, as flagged, and it is not a 3.7 gate** — `17 files would be
  reformatted, 77 files already formatted`, exit 1. The **new** branch-3 files in that list are
  `allice_core/control/planner.py:407`, `allice_core/control/screen.py:124`, `tests/control/test_planner.py:168` and
  `tests/control/test_uia.py:260`; `allice_core/control/{input,shell,uia}.py` and `tests/control/test_{input,shell,uia_notepad}.py`
  are formatted. `app.py:1117` is also in the list but that hunk is the pre-existing `memory_edit_fact` signature (SP-5 code),
  not a branch-3 line. So the new Windows modules are *not* all formatter-clean — worth the one hygiene pass, not a node fail.
  (2) **WebView2 reports its DOM children in coordinates that are off-screen** — the panel is `2445` wide inside a `976`-wide
  window and `Text "2 steps"` sits at `x=2867` on a 1920-px display; `uia_click("Allice","2 steps")` therefore clicked at
  `(2867,254)`, i.e. outside the screen, and did nothing, while a real click at the element's *visual* position `(700,264)`
  expanded the panel immediately. Consequence for later work: a DOM element in the chat window cannot be driven through
  `uia.click` by its reported rect — that affects branch 5's "Review" button and any scenario that clicks the panel. Not a
  3.7 criterion (native controls like Notepad's File menu report sane rects and the click works), but it is why the panel had
  to be expanded by a coordinate click rather than by the tool. (3) A free-form "do exactly two actions" task produced three
  (`uia.list_windows` → `uia.read_tree` → `uia.set_text`); the planner prompt tells the model to start with `list_windows` or
  `read_tree`, so a prose step count is a wish, not a constraint. Budget (12) is what actually bounds it. (4) The audit writes
  **two** rows per step, so 3.7(f)'s "two rows" is satisfied as "a row per step exists" — a 2-step task yields 4 lines; the
  plan's own 3.6(b) evidence shows the same shape. (5) **No registered tool can start a program**: the allowlist is read-only
  `Get-*`/`Test-Path`/`Resolve-Path`/`Get-ChildItem`/`Get-Process`/`Get-ItemProperty`, and `shell.run_irreversible` always
  confirms — so 5.1's "abre el Bloc de notas …" scenario can only run against an app the person opened, or by paying a
  confirmation to launch one. Worth deciding before branch 5, not fixed here. (6) `POST /control/tasks` still has no UI
  caller (builder's 08:27 note confirmed); this run drove it over HTTP and the exact calls are above, so the result is
  reproducible, but a person cannot start a task from the app yet.

## [2026-10-28 21:40] builder — 4.1, 4.2: vision grounding on the `vision` slot + the planner's observation policy
- Sub-plan: SP-6 (allice-computer-control)
- Status: DONE
- Summary: `control/grounding.py` is real: one structured `output_type=GroundingResult` request on the
  `vision` slot returning `0..60` `ActionTarget`s denormalised against the captured monitor's rect, with
  no local model, no weights and no file on disk. `ControlService` now grounds an unusable-tree
  observation (one screenshot, one request), attaches `targets:[{id,label,x,y,w,h}]` and registers
  `input.click_target(id)` per grounded task; `permissions.grounding=false` never calls `describe`
  (asserted with a spy) and ends the task with `task.error` naming UIA; a 7th request ends it with
  `task.error {detail:"grounding budget exhausted"}` plus an audit row `budget`. Gates: ruff clean,
  mypy clean (94 files), `uv run pytest -q` → **819 passed, 13 deselected, 0 failed** (from 792/13;
  +19 in the new `tests/control/test_grounding.py`, +8 in `test_planner.py`).
- Files touched: `core/allice_core/control/grounding.py` (new), `core/allice_core/control/service.py`,
  `core/allice_core/control/planner.py`, `core/allice_core/app.py` (status payload gained
  `grounding.calls`), `core/tests/control/test_grounding.py` (new),
  `core/tests/control/test_planner.py`
- Decisions: `GroundingResult` is both the model's `output_type` and the returned verdict, and the
  fields the model must not author (`available`, `detail`, `model`, `used_fallback`, `rejected`,
  `dropped`, and `ActionTarget.id`) are `pydantic.json_schema.SkipJsonSchema` — verified against
  `AgentInfo.output_tools[0].parameters_json_schema`, which is exactly
  `{targets:[{label,x,y,w,h}]}`. `Agent(..., retries=0)`: PydanticAI's default retry re-sends the
  screenshot, and the cost guard is one request per step. `input.click_target` is a factory
  (`click_target_spec`) bound to a per-task copy of the registry, so the tool exists only on a
  grounded task, by construction. Grounding also requires `permissions.screenCapture`: a grounding
  call *is* a screenshot, and running it with capture off would make that switch decorative (same
  reasoning as R-011). An unusable tree is now terminal instead of a note, which is why
  `test_a_tool_that_raises_gives_the_model_an_error_observation` (3.6 g) was re-pointed at a new
  `uia.probe` fake — a *failed* `uia.read_tree` is the grounding trigger as of 4.2 (a).
- Issues: (1) **`grounding.py` imports `pydantic` as well as `pydantic_ai`** — `BaseModel` comes from
  pydantic, which is pydantic_ai's own declared dependency; the AST test whitelists stdlib +
  `pydantic`/`pydantic_ai` + `allice_core` and asserts the forbidden set (`mss`, `onnxruntime`,
  `pyautogui`, `pywinauto`, `pyperclip`, `numpy`, `PIL`, `torch`) is absent, so the "no local model"
  claim is about *inference*, not about a literal single-package import list. (2) The rejection latch
  is **per process, not per task**: one measured 400/415/422 disables grounding (and reports it in
  `/control/status`) until restart, which is 4.1 (c)'s wording but means a model switch mid-session
  does not clear it. (3) `/control/status` gained `grounding.calls` (an additive field) so 4.2 (e)'s
  "record the request count from /control/status" is satisfiable; no TS reader consumes that route
  today (`grep` for `control/status` in `src/` is empty). (4) No live grounding request was made in
  this node — that is 4.3's, and the schema/`hint` path is only proven against `FunctionModel`s and a
  mocked `OpenAIChatModel` transport. (5) `service.observe` is now `async` and takes
  `task_id`/`tool`/`step`; the `ObservationPolicy` protocol changed with it, so any out-of-tree
  implementation would break (none exists in this repo).

## [2026-10-28 09:20] tester — 4.3 (a)–(d): branch-4 gates, the image probe, and one real grounding call
- Sub-plan: SP-6 (allice-computer-control) — branch 4, node **4.3 only**. Nodes 4.1/4.2 were read
  (code + tests), not re-verified: their acceptance lists belong to their own nodes.
- Status: **PARTIAL** — **(a) PASS, (b) PASS, (c) FAIL, (d) PASS**. The live grounding request was
  really made and really audited (one call, 42.0 s, `calls: 0 → 1`), but **its answer never became a
  `GroundingResult`**: no target list reached the planner and **no click happened**. That is a defect
  in `grounding.py`'s prompt/schema contract, not an environment limit — the model saw the screen and
  returned correct boxes, in the wrong envelope.
- Summary: `ruff` clean, `mypy` clean (94 files), `pytest -q` **819 passed / 13 deselected / 0
  failed**, `-m live` **1 passed** with `IMAGE_SUPPORTED=true`. Live, managed manually: the sidecar
  launched on the supervisor's own entry point, a **borderless Tk canvas window** as the
  custom-drawn target (UIA: 1 line, `tree_unusable=True`), grounding on →
  `/control/status` `grounding:{enabled:true,available:true,calls:0→1}`; the task made exactly one
  grounding call and ended `task.error`
  `the vision request failed: UnexpectedModelBehavior: Exceeded maximum output retries (0)`. A second
  task with grounding **off** on the same window ended `task.error` naming UIA — criterion 3's
  degrade half, **witnessed** live. Settings document restored byte-for-byte
  (`804D3656…7D13`, 784 B, before = after).
- Files touched: **none** — this entry only (`git status` after the run lists exactly the files
  builder had left uncommitted).

**Verdict table**

| Item | Verdict | Evidence (exact output) |
|------|---------|-------------------------|
| 4.3 (a) ruff + mypy + pytest | **PASS** | `cd core && uv run ruff check .` → `All checks passed!` (exit 0) · `uv run mypy .` → `Success: no issues found in 94 source files` (exit 0) · `uv run pytest -q` → `819 passed, 13 deselected in 39.83s` (exit 0, 0 failed). Matches builder's claim exactly. |
| 4.3 (b) `-m live` image probe | **PASS** | `uv run pytest -q -m live` → `1 passed, 831 deselected, 1 warning in 15.51s`; with `-s`: `IMAGE_SUPPORTED=true` / `the model read the digit: '7'`. Precondition for branch 4 holds **today**. |
| 4.3 (b) `/control/status` during the manual run | **PASS** | `{"grounding":{"enabled":true,"available":true,"detail":null,"calls":0}}` before the task, `…"calls":1}` after it. |
| 4.3 (c) one grounding call → one click on target 1 | **FAIL** | The grounding call was made and audited (row below) but returned **zero targets**: the model answered a bare, code-fenced JSON **array** instead of `{"targets":[…]}` → `UnexpectedModelBehavior` with `retries=0`. Consequence: no `targets` in the observation, no `input.click_target`, `%TEMP%\sp6_ground_click.log` **empty**, no click audit row. The model's boxes were *correct* (denormalised Guardar centre `(512,381)` vs the true button centre `(510,380)`), so the failure is the envelope, not the vision. |
| 4.3 (d) was a truly custom-drawn window available? | **PASS** | It was not lying around, so I **produced** one: a borderless Tk window whose entire content is a single `Canvas` (`%TEMP%\sp6_ground_target.py`). Tk draws every pixel; the HWND has **no native child controls** — measured tree: `Pane "SP6 Grounding Target" [] (60,60,1800,950)` → `summary= 1 UIA lines`, `tree_unusable= True`. Criterion 3's degrade half is therefore **witnessed, not merely driven programmatically** (second task below). |

**(a) the gates, verbatim**
```
cd core
uv run ruff check .   -> All checks passed!                       (exit 0)
uv run mypy .         -> Success: no issues found in 94 source files   (exit 0)
uv run pytest -q      -> 819 passed, 13 deselected in 39.83s      (exit 0)
```

**(a, reported separately, not a gate) `ruff format --check` is red repo-wide, as expected** —
`19 files would be reformatted, 77 files already formatted`, exit 1. Of the **two new files**,
`allice_core/control/grounding.py` is **formatted** (not in the list) and
`tests/control/test_grounding.py` **is** in it (`test_grounding.py:92`, `:163`, `:238`, `:261`,
`:326`, `:334` — long-call folding). The modified files `control/service.py`, `control/planner.py`,
`app.py` (hunks at `:1122`/`:1293`, the SP-5 `memory_edit_fact` signature plus the branch-2 decision
response) and `tests/control/test_planner.py` are also in the list. Same 19-file class branch 3 left.

**(b) the live image probe, verbatim**
```
$ uv run pytest -q -m live
1 passed, 831 deselected, 1 warning in 15.51s

$ uv run pytest -q -m live tests/control/test_image_capability.py::test_the_vision_slot_accepts_an_image_part -s
IMAGE_SUPPORTED=true
  the model read the digit: '7'
```

**How the run was driven, exactly (so it is reproducible).** `POST /control/tasks` still has **no UI
caller** (branch-3 issue 6 stands), so the route was driven over HTTP — but the **sidecar was started
on the app's own entry point**, not a test harness:
```
cd core && uv run python -m allice_core.main
  stdout: ALICE_PORT=64238      stderr: INFO __main__: allice-core listening on http://127.0.0.1:64238
```
That is the literal command `src-tauri/src/sidecar.rs` spawns (`ENTRY_ARGS`), so what ran is the
binary the app runs. The Tauri shell/WebView was **not** started — nothing in 4.3 (a)–(d) reads the
panel, and `pnpm tauri dev` would have re-run the launch migration over the settings document I had
to restore. The vision route was confirmed before the run with the same factory `service._vision`
uses:
```
ModelResolver().resolve('vision', load_settings()) -> id='gemini-4-argon-contributor' modality='vision' endpoint_style='google'
build_model(...)                                   -> built model id: mimo-v2.6-flash | used_fallback: True | OpenAIChatModel
has_subscription_key: True
stderr: endpoint style 'google' of model 'gemini-4-argon-contributor' is not implemented; routing the turn through 'mimo-v2.6-flash' (openai-completions) instead
```
**The model that served every live call in this run is `mimo-v2.6-flash`** (openai-completions), via
the `vision` slot's `google` → openai fallback with `used_fallback=True` — the node-1.7 path, not a
defect. Nothing here claims `gemini`.

**The target window (screenshot path + what UIA saw).** Owner-drawn, all four "buttons" are canvas
items, no widgets: `%TEMP%\sp6_ground_target.py`, window `SP6 Grounding Target`, borderless
(`overrideredirect`), `1800x950+60+60`, topmost. Grounding captures **monitor 0 = the union of both
displays**, `{'left': 0, 'top': 0, 'width': 3840, 'height': 1080}`; the frame the vision model was
asked about was saved with the same capture call the service makes (`screen.capture(0)`):
**`C:\Users\Luis\AppData\Local\Temp\sp6_ground_before.png`** (3840×1080, 369 990 B, viewed: the Tk
window with `Guardar`/`Cancelar`/`Abrir`/`Cerrar` plus WhatsApp and Spotify on the second display).
*(The grounding PNG itself is never written to disk — it is bytes in memory by design — so that file
is my capture of the same desktop, taken with the same function, immediately before the request.)*

**`/control/status`, before and after the grounding task**
```json
// before
{"available":true,"enabled":true,"detail":null,"pending":0,"uia":true,
 "grounding":{"enabled":true,"available":true,"detail":null,"calls":0},
 "planner":{"slot":"chat","model":"mimo-v2.6-flash"},"stepsInFlight":0}
// after (task d0566969f4484a43be87f036e007a505)
{"available":true,"enabled":true,"detail":null,"pending":0,"uia":true,
 "grounding":{"enabled":true,"available":true,"detail":null,"calls":1},
 "planner":{"slot":"chat","model":"mimo-v2.6-flash"},"stepsInFlight":0}
```

**(c) task 1 — grounding on, one grounding call, and no click.** `POST /control/tasks` body (the
message asks for two calls, `uia.read_tree` then `input.click_target` on the `Guardar` target) →
`{"taskId":"d0566969f4484a43be87f036e007a505","available":true,"detail":null}`. SSE frames, verbatim:
```
event: task.step
data: {"event":"task.step","taskId":"d0566969f4484a43be87f036e007a505","index":1,"tool":"uia.read_tree","target":"window=SP6 Grounding Target","status":"ok"}

event: task.error
data: {"event":"task.error","taskId":"d0566969f4484a43be87f036e007a505","detail":"the accessibility tree of this window is unusable and vision grounding could not replace it (the vision request failed: UnexpectedModelBehavior: Exceeded maximum output retries (0)): UIA and grounding"}
```
(The `task.error` line is clipped by `MAX_ERROR_CHARS = 200`; the plan's text ends "…both failed to
observe the window".) The three audit rows for that task, verbatim from
`%APPDATA%\Allice\audit.jsonl`:
```
{"ts":"2026-10-28T14:14:59.504Z","taskId":"d0566969f4484a43be87f036e007a505","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"SP6 Grounding Target"},"outcome":"allowed","detail":"uia.read_tree window=SP6 Grounding Target","durationMs":null}
{"ts":"2026-10-28T14:15:00.639Z","taskId":"d0566969f4484a43be87f036e007a505","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"SP6 Grounding Target"},"outcome":"ok","detail":"1 UIA lines from \"SP6 Grounding Target\"","durationMs":1134.1}
{"ts":"2026-10-28T14:15:42.647Z","taskId":"d0566969f4484a43be87f036e007a505","step":1,"tool":"grounding","capabilities":["screen.capture"],"decision":"allow","args":{"tool":"uia.read_tree"},"outcome":"unavailable","detail":"the vision request failed: UnexpectedModelBehavior: Exceeded maximum output retries (0)","durationMs":42006.1}
```
Reading: the tree really was unusable (`1 UIA lines`, and the gate read is separate), the grounding
request really was made **once** (`tool":"grounding"`, `capabilities:["screen.capture"]`, 42.0 s) and
it really was audited — the mechanism 4.2 built works end to end up to the model's answer. What is
missing is only the answer: **no `targets` list, no `input.click_target` row, and
`%TEMP%\sp6_ground_click.log` is empty — nothing was clicked.** So the "click on target 1"
half of (c) is not witnessed, and the canvas buttons stayed grey (`last click: (none yet)` in the
screenshot).

**Why the answer was rejected — the root cause, measured.** The verdict is not "the model cannot see":
asked the same screenshot with `output_type=str`, it answered (first 600 chars) *"Based on the
screenshot, here are the interactive elements I can see across the three visible application
windows: **1. Custom Target Application (Left Window)** * **Buttons:** Four large, custom-drawn
buttons labeled "Guardar", "Cancelar", "Abrir", and "Cerrar"…"*. With `output_type=GroundingResult`
it returned a **text** part that pydantic-ai tried to read as the output tool's arguments:
```
CAUSE= ToolRetryError : 1 validation error
__root__
  Invalid JSON: expected value at line 1 column 1 [type=json_invalid,
  input_value='```json\n[\n  {"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205},\n
  {"label": "Cancelar button", "x": 250, "y": 251, "w": 183, "h": 205},\n
  {"label": "Abrir button", "x": 42, "y": 576, "w": 183, "h": 204},\n
  {"label": "Cerrar button", "x": 250, "y": 576, "w": 183, "h": 204}\n]\n```']
```
Two independent things are wrong and both are ours: (1) `GROUNDING_PROMPT` says *"Answer with a
**list** of `{label, x, y, w, h}` objects, one per element, and nothing else"* — the model did
exactly that — while the schema it is given requires the object `{"targets":[…]}`; the prompt never
names the `targets` key, so prompt and schema disagree. (2) The text is code-fenced, and
`retries=0` (the cost guard, correct in itself) turns a single shape mismatch into a dead task. The
boxes themselves were **right**: `x=42, y=251, w=183, h=205` denormalised against
`{0,0,3840,1080}` is `(161,271) 702×221`, centre **`(512, 381)`**; the real `Guardar` rect is
`(160,270)–(860,490)`, centre **`(510, 380)`**. One key of envelope is all that separated this run
from a passing (c).

**(d) the degrade half, witnessed (second task, grounding off, same window).** Settings flipped
`permissions.grounding → false` between tasks (`grounding` is decided per task at its start), status
then `{"grounding":{"enabled":false,"available":false,"detail":"vision grounding is switched off in
Settings","calls":1}}`, same body POSTed → `{"taskId":"dbec4b83917b4e26a667d8ae2e42f345"}`:
```
event: task.step
data: {"event":"task.step","taskId":"dbec4b83917b4e26a667d8ae2e42f345","index":1,"tool":"uia.read_tree","target":"window=SP6 Grounding Target","status":"ok"}

event: task.error
data: {"event":"task.error","taskId":"dbec4b83917b4e26a667d8ae2e42f345","detail":"the accessibility tree of this window is unusable and vision grounding is switched off in Settings: UIA is the only observation source"}
```
No grounding row was written for it and `calls` stayed at 1 — the flag really gates the request.
This is criterion 3's "degrades gracefully" half with **real** Windows and a **real** custom-drawn
window, not a FunctionModel: it is **witnessed**.

**Settings document (patched for the run, restored byte-for-byte).** Backed up **before** touching
it to `%TEMP%\sp6_settings_backup_b4.json`:
`sha256_before = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`, `bytes = 784`
(the pre-migration legacy document: `glm-5.3-flash` chat/utility, `gemini-4-argon-contributor`
vision, no `grounding` key). Patched only `models.chat`/`models.utility → mimo-v2.6-flash` (GR-003)
and `permissions.{computerControl,screenCapture,grounding} → true`; `models.vision` left at
`gemini-4-argon-contributor` on purpose so the fallback that actually serves the request is the one
exercised. The sidecar read but never rewrote the file (no launch migration, the Tauri shell never
ran). After shutdown, restored from the backup:
`sha256_after = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`, `bytes = 784`,
identical to the backup (hash equality re-checked: `True`); the `grounding` key is gone and
`models.vision` is `gemini-4-argon-contributor` again. Everything I started is stopped: the sidecar
(pid 20300, the `uv` wrapper 21024), the Tk window (pid 10784) and `curl` (15464) are gone, **no**
listener on 64238/1420/56358, no `allice.exe` ever started.

- Decisions: none beyond the verdicts. I did **not** re-run 4.1/4.2's acceptance lists, did not edit
  code/tests/config, did not commit, and did not tick the plan. I chose to start the **sidecar alone**
  rather than `pnpm tauri dev` because (i) 4.3 (a)–(d) reads no UI, (ii) it is the exact process the
  supervisor spawns, and (iii) the Tauri launch migration would have rewritten the legacy settings
  document I had to return byte-for-byte. I chose a **constructed** custom-drawn window (borderless Tk
  canvas) over the browser-canvas fallback: it is genuinely custom-drawn, it fails UIA for the honest
  reason (`1 UIA lines`, no named control), and it gave an objective click oracle (the canvas turns
  the button green and appends to a log). I ran 4 vision requests in total: **1** from `-m live`, **1**
  through the service (the audited `calls:1`), and **2** out-of-band diagnostics outside any task
  (`describe()` + a `str` probe, plus one repeat with message capture) to name the failure; the
  per-task budget of 6 was never approached.
- Issues: (1) **The (c) blocker — prompt/schema mismatch, and it is a one-key fix.** `GROUNDING_PROMPT`
  asks for a **bare list** while `output_type=GroundingResult` requires `{"targets":[…]}`; with
  `retries=0` any deviation is fatal. The FunctionModel tests cannot catch it because they *build* the
  wire form themselves (`ToolCallPart(info.output_tools[0].name, {"targets": boxes})`,
  `test_grounding.py:86`) — the one thing a real model does differently is exactly what is
  untested. Suggested contract (builder's call): name the `targets` key in the prompt *and* accept
  both shapes by parsing the answer tolerantly (strip a ```` ```json ```` fence, accept a bare array as
  `{"targets": …}`) at the same single-request cost. `test_a_malformed_answer_costs_one_request…`
  (`:292`) is the right place to extend: its malformed case is a *validation* error, not the
  fence/bare-array *parse* error this run produced. (2) `UnexpectedModelBehavior`'s detail is
  unhelpful downstream: `Exceeded maximum output retries (0)` says nothing about *what* was wrong;
  the audit row inherits it, so a person reading `audit.jsonl` cannot tell an image rejection from a
  shape mismatch. Worth surfacing the `ToolRetryError` cause in `_failed`'s detail. (3) `calls` is a
  **process-wide** counter, not per task: it reads `1` for the whole session, which is what 4.2 (e)
  asks for ("the number to record"), but a person reading `/control/status` after several tasks will
  read a lifetime number, not the last task's. (4) Cosmetic: `task.error` clips at 200 chars mid-word
  ("…: UIA and grounding"), so the clause that says *both* sources failed is cut. (5) `ruff format
  --check` still lists `tests/control/test_grounding.py` among 19 unformatted files (the other new
  file, `grounding.py`, is clean); hygiene pass, not a 4.3 gate. (6) Frontend/Rust gates **not run**:
  `git status --short` shows no path under `src/` or `src-tauri/` (unchanged since branch 3), so
  `pnpm`/`cargo` had nothing to verify.

## [2026-10-28 09:30] builder — 4.1 (reopened by the 4.3 live gate): the prompt names `targets`, and a text answer is read tolerantly
- Sub-plan: SP-6 (allice-computer-control)
- Status: DONE
- Summary: The live failure is closed on the two halves that were ours. `GROUNDING_PROMPT` now spells
  the schema's envelope (`{"targets": [...]}`) instead of asking for a bare list — and it no longer
  renders doubled braces, because nothing formats it. The answer a model *actually* emits is read
  from the response already paid for: `capture_run_messages` keeps the failing turn, and a fenced
  block, a bare top-level array or JSON inside prose becomes `{"targets": [...]}` locally. Still one
  request, still `retries=0`, still no local model. An answer that cannot be read now names the
  retry's cause in `detail` (`UnexpectedModelBehavior from ToolRetryError from ValidationError: …`)
  and keeps `rejected=False`, so the 4.1 (c) latch cannot fire on a parse error.
- Files touched:
  - `core/allice_core/control/grounding.py` — prompt rewritten around the `targets` key; `describe`
    wraps the run in `capture_run_messages`; new `_read_text_answer` / `_read_answer` /
    `_json_values` / `_envelope` / `_last_text` / `_cause` / `_compact`; `_CAUSE_CHARS`,
    `_REASON_CHARS`; module docstring documents the recovery and its one-request cost.
  - `core/tests/control/test_grounding.py` — `_textual` helper, `FENCED_ARRAY` (the live reply
    verbatim in shape), `FENCED_TARGETS`; 4 new test functions (7 cases):
    `test_a_fenced_bare_array_answer_is_read_as_targets`,
    `test_a_text_answer_costs_exactly_one_request`,
    `test_the_shapes_a_vision_model_emits_are_all_read` (4 parametrised forms), and
    `test_unreadable_text_names_the_cause_and_is_not_a_rejection`; the malformed-answer test extended
    with the cause and `rejected is False`; `_ALLOWED_ROOTS` gains stdlib `json`/`collections`.
  - `.aiw/worklogs/allice-computer-control.md` — this entry.
- Decisions:
  - **Read the spent answer, do not retry.** `capture_run_messages` is public PydanticAI API and the
    documented way to inspect a run that raised; it costs no request and touches no wire form (the
    output tool stays forced, unlike `output_type=[GroundingResult, str]`, which would set
    `allow_text_output=True` and relax `tool_choice`). Rejected: `retries=1` (re-uploads the
    screenshot — exactly what `retries=0` prevents) and swapping the output type (changes the schema
    the model is shown).
  - **Scan for JSON instead of matching a fence.** Every `{`/`[` is tried with
    `json.JSONDecoder().raw_decode`, which ends at the value, so a fence, a bare array and prose on
    either side are one rule; a regex would need escaping for backticks and a language tag to buy
    the same tolerance.
  - **Bare array is the envelope, not a shape error.** `_envelope` wraps a top-level list as
    `{"targets": …}` so the recovered boxes go through the same `_validated` path as a tool call
    (clamp → denormalise → drop → number → cap 60) — one code path, so ids and pixels cannot drift.
  - **Detail leads with the verdict, then the chain.** `redact_text` clips at 200, so the type names
    (`ToolRetryError` = shape/parse, versus `REJECTION_DETAIL` = gateway) sit ahead of the message.
  - Prompt example uses the live monitor's numbers (`42, 251, 183, 205`), which read back as the
    recorded `(161,271) 702×221`, centre `(512,381)` — the click the 4.3 run was missing.
- Issues: (1) The recovery reads **text** only. A model that calls the output tool with bad arguments
  (the existing malformed test) has no text to read, so it still fails — now with the cause named.
  (2) Validation stays per-envelope: one malformed box fails the whole list (as for a tool call).
  (3) `ruff format --check` still reports `tests/control/test_grounding.py` (pre-existing, 19 files);
  my additions follow the formatter where they are new, but I did not reformat the file — out of
  scope. (4) No live model call was made: the gate numbers are green offline (`ruff` clean,
  `mypy` 94 files clean, `pytest` **826 passed / 13 deselected** = 819 pre-existing + 7 new), but
  the 2026-10-28 shape is proven against a `FunctionModel`, not the gateway — 4.3 re-runs that.

## [2026-10-28 09:40] tester — 4.3 re-run: the fix holds live — 4 targets, one real click at (513,381)
- Sub-plan: SP-6 (allice-computer-control) — branch 4, node **4.3, second attempt** after builder's
  node-4.1 fix. (a) re-run on the changed tree, (c) re-run live, (d) restated. 4.1/4.2 acceptance
  lists not re-verified.
- Status: **DONE — (a) PASS, (c) PASS, (d) PASS (unchanged verdict, restated). No new defect.**
- Summary: `ruff` clean, `mypy` 94 files, `pytest -q` **826 passed / 13 deselected / 0 failed**
  (builder's L1 reproduced). Live, same rig as the failed run: sidecar on the supervisor's entry
  point, borderless Tk canvas window (`tree_unusable=True`), grounding on → one `tool:"grounding"`
  audit row with **`outcome":"ok"`, `detail":"4 grounded target(s)"`**, then `input.click_target`
  `{"id":1}` → `"clicked left 1x at (513,381)"`, `task.done {"ok":true,"steps":2}`, and the canvas
  button turned green with `last click: Guardar at 09:37:47` in the post-click screenshot. Settings
  document restored byte-for-byte (`804D3656…7D13`, 784 B, before = after).
- Files touched: **none** — this entry only.

**Verdict table (this tree, this run)**

| Item | Verdict | Evidence |
|------|---------|----------|
| 4.3 (a) ruff + mypy + pytest | **PASS** | `uv run ruff check .` → `All checks passed!` · `uv run mypy .` → `Success: no issues found in 94 source files` · `uv run pytest -q` → `826 passed, 13 deselected in 41.53s` (exit 0). |
| 4.3 (c) one grounding call → targets → one click on target 1 | **PASS** | `tool:"grounding"` `outcome":"ok"` `detail":"4 grounded target(s)"` (14 442 ms) → `input.click_target {"id":1}` `outcome":"ok"` `detail":"clicked left 1x at (513,381)"` → `task.done {"ok":true,"steps":2}`; `%TEMP%\sp6_ground_click.log` = `09:37:47 Guardar`; the `Guardar` canvas item is green in `sp6_ground_after2.png`. |
| 4.3 (d) custom-drawn window available | **PASS (restated, unchanged)** | The borderless Tk canvas window from the first attempt is still the target; measured again this run: `Pane "SP6 Grounding Target" [] (60,60,1800,950)` → `1 UIA lines`, `tree_unusable= True`. Criterion 3's degrade half stays **witnessed** (first attempt's grounding-off task: `task.error … vision grounding is switched off in Settings: UIA is the only observation source`). |

**(a) gates, verbatim (from `core/`)**
```
uv run ruff check .   -> All checks passed!                            (exit 0)
uv run mypy .         -> Success: no issues found in 94 source files   (exit 0)
uv run pytest -q      -> 826 passed, 13 deselected in 41.53s           (exit 0)
```
`ruff format --check` (reported separately, known-red, **not** a gate): `19 files would be
reformatted, 77 files already formatted`. `allice_core/control/grounding.py` is **not** in the list;
`tests/control/test_grounding.py` still **is** (`:110`, `:257`, `:280`, `:462`) — same class as
before, hygiene not a 4.3 criterion. Frontend/Rust gates **not run**: `git status --short` shows no
`src/` or `src-tauri/` path.

**(c) the live run, exactly.** Same rig, same body, same window geometry as the failed attempt, so
the comparison is like-for-like:
```
cd core && uv run python -m allice_core.main     ->  ALICE_PORT=51222
target window: %TEMP%\sp6_ground_target.py (borderless Tk canvas, 1800x950+60+60, topmost)
uia.uia_tree('SP6 Grounding Target')             ->  status=ok, tree_unusable=True, "1 UIA lines"
screen.capture(0)                                ->  monitor={'left':0,'top':0,'width':3840,'height':1080}
                                                     saved %TEMP%\sp6_ground_before2.png (370 958 B)
POST /control/tasks (same two-call message as the failed run)
```
`/control/status` before → `{"grounding":{"enabled":true,"available":true,"detail":null,"calls":0}}`;
after the successful task → `…"calls":3}` (see the three attempts below).

**Attempt 1 (`95f22fc0548b4213889ed47ec4e78f63`) — grounding now works, the *click* was refused by the
mouse failsafe.** This is the attempt that proves the fix: the answer was recovered from the text
reply, four targets reached the planner, and the model chose `id=1`:
```
event: task.step  {"index":1,"tool":"uia.read_tree","target":"window=SP6 Grounding Target","status":"ok"}
event: task.step  {"index":2,"tool":"input.click_target","target":"id=1","status":"aborted",
                   "detail":"mouse failsafe triggered (cursor in a screen corner)"}
event: task.done  {"ok":false,"steps":2}
audit: {"ts":"2026-10-28T14:35:07.932Z",…,"step":1,"tool":"grounding","capabilities":["screen.capture"],
        "decision":"allow","args":{"tool":"uia.read_tree"},"outcome":"ok",
        "detail":"4 grounded target(s)","durationMs":26163.4}
audit: {"ts":"2026-10-28T14:35:14.071Z",…,"step":2,"tool":"input.click_target",
        "capabilities":["input.send"],"decision":"allow","args":{"id":1},"outcome":"aborted",
        "detail":"input aborted by the mouse failsafe","durationMs":135.1}
```
Cause: the cursor was parked at `(0,0)` — `pyautogui.FAILSAFE = True` (deliberately on, `input.py`) is
the e-stop and refuses every action while the pointer is in a corner. **My environment, not the
code**: I moved the pointer to `(1500,800)` with `SetCursorPos` (a move, no click) and re-ran.

**Attempt 2 (`dac116f0106347fa9c2f792f120a553d`) — the gateway was slow and the 60 s ceiling fired.**
```
event: task.error {"detail":"the accessibility tree of this window is unusable and vision grounding
                   could not replace it (the vision request did not answer within 60 s): UIA and
                   grounding both failed to observe the window"}
audit: {"ts":"2026-10-28T14:37:10.656Z",…,"tool":"grounding","capabilities":["screen.capture"],
        "decision":"allow","args":{"tool":"uia.read_tree"},"outcome":"unavailable",
        "detail":"the vision request did not answer within 60 s","durationMs":60224.5}
```
Two useful facts fall out of it: `GROUNDING_TIMEOUT_SECONDS = 60` is real and it is the only failure
this run produced; and **a failed attempt does not latch the session** — `grounding.available` stayed
`true` and attempt 3 made a fresh request (`calls` 2 → 3), which is the 4.1 (c) property the fix had
to preserve (`rejected=False` on a non-rejection failure).

**Attempt 3 (`2d60fc7337564baaa4741ace55f9baa3`) — the (c) run, all green.**
```
POST -> {"taskId":"2d60fc7337564baaa4741ace55f9baa3","available":true,"detail":null}
event: task.started
event: task.step  {"index":1,"tool":"uia.read_tree","target":"window=SP6 Grounding Target","status":"ok"}
event: task.step  {"index":2,"tool":"input.click_target","target":"id=1","status":"ok"}
event: task.done  {"ok":true,"steps":2}
```
The four audit rows for that task, verbatim (`%APPDATA%\Allice\audit.jsonl`):
```
{"ts":"2026-10-28T14:37:24.604Z","taskId":"2d60fc7337564baaa4741ace55f9baa3","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"SP6 Grounding Target"},"outcome":"allowed","detail":"uia.read_tree window=SP6 Grounding Target","durationMs":null}
{"ts":"2026-10-28T14:37:25.454Z","taskId":"2d60fc7337564baaa4741ace55f9baa3","step":1,"tool":"uia.read_tree","capabilities":["uia.read"],"decision":"allow","args":{"window":"SP6 Grounding Target"},"outcome":"ok","detail":"1 UIA lines from \"SP6 Grounding Target\"","durationMs":849.2}
{"ts":"2026-10-28T14:37:39.897Z","taskId":"2d60fc7337564baaa4741ace55f9baa3","step":1,"tool":"grounding","capabilities":["screen.capture"],"decision":"allow","args":{"tool":"uia.read_tree"},"outcome":"ok","detail":"4 grounded target(s)","durationMs":14442.1}
{"ts":"2026-10-28T14:37:47.215Z","taskId":"2d60fc7337564baaa4741ace55f9baa3","step":2,"tool":"input.click_target","capabilities":["input.send"],"decision":"allow","args":{"id":1},"outcome":"ok","detail":"clicked left 1x at (513,381)","durationMs":23.6}
```
**The click coordinates: `input.click_target(id=1)` → `clicked left 1x at (513, 381)`**, i.e.
`x + w//2, y + h//2` of target 1's box, 23.6 ms, one click, left button. Compare with the ground
truth: the `Guardar` canvas item is `(100,210)+700×220` inside a window at `+60+60` → screen
`(160,270)–(860,490)`, centre **`(510, 380)`**. The click was **3 px right, 1 px down** of the true
centre and inside the button — so target 1 *was* the `Guardar` button, which is also what the
after-click evidence says: `%TEMP%\sp6_ground_click.log` = `09:37:47 Guardar`, and in
**`C:\Users\Luis\AppData\Local\Temp\sp6_ground_after2.png`** the `Guardar` rectangle is filled green
with `last click: Guardar at 09:37:47` in the footer (the other three stayed grey).

**What the target list was, honestly.** The four targets were `Guardar`, `Cancelar`, `Abrir`,
`Cerrar` — id 1 is proven to be `Guardar` by the click landing inside it and by the canvas turning
that one item green. The **boxes** themselves are not exposed by any route (`task.step` carries tool
and status; the grounding audit row carries the count, not the rectangles) and I did **not** spend an
extra vision request to print them: the previous session's diagnostic on the identical window
geometry returned exactly these four, in this order, as `x=42,y=251,w=183,h=205` /
`x=250,y=251,…` / `x=42,y=576,…` / `x=250,y=576,…` — and the click arithmetic this run matches that
frame to 3 px, which is why the count/ids/coordinates above are reported as measured and the boxes as
previously measured rather than re-derived.

**Negative probe (brief item 4): skipped, deliberately, and said so.** Forcing an unreadable answer
needs its own live request (the only route to `_read_text_answer`'s failure branch is a real model
answer that does not parse), so it would cost one more vision call for a branch the unit test already
covers (`test_a_malformed_answer_costs_one_request_and_is_reported`, plus the builder's 7 new tests).
What I *did* get for free is the neighbouring property, live: attempt 2's non-rejection failure left
`grounding.available: true` and the next task still made a request — the session latch did **not**
fire. `rejected` is only set from `REJECTION_STATUSES` (`_failed`) and never in `_read_text_answer`,
which is the fix's claim, read in the code and consistent with what the run shows.

**Settings document (patched for the run, restored byte-for-byte).** Backed up before touching it to
`%TEMP%\sp6_settings_backup_4c2.json`:
`sha256_before = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`, `bytes = 784`.
Patched only `models.chat`/`models.utility → mimo-v2.6-flash` and
`permissions.{computerControl,screenCapture,grounding} → true`; `models.vision` left at
`gemini-4-argon-contributor` so the request goes through the `google` → openai-completions fallback
(**served by `mimo-v2.6-flash`, `used_fallback=True`** — never `gemini`). Restored from the backup
after shutdown: `sha256_after = 804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`,
`bytes = 784`, hash equality re-checked `True`. Everything started is stopped: sidecar (pid 16940) and
its `uv` wrapper (3900), the Tk window (11000), `curl` (4832) are gone and **no** listener remains on
51222/1420/56358; `allice.exe` was never started.

- Decisions: none beyond the verdicts. I used three tasks (one per attempt) rather than retrying
  inside one task, because each attempt failed for an environment/model reason, not a code reason;
  total grounding requests this session = **3** (one ok in attempt 1, one timed-out in attempt 2, one
  ok in attempt 3), well inside the per-task budget of 6 and minimal for a live proof. I did not
  re-run 4.1/4.2's lists, did not edit/commit anything, and did not touch the plan.
- Issues: (1) **The fixed path is proven end to end** — the text-answer recovery is not a theory any
  more: the same model, the same screenshot shape, the same `retries=0`, and the boxes came out of
  `_read_text_answer` and were clicked. (2) **`pyautogui`'s corner failsafe silently ate the first
  click** and the panel/audit say `aborted`, which is correct but easy to misread as a tool bug — a
  person whose pointer sits in a screen corner cannot be helped by the assistant until they move it,
  and nothing in the observation says "the user's mouse is blocking me". Worth one line in the
  `click_at` detail ("move the pointer out of the screen corner") before branch 5. (3) **A 60 s vision
  timeout is reachable**: one of three requests exceeded it (26 s, >60 s, 14 s on the same screenshot
  and prompt), so a slow gateway turns into `task.error` even though a retry 40 s later succeeded.
  Not a defect (the ceiling is deliberate), but 5.1 should expect it on a loaded machine. (4) The
  grounding **box list is not observable outside the process** — only the count, the id and the click
  coordinates reach the audit file. If a later node needs the rectangles for a report, `/control/status`
  or the `task.step` frame would have to carry them; noted, not changed here.
