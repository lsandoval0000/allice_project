# Worklog: model providers (GR-007)

## 2026-10-27 — PRP 002 provider foundation (branch dev_o)

- Core: `llm/providers.py` (registry, `ALLICE_*` key vars), `llm/keys.py` (env > keychain, lazy
  `keyring`, `redact()`), `llm/factory.py` (dispatch; opencode unchanged, others raise
  `ProviderNotAvailableError`), `ModelResolver.resolve_slot()` (kept `resolve()` as is so opencode
  tests are untouched), `config.py` (`models.providers`, `providers.<id>`, mistyped sections
  repaired, never fatal), `app.py` (`/providers` GET/PUT/DELETE, `backend.status` by chat provider,
  CORS methods + PUT/DELETE), agent redacts every provider key.
- `keys.NoKeyError` subclasses the opencode one so the agent's existing guard catches both.
- Key request model has no length constraint: a pydantic 422 would echo the key back.
- TS: `src/shared/providers.ts`; `settings.ts` schema/normalise/document; tests updated for the
  new `providers` section (8 store sets instead of 7).
- Biome: `PRPs/` excluded (it reformatted the markdown, turning `[ ]` into `[]`).

Deviation from the PRP: `keyring` is NOT added to `pyproject.toml` — the machine had no internet
(DNS failure to PyPI). `keys._backend()` imports it lazily; mypy override added. TODO when online:
add `"keyring>=25"` to dependencies, `uv lock`, check `uv tree --python-platform windows` (pywin32-ctypes).

Incident: a `git checkout pyproject.toml uv.lock` during that attempt reverted PRP 001's
uncommitted dependency changes; re-applied with the same script and relocked offline (identical
diff, onnxruntime-gpu on windows / onnxruntime on macos).

Gates (macOS): ruff clean · mypy 1 pre-existing (stt.py:189) · pytest 431 passed + 1 pre-existing
(Kokoro prefetch) · pnpm lint/typecheck clean · pnpm test 19 files / 286 tests.
Smoke: real core with `ALLICE_OPENROUTER_API_KEY` → `/providers` shows `env`, key absent from body;
`PUT` → 503 (no keyring), as designed.

2026-10-27 (later): network back — `keyring>=25` added and locked (windows pulls pywin32-ctypes;
onnxruntime split unchanged); mypy override for keyring removed. Gates unchanged.

## 2026-10-27 — PRP 003 cloud providers

- Adapters in `core/allice_core/llm/adapters/` (openrouter, openai, anthropic, gemini): each builds
  its own SDK client with the key Allice hands it (no ambient `OPENAI_API_KEY`/`GOOGLE_API_KEY`
  pickup — covered by a test), optional `http_client` for tests/timeouts.
- `catalog_fetch.py`: `fetch_catalog` → sorted unique `ModelInfo`; 401/404/502 with safe details
  (keys redacted, upstream body never echoed). Routes `GET /providers/{id}/models`,
  `POST /providers/{id}/test` (always 200).
- `RoutedModel.provider` added; reply footer `provider:id` for non-opencode. `RoutedModel.client`
  typed `Any` (three SDKs; only tests/diagnostics read it).
- Deps: `pydantic-ai-slim[...,google]` (google-genai). Runtime HTTP uses `httpx2` — `httpx` is
  only a dev dependency; the SDKs (openai 3.x, anthropic 2.x) are built on httpx2.
- Finding: anthropic 2.x sends the key as `Authorization: Bearer`; our model listing still sends
  `x-api-key` (documented header). Verify both against the real API with `-m live`.
- Tests: end-to-end streaming per provider over `httpx2.MockTransport`, listings (filters,
  pagination, Gemini key never in URL), error mapping, routes. `live` marker (deselected) with
  per-provider skips; default live models overridable via `ALLICE_LIVE_MODEL_<PROVIDER>`.

Gates (macOS): ruff clean · mypy 1 pre-existing · pytest 454 passed + 1 pre-existing ·
`-m live` 8 skipped (no keys here).

## 2026-10-27 — PRP 004 local providers

- `adapters/ollama.py` (OllamaModel over its `/v1` route; listing via `/api/tags` + `/api/show`
  capabilities, max 4 concurrent, embeddings dropped, a failed show ⇒ text model) and
  `adapters/lmstudio.py` (`/api/v0/models` types llm/vlm/embeddings, fallback `/v1/models`).
- `_local.py`: `TURN_TIMEOUT` (connect 2 s, read 300 s for cold models), `checked_root` (http/https
  only, tolerates a pasted `/v1`).
- `catalog_fetch`: local `ConnectError` ⇒ "X is not running at <url> …"; bad base URL ⇒ 400.
- Every provider now has an adapter; the "no adapter" guard tests remove one via monkeypatch.
- Live: local tests skip with the real "not running" message (no Ollama/LM Studio on this Mac).

Gates (macOS): ruff clean · mypy 1 pre-existing · pytest 466 passed + 1 pre-existing ·
`-m live` 10 skipped.

## 2026-10-27 — PRP 005 providers Settings UI

- `providersApi.ts`: loopback client for `/providers` (list, key PUT/DELETE, test, models) —
  never throws, port asked per call, errors from the core's redacted `detail` or the status code.
- `tabs/providers.ts`: a card per provider (state pill, enable switch, write-only key, base URL
  with http(s) validation, test, sync → `providers.<id>.catalog` in one save; opencode keeps
  `catalogSync`). The key field is cleared before the PUT resolves.
- `tabs/models.ts`: provider select + model select per slot (written together), `<optgroup>` by
  vendor over 40 entries, "Other id…" input, sensible default model on provider change.
- `keyStatus.ts`: header pill follows the chat provider via `GET /providers`, refreshed on
  `allice:providers-changed`. Rust `key_status` kept, unused by the UI.
- Chat window unchanged: `backend.status` and the `provider:model` footer already came from core.
- Tests: DOM proof that a key reaches only the PUT body (not the store, not the DOM), provider
  switch writes both fields, core-down still usable.

Gates (macOS): biome clean except pre-existing `SOURCE.md` · tsc clean · vitest 322 passed.
HUMAN checks: card look on Mac/Windows; real keychain save → restart → still configured; sync +
turn with OpenRouter and with a running Ollama.

## 2026-10-27 — Failed turns: timeout, one retry, plain errors

- Live finding (Gemini free tier): `gemini-3.8-flash` answered 503 "high demand"; one UI turn
  was left as an empty bubble. Cloud turns had no overall deadline.
- `agent.py`: whole-turn deadline (cloud 120 s, local 330 s); one retry on
  unavailable / rate-limit / server errors, only before any text was shown (honours
  `Retry-After` up to 5 s); quota errors are not retried. Failures read as a sentence
  ("Google Gemini is overloaded … pick another model in Settings → Models"), still redacted.
- `chat.ts`: an error on a reply with no text fills that bubble (keeps the model footer); partial
  text keeps the separate error bubble.

Gates (macOS): ruff clean · mypy 1 pre-existing · pytest 486 + 1 pre-existing · vitest 324.
