# Sub-Plan: Model Catalog â€” `mimo-v2.6-flash` as the seeded and default model, with a GR-002-conformant sync
> Slug: allice-model-catalog Â· Parent index: .aiw/global-plan.md Â· Status: Done Â· Created 2026-10-27

## Why
Settings â†’ Models lists 23 models and none of them is `mimo-v2.6-flash` â€” the model every live verification run in this repo actually uses (GR-003). The user wants **chat, vision and utility all answered by `mimo-v2.6-flash`**, and the catalog the app pulls *and saves* to contain it. Today it cannot: the model is absent from the bundled seed, the three slot defaults point elsewhere, the persisted document keeps those defaults forever, and the sync request is the one opencode-go call that does not carry GR-002's headers.

## Success Criteria
- [ ] Both catalog sources (TS `DEFAULT_CATALOG`, Python `DEFAULT_CATALOG`) hold **24** entries with `mimo-v2.6-flash` at index 13 (`{modality: "text", endpointStyle: "openai-completions"}`), in the same order, and the parity test compares the 24-tuple.
- [ ] `MODEL_DEFAULTS` is `{chat: "mimo-v2.6-flash", vision: "mimo-v2.6-flash", utility: "mimo-v2.6-flash"}` in `src/shared/settings.ts` and in `core/allice_core/config.py`.
- [ ] An existing settings document whose `models` trio is exactly the legacy trio (`glm-5.3-flash` / `gemini-4-argon-contributor` / `glm-5.3-flash`) is migrated to mimo Ã—3 on the **next app launch**, in exactly **one** write, and the write is not repeated on the following launch; a document with any customised slot is left **untouched and unwritten**.
- [ ] Settings â†’ Models shows `mimo-v2.6-flash` in all three pickers, the option list contains it once, and no copy claims that a seed-known id will fail (`describeModel` distinguishes "in the bundled seed, not in the synced catalog" from "unknown").
- [ ] The catalog-sync request carries `User-Agent: allice/1.0` and a page-lifetime-stable `x-opencode-session`, mirroring `core/allice_core/llm/opencode.py:62-63`, pinned by a unit test that inspects the request the fetch stub receives.
- [ ] The Models tab has a working **"Clear synced catalog"** control, so the Catalog card's "takes precedence until it is cleared" sentence is true and the bundled seed (which now contains mimo) is reachable when a synced cache shadows it.
- [ ] Gates green: `pnpm biome check .`, `pnpm exec tsc --noEmit`, `pnpm vitest run` (**330 tests / 22 files** baseline plus the new tests), `cargo test` (**60**, unchanged â€” no Rust file changes), and in `core/`: `uv run ruff check .`, `uv run mypy .`, `uv run pytest -q` (**398 passed / 5 deselected** baseline plus the new tests).
- [ ] A live chat turn on the reference machine names `mimo-v2.6-flash` in `reply.start.model` with **no** `is not a known opencode-go model â€¦ falling back` warning in the sidecar log, and `GET /health` reports mimo for all three slots.

## What
- **Seed**: one new entry in the frozen 24-model list, in both languages, at the same index. Inserted **after `mimo-v2.6-pro`** so the mimo family stays contiguous and the parity tuple stays trivially comparable. `modality: "text"`, `endpointStyle: "openai-completions"` â€” the reasoning for `text` is in "The metadata decision" below and is **not** a claim that mimo rejects images.
- **Defaults**: chat, vision and utility all become `mimo-v2.6-flash`, in `src/shared/settings.ts` and `core/allice_core/config.py`. Consequence, stated plainly: the Google-style fallback in `core/allice_core/llm/opencode.py:184-197` now reroutes an unimplemented route through **mimo** instead of `glm-5.3-flash`, and `core/allice_core/llm/resolver.py:21 DEFAULT_MODEL` becomes mimo. Both are single-default consequences, not new behaviour.
- **Migration**: a pure `migrateModelDefaults(settings)` in `src/shared/settings.ts`, applied inside `loadSettings()`'s `kind: "ok"` branch, persisted once through the existing `persistSettings`. It is the only way the *persisted* trio changes: `normaliseSettings` keeps any explicit string (`:315-319`), so editing `MODEL_DEFAULTS` alone would leave every existing document on the old values.
- **Sync conformance**: `User-Agent` + `x-opencode-session` on `fetchLiveCatalog`'s only request, from constants that mirror the Python ones, with one test that pins the exact header map.
- **Escape hatch**: a "Clear synced catalog" button that writes `models: []` and `syncedAt: null` (leaving `autoSync` / `autoSyncIntervalHours` alone) and re-renders, so `activeCatalog()` falls back to the seed.
- **Copy**: the Catalog card no longer hard-codes a model count, and `describeModel` stops telling the user a seed-known model will fail.

### The metadata decision (evidence, not a guess)
The catalog schema **cannot** express "text and vision" for one id: `model_modality` is `Literal["text", "vision"]` / `type ModelModality = "text" | "vision"` (`core/allice_core/llm/catalog.py:32`, `src/shared/catalog.ts:24`), one value per entry, and both validators coerce anything else â€” including a list â€” to `"text"` (`catalog.py:56-60`, `settings.ts:284-296`, `catalogSync.ts:108-117`). Widening the union would touch the Pydantic model, both coercers, the sync mapper, the parity test and the badge logic, only to encode one model's uncertainty.

What `modality` actually drives, read in the repo:
- the picker label suffix `Â· vision` (`tabs/models.ts:37`),
- the `describeModel` text `${endpointStyle} Â· ${modality}` (`:72`),
- three tests (`catalog.test.ts:85`, `models.test.ts:15-21`, `catalogSync.test.ts:103,113-122`).
It does **not** filter anything: `pickerOptions` maps the whole catalog for every one of the three pickers (`models.ts:34-43`, `:96-100`), `ModelResolver.resolve` switches on `endpoint_style` only (`resolver.py:45-56`), and `build_model` never reads `info.modality` (`opencode.py:161-197`). And only `"chat"` is ever resolved today (`agent.py:125`); the vision and utility slots are surfaced by `/health` (`app.py:485-489`) and consumed by nothing.

Nothing in this repository states whether `mimo-v2.6-flash` accepts images: the endpoint publishes `{id, object, created, owned_by}` and no capabilities (`catalogSync.test.ts:56-62`, and the SP-1 worklog's note that "the live endpoint still publishes only `created,id,object,owned_by`"), and every recorded use of the model is a **text** turn. So the two honest options were:
- `modality: "vision"` â€” passes `catalog.test.ts:85` unchanged, but **asserts an image capability we have no evidence for**, and would badge it in a picker whose doc comment promises only an advisory hint.
- `modality: "text"` â€” withholds the claim. Nothing routes or filters on it, so the behavioural cost is zero; the visible cost is that the vision slot shows `openai-completions Â· text` and no `Â· vision` badge.

**Decision: `text`.** `catalog.test.ts:85` therefore changes from "the vision default carries vision modality" to "every default id resolves in the seed" plus "the seed still carries the vision hint where it is known" (`gpt-6-luna`, `claude-haiku-5-5`, `gemini-4-argon-contributor`, `grok-4.7`), with a comment recording why. If a later sub-plan needs real image input through mimo, the only acceptable evidence is a real image request â€” that is SP-6/SP-7's decision, named under Risks, not pre-empted here.

### How the three slots are guaranteed to end up on mimo
1. **Fresh documents** â€” `defaultSettings()` builds from `MODEL_DEFAULTS`, so a new install is mimo Ã—3.
2. **The user's existing document** â€” read on disk this pass (`%APPDATA%\Allice\settings.json`): `models = {chat: glm-5.3-flash, utility: glm-5.3-flash, vision: gemini-4-argon-contributor}`, i.e. **exactly the legacy trio**, and `opencode.catalog = {models: [], syncedAt: null, â€¦}`. The trio rule migrates all three in one write on the first launch of the new build.
3. **Pickable at all** â€” the id is in the seed, and the resolver's order is active catalog â†’ bundled seed â†’ modality default (`resolver.py:42-68`), so mimo resolves even with an **empty** cache. This is what retires GR-003's precondition ("mimo is NOT part of the bundled default, so sync first").
4. **A stale synced cache cannot hide it from inference** â€” the resolver still finds mimo in the seed; the picker would label it "(not in the active catalog)" until a sync or the new "Clear synced catalog" â€” which is why that control is in scope.
5. **Observed** â€” the document on disk, `GET /health` (mimo Ã—3), the three pickers, and a real turn's `reply.start.model`.

### The migration rule, and the rule that was rejected
Applied only when **all three** slots equal the legacy trio:

```ts
export const LEGACY_MODEL_DEFAULTS = {
  chat: "glm-5.3-flash",
  vision: "gemini-4-argon-contributor",
  utility: "glm-5.3-flash",
} as const;

export function migrateModelDefaults(settings: Settings): { settings: Settings; changed: boolean }
```

- **Why whole-trio, not per-slot**: a per-slot rule cannot be one-shot without a marker key, because after the rewrite any *later* re-selection of the old literal matches again â€” a user who deliberately re-picks `glm-5.3-flash` would be overridden at the next boot, which breaks the pickers' promise that what you choose is what is saved. Requiring the whole trio makes the migration **one-shot by construction** (after the rewrite the trio is mimo Ã—3, which no longer matches), needs **no new document key**, and needs nothing from Rust or Python.
- **Cost**: a document where only one slot was ever changed is not migrated â€” the other two keep the old values until the user touches the pickers. That is the accepted trade and is stated in the node's `accept:` rather than papered over.
- **Risk accepted**: a user who *deliberately* chose all three legacy ids before this build is indistinguishable from one who never chose. Their values are switched to mimo once; they can set them back, and the re-set survives because the trio no longer matches.

## Context & References

### Documentation & References
```yaml
# MUST READ â€” include these in context window

- file: src/shared/catalog.ts
  why: THE TS catalog. `ModelModality` (:24) and its "advisory, never enforced" doc (:19-23); `MODELS_ENDPOINT` (:34); the frozen seed (:42-68, header comment ":37 the 23 approved"); the mimo family at :57-59 â€” mimo-v2.6-flash goes immediately after :57; `bundledModelById` (:73-75); `activeCatalog` (:83-88) is the ONLY precedence decision â€” a non-empty synced cache wins, so a stale cache shadows the seed; `hasSyncedCatalog` (:91-95).

- file: core/allice_core/llm/catalog.py
  why: the Python twin. Module docstring ":3 same 23 entries, same order"; `ModelModality` (:32) + `MODALITIES` (:39); `ModelInfo` with `endpoint_style` aliased to `endpointStyle` (:54) and its coercers (:56-66); the seed (:69-98) with the same mimo family at :85-87; `active_catalog` (:108-114).

- file: core/tests/test_catalog.py
  why: the parity contract. `VENDORED_CATALOG` (:18-42) is a hand-maintained 23-tuple compared **in order** against `DEFAULT_CATALOG` (:45-49), with `len(...) == 23` asserted at :48. Editing one language without the other fails here; editing both out of order fails here too.

- file: src/shared/settings.ts
  why: `MODEL_DEFAULTS` (:30-34); `ModelSelection` (:52-57); `CatalogCache` (:117-123) â€” four keys, no "cleared" flag; `defaultSettings()` (:155-184) builds models from `MODEL_DEFAULTS` (:157); `modelListOr` (:271-299) validates a cached list; `normaliseSettings` (:302-357) â€” models at :315-319 use `stringOr`, i.e. any explicit string is kept, which is exactly why a defaults-only edit does not migrate a document; `settingsDocument` (:360-378) spreads `models` (:362) so no write code is needed for a new value; `loadSettings` (:462-524) â€” the `kind: "ok"` branch (:483-491) returns the parsed settings **without writing**, which is the seam the migration needs.

- file: src/main.ts
  why: :16-21 â€” "the chat window is the only window guaranteed to exist, so it owns the settings bootstrap"; it calls `loadSettings()` on every app launch. This is why a migration inside `loadSettings` runs at boot and not only when Settings is opened.

- file: src/pages/settings/session.ts
  why: `openSettingsSession` (:29-49) wraps `loadSettings` and `persist`; the settings window's only document entry point, so it inherits the migration for free.

- file: core/allice_core/config.py
  why: `MODEL_DEFAULTS` (:50-54) â€” the three literals that must equal the TS ones; `ModelSelection` (:76-90) with `_non_empty_or_default` (:85-90), so an explicit id in the document is kept and an empty/typed-wrong one falls back to the (new) default.

- file: core/allice_core/llm/resolver.py
  why: the resolution order that makes the seed authoritative when the cache is empty: active catalog (:45-47) â†’ bundled seed (:49-56) â†’ `MODEL_DEFAULTS[modality]` with a warning (:58-68). `DEFAULT_MODEL` (:21) is `MODEL_DEFAULTS["chat"]`.

- file: core/allice_core/llm/opencode.py
  why: `USER_AGENT = "allice/1.0"` and `SESSION_HEADER = "x-opencode-session"` (:62-63), `session_id()` = one `uuid4` per sidecar process (:73-76), `_headers` (:107-108) â€” the shape the TS side must mirror. The Google-style fallback (:184-197) is what silently re-routes today's `gemini-4-argon-contributor` vision default through `MODEL_DEFAULTS["chat"]`; after this change that fallback target is mimo.

- file: core/allice_core/agent.py
  why: :125 is the only `model_provider("chat")` call in the codebase â€” proof that the vision and utility slots are not consumed by any inference path today, which is why tagging mimo `text` cannot change a request.

- file: core/allice_core/app.py
  why: `/health` reports the three slot ids (`:485-489`, `HealthModels` at :109-114) â€” the cheapest live observation of "all three are mimo".

- file: src/pages/settings/tabs/catalogSync.ts
  why: the sync. `MODELS_ENDPOINT` re-declared at :24 (duplicate of `catalog.ts:34`); `SYNC_CONNECT_TIMEOUT_MS` (:27); `FetchInit` (:36-40) already accepts `headers`; `fetchLiveCatalog` (:226-251) â€” the request at :232-235 sends **only** `accept` + `connectTimeout`; `mapModelsPayload` (:167-223) keeps every id (no allow-list, no cap, no modality filter) and throws only when the result is empty (:216-218); `syncCatalog` (:269-300) writes the whole `opencode` section in one `session.persist` (:284-294).

- file: src/pages/settings/tabs/catalogSync.test.ts
  why: the test harness to extend. `FetchLike` (imported at :11) is a two-argument function and the `respond()` helper (:48-54) ignores `init`, so a header test needs its own stub that captures `init`; `DEFAULT_CATALOG` length pinned at :190; `LIVE_PAYLOAD` (:56-62) is the real `{object, data:[{id, object, created, owned_by}]}` shape â€” no capability metadata in it.

- file: src/pages/settings/tabs/models.ts
  why: the UI to change. `pickerOptions` (:34-43) renders the whole catalog and appends a stale selection; `catalogSummary` (:58-65) computes the count dynamically (so the seed growing to 24 needs no change here, only in its test); `describeModel` (:67-73) â€” its "Not in the active catalog â€” requests will fail until it is synced back." is false for a seed-known id; the Catalog card (:157-181) with the stale `23-model` sentence at :161 and no clear control; `persistCatalogChange` (:244-262) is the write helper to widen; `renderModelsTab` re-render after a write (:277-280, :298-301).

- file: src/pages/settings/settings.ui.test.ts
  why: the only Tauri stub in the repo (`installTauriStub` :132-181, `settings_snapshot` :138-143, `plugin:store|set/save` :159-161, `plugin:http|fetch` :169-173) plus the Models assertions (`:359` "Bundled default Â· 23 models", `:377-378` a synced-cache fixture). `mount()` (:216-229) calls `openSettingsSession()`, so a load-path migration test belongs here.

- file: node_modules/@tauri-apps/plugin-http (JS) + the locked Rust crate `tauri-plugin-http 2.8.3`
  why: two facts that decide whether the header can even be sent. `commands.rs:253-271` copies the caller's headers into a `HeaderMap` and skips the fetch-spec forbidden list; `is_unsafe_header` (:539-567) does **not** include `USER_AGENT`, so `User-Agent` survives; and `:346-347` appends `tauri-plugin-http/<version>` only `if !headers.contains_key(header::USER_AGENT)` â€” i.e. today's sync request is sending the plugin's own UA, not `allice/1.0`.

- file: src-tauri/capabilities/default.json
  why: :11-14 scopes `http:default` to `https://opencode.ai/inference/go/*` â€” the sync URL is already allowed; no capability change is needed for either the headers or the clear control.

- file: %APPDATA%\Allice\settings.json (read-only, read 2026-10-27)
  why: the document the migration must handle. 42 lines; `models` = the legacy trio; `opencode.catalog = {autoSync: false, autoSyncIntervalHours: 24, models: [], syncedAt: null}`; still carries `avatar.roam` / `avatar.roamIntervalSec` / `voice.wakeSensitivity` (pre-SP-3/SP-4 schema) and lacks `voice.hotkey` / `ttsVoice*` / `avatar.opacity` / `avatar.monitor` â€” so it has not been written by the current build. The catalog was **never populated**: the 23 entries the user sees are the bundled seed, not a stale sync.

- url: https://tauri.app/plugin/http-client/
  why: the plugin's fetch is a web-standard `fetch(url, { headers, connectTimeout })` performed in Rust (confirmed in the crate source above), which is why CORS does not apply and why a caller-set User-Agent wins.
```

### Evidence (verified in this repo, 2026-10-27 â€” not assumed)
```text
1. THE USER'S SYMPTOM IS THE SEED, NOT A BAD SYNC
   - %APPDATA%\Allice\settings.json opencode.catalog.models = [] and syncedAt = null.
   - activeCatalog() therefore returns DEFAULT_CATALOG (catalog.ts:83-88), which has 23 ids and
     no mimo-v2.6-flash. The "23 models" in Settings is the bundle.

2. mimo IS AVAILABLE AND THE MAP IS NOT FILTERING IT
   - Historical live syncs stored 37/38 ids *including* mimo-v2.6-flash (SP-1 worklog 2026-10-24:
     "Synced 37 models", pickers re-rendered with 37 options; SP-4 worklogs 2026-10-23/26/27:
     "catalog sync first: 38 models, mimo-v2.6-flash present", and real turns served by it with
     reply.start naming the id).
   - mapModelsPayload keeps every id it is given (catalogSync.ts:175-204): bareModelId strips only
     a vendor prefix, duplicates are dropped, nothing is capped or filtered by modality.

3. THE DEFAULTS DO NOT MIGRATE THEMSELVES
   - normaliseSettings keeps any explicit string (settings.ts:315-319).
   - loadSettings' ok-branch returns the parsed document and writes nothing (settings.ts:483-491)
     unless the file is missing or unreadable.
   â†’ Editing MODEL_DEFAULTS changes fresh installs only. This is the whole reason node 2 exists.

4. A MIGRATION INSIDE loadSettings RUNS AT BOOT
   - src/main.ts:16-21 calls loadSettings() from the chat window ("the only window guaranteed to
     exist â€¦ it owns the settings bootstrap"). The sidecar reads the same file per turn
     (config.load_settings, never cached), so the next turn sees the migrated values.

5. modality IS ADVISORY â€” IT GATES NOTHING
   - Consumers: the "Â· vision" label suffix (models.ts:37), describeModel (:72), three tests.
   - pickerOptions renders the whole catalog for all three pickers (models.ts:34-43, :96-100).
   - resolver.resolve switches on endpoint_style only (resolver.py:45-56); build_model never reads
     info.modality (opencode.py:161-197); the only resolved slot is "chat" (agent.py:125).
   - The schema is a single value, coerced to "text" for anything unrecognised (catalog.py:56-60).

6. THE VISION DEFAULT TODAY DOES NOT DO WHAT IT SAYS
   - gemini-4-argon-contributor is endpointStyle "google" (catalog.ts:47); opencode.py:184-197 has
     no Google route and reroutes through MODEL_DEFAULTS["chat"] (today glm-5.3-flash) with a
     warning and used_fallback = true. Setting vision to mimo (openai-completions) removes that
     trap: the slot then names a model that is actually called. This is a side benefit of the
     user's decision, recorded so nobody later reads "vision = text-tagged" as a regression.

7. THE SYNC REQUEST IS THE ONLY opencode-go CALL WITHOUT GR-002 HEADERS
   - catalogSync.ts:232-235 sends {accept: "application/json"} + connectTimeout only.
   - Inference sends both headers (opencode.py:62-63, :107-108) and the Rust-side plugin would add
     `tauri-plugin-http/2.8.3` instead (crate commands.rs:346-347) â€” i.e. the sync currently looks
     like a generic plugin request to the gateway.
   - The endpoint answered 200 without them in every recorded run (37/38 ids), so this change is
     CONFORMANCE, not a proven fix. It must not be sold as the reason mimo appears.

8. THE SEED PINS A COUNT IN SIX PLACES
   - catalog.test.ts:12-36 (APPROVED_IDS), :45-47, :113; models.test.ts:11, :36, :55;
     catalogSync.test.ts:190; settings.ui.test.ts:359; test_catalog.py:18-42, :48;
     README.md:258 (out of scope â€” see Implementation Notes).
```

### Desired Structure (files to add/modify)
```bash
src/shared/catalog.ts              # MODIFY: + mimo-v2.6-flash at index 13; OPENCODE_USER_AGENT /
                                   #         OPENCODE_SESSION_HEADER / opencodeSessionId(); doc 23â†’24
src/shared/catalog.test.ts         # MODIFY: APPROVED_IDS + 24; the :85 vision-default assertion
                                   #         becomes "every default id resolves" + "the hint still exists"
src/shared/settings.ts             # MODIFY: MODEL_DEFAULTS Ã—3 mimo; LEGACY_MODEL_DEFAULTS;
                                   #         migrateModelDefaults(); loadSettings persists once on a migration
src/shared/settings.test.ts        # MODIFY: the defaults test (:16-25) + migration unit tests
src/pages/settings/tabs/catalogSync.ts   # MODIFY: syncHeaders() + the two headers on the request
src/pages/settings/tabs/catalogSync.test.ts  # MODIFY: a capturing fetch stub + header tests; 24
src/pages/settings/tabs/models.ts  # MODIFY: "Clear synced catalog" + honest copy + describeModel
src/pages/settings/tabs/models.test.ts   # MODIFY: 24s; the clear action; describeModel's seed branch
src/pages/settings/settings.ui.test.ts   # MODIFY: 24; load-path migration tests (one save / no save)
core/allice_core/llm/catalog.py    # MODIFY: + the entry at index 13; docstring 23â†’24
core/allice_core/config.py         # MODIFY: MODEL_DEFAULTS Ã—3 mimo
core/tests/test_catalog.py         # MODIFY: VENDORED_CATALOG + len 24
core/tests/test_config.py          # MODIFY: test_defaults_match_the_settings_module_contract (:166-171);
                                   #         REAL_DOCUMENT stays the legacy doc â€” retitle its docstring
core/tests/test_health.py          # MODIFY: the empty-settings trio (:61-64)
core/tests/test_resolver.py        # MODIFY: the literal vision default (:80)
core/tests/test_opencode.py        # MODIFY: the Google-fallback target (:135)
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (order is the contract): test_catalog.py compares tuples IN ORDER. Insert the entry at the
#   same index in both languages (after mimo-v2.6-pro) or the parity test fails even though both
#   lists are "correct".

# GOTCHA (a synced cache shadows the seed): activeCatalog() returns the synced list whenever it is
#   non-empty, so after this change a user with an older synced cache sees mimo labelled
#   "(not in the active catalog)" â€” while INFERENCE still works, because resolver.py step 2 falls
#   back to the bundled seed. Do not "fix" that by making the picker read DEFAULT_CATALOG; the
#   precedence rule is per-sub-plan contract (catalog.ts:77-88). Fix the copy and provide the clear.

# GOTCHA (the write is a whole document): persistSettings() writes every section from
#   settingsDocument(). A migrated boot therefore also materialises the CURRENT schema: it adds
#   voice.hotkey / ttsVoice* / avatar.opacity / avatar.monitor and drops avatar.roam,
#   avatar.roamIntervalSec and voice.wakeSensitivity (SP-3/SP-4 decisions). Back up
#   %APPDATA%\Allice\settings.json before the live run and compare before/after.

# GOTCHA (legacy keys must not be resurrected in tests): 9.1(f) and 10.1 of SP-4 grep src/**/*.test.ts
#   for roam/roamIntervalSec. A migration test that needs a legacy document must use model ids, not
#   avatar/voice keys, or it will trip that guard.

# GOTCHA (per-slot migration would fight the picker): any rule of the form "value == old default â‡’
#   rewrite" re-applies on every load unless a marker key exists, so a user who re-picks
#   glm-5.3-flash would be overridden at the next boot. The whole-trio rule is one-shot by
#   construction and needs no schema key. Do not "improve" it into a per-slot rule without adding
#   a marker and a document-schema decision.

# GOTCHA (User-Agent vs the plugin): tauri-plugin-http runs in Rust and skips only the fetch-spec
#   forbidden headers (crate 2.8.3 commands.rs:539-567) â€” USER_AGENT is not among them, and the
#   plugin injects its own UA only when the caller did not set one (:346-347). So the header will
#   arrive; the unit test pins OUR map, and that crate read is the evidence that the plugin does
#   not strip it.

# GOTCHA (vitest env): the default environment is node. catalog.ts must not import @tauri-apps/*;
#   crypto.randomUUID() is a global in Node >=19 and in WebView2, so opencodeSessionId() needs no
#   import. settings.ui.test.ts is the happy-dom file that owns window.__TAURI_INTERNALS__.

# GOTCHA (two windows call loadSettings): the chat window at boot and the settings window on open.
#   Migration is idempotent and its second run sees no change, so the worst case is one redundant
#   identical save if both windows migrate in the same instant â€” acceptable, and not worth a lock.

# PATTERN: settings writes go through SettingsSession.persist / persistSettings; never write the
#   plugin store key-by-key from a new code path.
```

## Task Tree
The tree is deliberately **flat â€” four nodes**, one delegation each (the 3â€“5 node budget). Every node carries its own lettered `accept:` and a `how:` naming real files and symbols.

## 1. Seed, defaults and the metadata decision  [x]  owner: builder
- accept:
  (a) `DEFAULT_CATALOG` (TS) and `DEFAULT_CATALOG` (Python) each hold **24** entries; `[13]` is `mimo-v2.6-flash` with `modality: "text"` and `endpointStyle: "openai-completions"`; both lists are identical in order; `core/tests/test_catalog.py::test_bundled_catalog_mirrors_the_typescript_list` compares the 24-tuple and asserts `len(VENDORED_CATALOG) == 24`.
  (b) `MODEL_DEFAULTS` is `{chat: "mimo-v2.6-flash", vision: "mimo-v2.6-flash", utility: "mimo-v2.6-flash"}` in `src/shared/settings.ts:30-34` **and** `core/allice_core/config.py:50-54`, and the two doc comments that name the count say 24 (`catalog.ts:37`, `catalog.py:3,69`).
  (c) `src/shared/catalog.test.ts` no longer asserts that the vision default carries the vision modality: it asserts every `MODEL_DEFAULTS` id resolves in the seed, that the seed still tags `gpt-6-luna`/`claude-haiku-5-5`/`gemini-4-argon-contributor`/`grok-4.7` as `vision`, and carries a comment stating that `modality` is advisory and gates no routing (resolver switches on `endpoint_style`; `pickerOptions` lists the whole catalog).
  (d) Every count/old-default literal in the affected tests is updated, and each of these commands is green: `pnpm vitest run src/shared/catalog.test.ts src/shared/settings.test.ts src/pages/settings/tabs/models.test.ts src/pages/settings/tabs/catalogSync.test.ts` and, in `core/`, `uv run pytest -q tests/test_catalog.py tests/test_config.py tests/test_health.py tests/test_resolver.py tests/test_opencode.py tests/test_agent_stream.py`.
- how: MODIFY `src/shared/catalog.ts` â€” INJECT `{ id: "mimo-v2.6-flash", modality: "text", endpointStyle: "openai-completions" },` **after** the `mimo-v2.6-pro` line (:57) and change ":37 the 23 approved" to ":37 the 24 approved". MODIFY `core/allice_core/llm/catalog.py` â€” INJECT `ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),` after the `mimo-v2.6-pro` entry (:85), and change ":3 same 23 entries" / ":69 the 23 approved" to 24. MODIFY `src/shared/settings.ts` â€” REPLACE the three `MODEL_DEFAULTS` values; MODIFY `core/allice_core/config.py` â€” REPLACE the same three. PRESERVE every other seed entry, its order, `Object.freeze`, the `ModelInfo` shape and both coercers. Then align the tests: `src/shared/catalog.test.ts` â€” ADD `"mimo-v2.6-flash"` to `APPROVED_IDS` after `"mimo-v2.6-pro"` (:25), change :46 and :113 to 24, and REPLACE the :85 assertion per (c); `src/pages/settings/tabs/models.test.ts` â€” 23 â†’ 24 at :11, :36 and the summary string at :55 (`"Bundled default Â· 24 models Â· never synced"`); `src/pages/settings/tabs/catalogSync.test.ts` â€” :190 23 â†’ 24; `src/pages/settings/settings.ui.test.ts` â€” :359 â†’ `"Bundled default Â· 24 models"`; `src/shared/settings.test.ts` â€” :16-25 now expects mimo Ã—3 and `MODEL_DEFAULTS` to match; `core/tests/test_catalog.py` â€” ADD the tuple `("mimo-v2.6-flash", "text", "openai-completions")` after `mimo-v2.6-pro` (:31) and `len(...) == 24` (:48); `core/tests/test_config.py` â€” REPLACE the expected trio at :166-171 with mimo Ã—3 and reword the `REAL_DOCUMENT` docstring (:3-5) to "the document a fresh install wrote before 2026-10-27" (the fixture stays as-is: explicit values are legal input); `core/tests/test_health.py` â€” :61-64 mimo Ã—3; `core/tests/test_resolver.py` â€” :80 `"mimo-v2.6-flash"`; `core/tests/test_opencode.py` â€” :135 `"mimo-v2.6-flash"` (the Google fallback now targets the new chat default). Do **not** touch `README.md` (out of scope, see Implementation Notes).

## 2. Migrate an existing document's legacy trio, once  [x]  owner: builder
- accept:
  (a) `src/shared/settings.ts` exports `LEGACY_MODEL_DEFAULTS` and `migrateModelDefaults(settings: Settings): { settings: Settings; changed: boolean }`.
  (b) `migrateModelDefaults` maps `{glm-5.3-flash, gemini-4-argon-contributor, glm-5.3-flash}` â†’ mimo Ã—3 with `changed: true`; leaves `{kimi-k3.1-pro, gemini-4-argon-contributor, glm-5.3-flash}` unchanged with `changed: false`; leaves mimo Ã—3 unchanged with `changed: false`; and is idempotent (`migrateModelDefaults(migrateModelDefaults(x).settings).changed === false`).
  (c) `loadSettings()` on an **existing** document whose trio is the legacy trio returns mimo Ã—3 and performs **exactly one** `plugin:store|save`; a second `loadSettings()` on the same contents performs **none**.
  (d) `loadSettings()` on a document with any customised slot performs **no** `plugin:store|save` and returns that document unchanged (all other sections included).
  (e) `loadSettings()`'s `origin`, `writable`, `problem`, quarantine and first-run paths are byte-identical in behaviour (`origin: "existing"` for a migrated document â€” the file existed and was parsed).
  (f) `pnpm vitest run src/shared/settings.test.ts src/pages/settings/settings.ui.test.ts` green and `pnpm exec tsc --noEmit` exit 0.
- how: MODIFY `src/shared/settings.ts` â€” ADD, next to `MODEL_DEFAULTS`, the `LEGACY_MODEL_DEFAULTS` constant with a doc comment dated 2026-10-27, and the pure `migrateModelDefaults` (compare the three slots against `LEGACY_MODEL_DEFAULTS`, return a **new** `Settings` with `models` replaced only when all three match; never mutate the argument). In `loadSettings`'s `kind: "ok"` branch (:483-491) compute `const migrated = migrateModelDefaults(parsed.settings);`, and when `migrated.changed` call `tryPersist(migrated.settings, snapshot.path)` **before** returning, with `settings: migrated.settings` and the same `origin: "existing"`; when the persist fails, still return the migrated settings and report it through `problem` in the same shape the other failure paths use (a failed upgrade must not block the window). PRESERVE `defaultSettings`, `normaliseSettings`, `settingsDocument`, `parseSettingsDocument`, the missing-file and quarantine branches. MODIFY `src/shared/settings.test.ts` â€” ADD the four `migrateModelDefaults` cases from (b). MODIFY `src/pages/settings/settings.ui.test.ts` â€” ADD two load-path tests using the existing `installTauriStub` + a legacy `settingsDocument`, asserting by `calls.filter((call) => call.cmd === "plugin:store|save").length` (one for the legacy trio, zero for a customised one), mirroring `mount()`'s `openSettingsSession()` call.

## 3. Sync conformance, the clear control and honest copy  [x]  owner: builder
- accept:
  (a) `syncHeaders(session: string)` (exported from `catalogSync.ts`) returns exactly `{ accept: "application/json", "User-Agent": "allice/1.0", "x-opencode-session": session }`, and `fetchLiveCatalog` sends exactly those headers plus `connectTimeout: 15000` â€” proven by a stub `FetchLike` that captures `init`.
  (b) The session id is a UUID-shaped string that is **identical across two `fetchLiveCatalog` calls** in one page lifetime; `src/shared/catalog.ts` exports `OPENCODE_USER_AGENT = "allice/1.0"` and `OPENCODE_SESSION_HEADER = "x-opencode-session"` with a comment pointing at `core/allice_core/llm/opencode.py:62-63`, and `catalogSync.ts` imports them (no second literal).
  (c) The Models tab has a `Clear synced catalog` button in the Catalog card, `disabled` when `settings.opencode.catalog.models.length === 0`; clicking it persists `models: []` and `syncedAt: null`, keeps `autoSync` and `autoSyncIntervalHours`, re-renders the tab, and the status line returns to `Bundled default Â· 24 models Â· never synced` with `mimo-v2.6-flash` listed in all three pickers.
  (d) The Catalog card's copy names no count and its "takes precedence until it is cleared" clause is now true: `The bundled model list is the offline fallback. A sync caches the live opencode-go catalog and takes precedence until you clear it.`
  (e) `describeModel` distinguishes three cases: in the active catalog (`"${endpointStyle} Â· ${modality}"`), **in the bundled seed but not in the active catalog** (a sentence that says it still resolves through the seed and a sync will add it to the picker), and unknown (the existing warning).
  (f) `pnpm vitest run src/pages/settings/tabs/catalogSync.test.ts src/pages/settings/tabs/models.test.ts src/pages/settings/settings.ui.test.ts` green and `pnpm exec tsc --noEmit` exit 0.
- how: MODIFY `src/shared/catalog.ts` â€” ADD the two header constants + `export function opencodeSessionId(): string` (a lazily memoised `crypto.randomUUID()`; `let session: string | null = null`). MODIFY `src/pages/settings/tabs/catalogSync.ts` â€” ADD `export function syncHeaders(session: string = opencodeSessionId())` and REPLACE the `headers: { accept: "application/json" }` literal at :233 with `headers: syncHeaders()`; PRESERVE `SYNC_CONNECT_TIMEOUT_MS`, `BareModelId`, the mapper, `syncCatalog`'s single persist and every error path. MODIFY `catalogSync.test.ts` â€” ADD a `capture()` helper (`const seen: FetchInit[] = []; const fetch = async (_url, init) => { seen.push(init ?? {}); â€¦ }`) and three tests: the exact header map, `User-Agent` present and not `tauri-plugin-http/*`, and the session id stable across two calls. MODIFY `src/pages/settings/tabs/models.ts` â€” ADD the clear button inside the Catalog card (`:157-181`) wired to a widened `persistCatalogChange` (`patch: { autoSync?: boolean; autoSyncIntervalHours?: number; models?: ModelInfo[]; syncedAt?: string | null }`) with `{ models: [], syncedAt: null }`, `disabled` when `!hasSyncedCatalog(session.settings)`, and re-render on success (`renderModelsTab(panel, session)` as `runManualSync` does at :277-280); REPLACE the copy at :161 with (d); REPLACE `describeModel`'s unknown branch with the three-case version (use `bundledModelById` from `../../../shared/catalog`). MODIFY `models.test.ts` â€” ADD the clear-action test (a stub session records the write: `models` empty, `syncedAt` null, auto-sync fields preserved) and the `describeModel` seed branch; MODIFY `settings.ui.test.ts` â€” ADD a click test asserting `plugin:store|set` carries `opencode` with empty `models` and null `syncedAt`.

## 4. Verification — gates then a live run  [x]  owner: tester
- accept: a report that (a) quotes each gate's real output: `pnpm biome check .`, `pnpm exec tsc --noEmit`, `pnpm vitest run` (baseline **330 tests / 22 files** â€” must be 330 + the new tests), `cargo test` (**60**, unchanged, no Rust file touched), and in `core/`: `uv run ruff check .`, `uv run mypy .`, `uv run pytest -q` (baseline **398 passed / 5 deselected**, must be 398 + the new tests); (b) states, before touching anything, that `%APPDATA%\Allice\settings.json` was backed up byte-for-byte and quotes its pre-run hash; (c) `witnessed`: one cold launch leaves the document with `models` = mimo Ã—3, `opencode.catalog.models = []`, and **no** `avatar.roam` / `avatar.roamIntervalSec` / `voice.wakeSensitivity` keys, and the file's hash changed exactly once; a second launch leaves the hash unchanged; (d) `driven programmatically`: `GET /health` returns `{"chat": "mimo-v2.6-flash", "vision": "mimo-v2.6-flash", "utility": "mimo-v2.6-flash"}`; (e) `witnessed`: Settings â†’ Models shows mimo in all three pickers, the status line reads `Bundled default Â· 24 models Â· never synced`, the mimo option carries no `Â· vision` badge and `describeModel` reads `openai-completions Â· text`; (f) `witnessed`: one real chat turn whose `reply.start` names `mimo-v2.6-flash`, with the sidecar log holding **no** `is not a known opencode-go model` / `falling back to` line for that turn; (g) `driven programmatically`, network permitting: "Sync model catalog" reaches HTTP 200, the cache holds â‰¥30 ids including mimo, "Clear synced catalog" then returns the tab to the bundled default while mimo stays listed; (h) every line labelled `witnessed` / `driven programmatically` / `not run`, and the header states that the GR-002 **headers** are proven by unit tests 3(a)-(b) plus the `tauri-plugin-http 2.8.3` source read â€” **not** by a wire capture, because the endpoint answered 200 without them on 2026-10-23/24.
- how: read the baselines from this plan and re-measure rather than copying them; run the gates **before** the live run so `cargo test` cannot contend with `pnpm tauri dev` for `src-tauri/target`; copy `%APPDATA%\Allice\settings.json` to `%TEMP%` and hash both sides; drive the app with `pnpm tauri dev` + WebView2 remote debugging on `:9222` (the technique every SP-1/SP-4 pass used), real tray/OS input for the pickers, `mimo-v2.6-flash` for the turn per GR-003 (no sync needed any more â€” state that the seed supplies it); restore the settings document byte-for-byte at the end and prove it with `Get-FileHash`; leave every artefact under `%TEMP%` and write nothing into the repo except the worklog entry.

## Implementation Blueprint

### The seed entry (both languages, index 13)
```ts
// src/shared/catalog.ts â€” inside DEFAULT_CATALOG, immediately after mimo-v2.6-pro
{ id: "mimo-v2.6-flash", modality: "text", endpointStyle: "openai-completions" },
// text, not vision: the endpoint publishes no capabilities and no recorded request has sent an
// image. `modality` only drives a badge (pickerOptions) and a caption (describeModel); nothing
// routes or filters on it. Tagging "vision" would assert a capability we cannot verify.
```
```python
# core/allice_core/llm/catalog.py â€” same index, same metadata
ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
```

### The migration (src/shared/settings.ts)
```ts
/** The per-modality defaults shipped before 2026-10-27; kept only for the one-shot upgrade. */
export const LEGACY_MODEL_DEFAULTS = {
  chat: "glm-5.3-flash",
  vision: "gemini-4-argon-contributor",
  utility: "glm-5.3-flash",
} as const;

/**
 * Rewrites the three slots when â€” and only when â€” the document still carries the exact trio this
 * app shipped before 2026-10-27, i.e. the pickers were never used. Whole-trio matching is what makes
 * this one-shot without a marker key: after the rewrite the trio can never match again, so a user
 * who later re-picks an old id keeps it. A partially customised document is left alone on purpose.
 */
export function migrateModelDefaults(settings: Settings): { settings: Settings; changed: boolean } {
  const { chat, vision, utility } = settings.models;
  const legacy =
    chat === LEGACY_MODEL_DEFAULTS.chat &&
    vision === LEGACY_MODEL_DEFAULTS.vision &&
    utility === LEGACY_MODEL_DEFAULTS.utility;
  if (!legacy) {
    return { settings, changed: false };
  }
  return { settings: { ...settings, models: { ...MODEL_DEFAULTS } }, changed: true };
}

// loadSettings(), inside `if (parsed.kind === "ok")`:
const migrated = migrateModelDefaults(parsed.settings);
const failure = migrated.changed ? await tryPersist(migrated.settings, snapshot.path) : null;
return {
  ...shared,
  settings: migrated.settings,
  origin: "existing",
  writable: true,
  problem:
    failure === null ? null : `The model defaults could not be saved (${failure}).`,
};
```

### The sync headers (src/shared/catalog.ts + catalogSync.ts)
```ts
// catalog.ts â€” mirrors USER_AGENT / SESSION_HEADER in core/allice_core/llm/opencode.py:62-63
export const OPENCODE_USER_AGENT = "allice/1.0";
export const OPENCODE_SESSION_HEADER = "x-opencode-session";

let pageSession: string | null = null;
/** One id per page lifetime (the settings window is created once per app run and only hidden). */
export function opencodeSessionId(): string {
  pageSession ??= crypto.randomUUID();
  return pageSession;
}

// catalogSync.ts
export function syncHeaders(session: string = opencodeSessionId()): Record<string, string> {
  return { accept: "application/json", "User-Agent": OPENCODE_USER_AGENT, [OPENCODE_SESSION_HEADER]: session };
}

response = await fetchModels(MODELS_ENDPOINT, {
  headers: syncHeaders(),
  connectTimeout: SYNC_CONNECT_TIMEOUT_MS,
});
```

### The clear control (src/pages/settings/tabs/models.ts)
```ts
const clearButton = h("button", {
  class: "button",
  text: "Clear synced catalog",
  attrs: { type: "button" },
});
clearButton.disabled = !hasSyncedCatalog(settings);
clearButton.addEventListener("click", () => {
  void (async () => {
    await persistCatalogChange(session, { models: [], syncedAt: null }, () => {}, "catalog");
    if (panel.isConnected) renderModelsTab(panel, session);
  })();
});
```
`persistCatalogChange`'s patch type widens to `{ autoSync?: boolean; autoSyncIntervalHours?: number; models?: ModelInfo[]; syncedAt?: string | null }`; it already merges into `opencode.catalog` and reverts on failure, so a failed clear needs no revert closure (the re-render is the revert).

### describeModel's three cases
```ts
export function describeModel(catalog: readonly ModelInfo[], id: string): string {
  const model = catalog.find((entry) => entry.id === id);
  if (model !== undefined) return `${model.endpointStyle} Â· ${model.modality}`;
  const bundled = bundledModelById(id);
  if (bundled !== undefined) {
    return `${bundled.endpointStyle} Â· ${bundled.modality} Â· in the bundled seed, not in the synced catalog (requests still resolve; sync to list it here)`;
  }
  return "Not in the active catalog or the bundled seed â€” requests will fail until it is synced back.";
}
```

## Validation Loop
L1 Syntax & style (repo root):
- `pnpm biome check .`
- `pnpm exec tsc --noEmit`
- `cd core; uv run ruff check .; uv run mypy .`
- (no Rust file is touched; `cd src-tauri; cargo clippy --all-targets -- -D warnings` is still expected green at close â€” state it, do not change it)

L2 Tests:
- `pnpm vitest run` â€” **330 tests / 22 files** today; must be 330 + the new migration/header/clear/describeModel tests, all green.
- `cd core; uv run pytest -q` â€” **398 passed, 5 deselected** (the figure the committed SP-3 tree recorded); must be 398 + the new/renamed expectations, still 5 deselected.
- `cd src-tauri; cargo test` â€” **60**, unchanged.
- Targeted while iterating: `pnpm vitest run src/shared/catalog.test.ts src/shared/settings.test.ts src/pages/settings/tabs/models.test.ts src/pages/settings/tabs/catalogSync.test.ts src/pages/settings/settings.ui.test.ts` and `cd core; uv run pytest -q tests/test_catalog.py tests/test_config.py tests/test_health.py tests/test_resolver.py tests/test_opencode.py`.

L3 End-to-end (manual/scripted on the reference machine):
1. Back up + hash `%APPDATA%\Allice\settings.json`; `pnpm tauri dev`; after the chat window loads, re-read the file: `models` = mimo Ã—3, catalog still empty, legacy `roam`/`wakeSensitivity` keys gone, hash changed once. Quit and relaunch: hash unchanged (the migration did not run twice).
2. `GET /health` on the sidecar port â†’ mimo Ã—3.
3. Settings â†’ Models: three pickers on mimo; status `Bundled default Â· 24 models Â· never synced`; the mimo option has no `Â· vision` badge; the hint under the Vision picker reads `openai-completions Â· text`.
4. One real chat turn: `reply.start.model === "mimo-v2.6-flash"`; grep the sidecar stderr for `falling back to` / `is not a known opencode-go model` â†’ none for that turn.
5. "Sync model catalog" â†’ toast with the count, cache â‰¥30 ids (mimo included); then "Clear synced catalog" â†’ status back to the bundled default, mimo still listed, and the document's `opencode.catalog.models` is `[]` with `syncedAt: null`.
6. Restore the backed-up document, prove the hash, and write nothing else into the repo.

## Anti-Patterns
- âŒ **Do not** widen `ModelModality` to a set/`"text+vision"` to express mimo â€” it touches both Pydantic/TS models, both coercers, the sync mapper and the parity test to encode an uncertainty the badge does not need. Patch the badge's meaning, not the schema.
- âŒ **Do not** tag mimo `vision` to keep `catalog.test.ts:85` green â€” that is inventing an image capability. Change the assertion instead.
- âŒ **Do not** make the pickers read `DEFAULT_CATALOG` directly to "make mimo visible" â€” that breaks the precedence rule `activeCatalog()` owns and the offline-fallback contract. Use the clear control.
- âŒ **Do not** add a `settings.schemaVersion` (or any new document key) for the migration. Whole-trio matching is one-shot without one.
- âŒ **Do not** migrate per slot; see the gotcha â€” it either re-applies forever or needs a marker.
- âŒ **Do not** write the settings document anywhere except through `persistSettings`/`SettingsSession.persist` (no `store.set` per key, no second save).
- âŒ **Do not** hard-code `mimo-v2.6-flash` in the tab, the resolver, `pickle`d fixtures or a Python constant other than the two `MODEL_DEFAULTS`/seed sites â€” one id, three places at most, all mirrored.
- âŒ **Do not** claim the headers fixed anything: the endpoint answered 200 without them. They are GR-002 conformance.
- âŒ **Do not** add a second copy of `MODELS_ENDPOINT`; import the one in `shared/catalog.ts` if you touch that line, and never introduce a third.
- âŒ **Do not** let the migration touch `avatar`, `voice`, `permissions` or `opencode` â€” it only replaces `models`, even though the write materialises the whole normalised document.
- âŒ **Do not** edit `README.md`, `.aiw/global-plan.md`, any other sub-plan, or any Rust file in this sub-plan.
- âŒ Don't skip validation because "it should work".

## Assumptions
- **Verified, not assumed:** `mimo-v2.6-flash` is a live opencode-go id (37/38-id syncs on 2026-10-23â€¦27, and real turns whose `reply.start` named it), and it is an `openai-completions` model â€” every recorded call went through the OpenAI-compatible gateway without a fallback warning.
- **Verified, not assumed:** nothing routes or filters on `modality` (consumers listed in Evidence 5), so a `text`-tagged model in the vision slot changes no request.
- **Verified, not assumed:** the resolver reaches the bundled seed when the synced cache is empty or lacks the id (`resolver.py:42-56`), so seeding mimo retires GR-003's "sync first" precondition.
- **Verified, not assumed:** `loadSettings()` runs at every app launch from the chat window (`src/main.ts:16-21`), and `tauri-plugin-http 2.8.3` forwards a caller-set `User-Agent` and injects its own only when absent.
- The user's document is the pristine legacy trio (read on disk this pass); a document with any customised slot is **not** migrated by design, and the user sets that slot in the picker.
- `crypto.randomUUID()` exists in WebView2 (Chromium 155) and in the Node used by vitest; a "page lifetime" id is an acceptable reading of GR-002's "stable per conversation" for a one-shot catalog GET.

## Risks
- **mimo may not accept images.** Nothing in the repo says either way. Consequence: the vision slot names a model whose image capability is unverified. Mitigation: `modality: "text"` withholds the claim; SP-6/SP-7 must settle it with a real image request before relying on it, and `allice-computer-control.md:173` (which assumes the default vision model can reason over screenshots) should be read as superseded-by-risk.
- **A stale synced cache keeps mimo out of the pickers** (inference still works). Mitigation: the clear control, `describeModel`'s new branch, and a sync â€” all three named in the tester's protocol.
- **The migration's write materialises the whole document**, so legacy `avatar.roam` / `voice.wakeSensitivity` disappear on the first launch. Mitigation: documented, backed up before the live run, and consistent with SP-3/SP-4's "keys are dropped" decisions.
- **A user who deliberately chose the legacy trio is migrated.** Accepted and bounded: the trio rule is one-shot, so setting them back sticks.
- **The `text` tag makes the Vision picker look under-specified** ("openai-completions Â· text" in a vision slot). Accepted: it is honest; the alternative asserts a capability.
- **Python and TS defaults could drift** if only one file is edited. Mitigation: `test_catalog.py`'s parity tuple and `test_defaults_match_the_settings_module_contract` both pin the literals.
- **The header change cannot be proven on the wire** in this plan. Accepted and stated: unit test + crate source evidence only, and the endpoint's 200-without-headers history is recorded so nobody attributes a fix to it.

## Implementation Notes
- **Out of scope, flagged for the orchestrator/SP-8:** `README.md:258` ("Bundled default: exactly 23 models"), `README.md:240-241` (the old default trio) and `README.md:7` ("verified end-to-end on `glm-5.3-flash`") are now stale. README is not this sub-plan's file; SP-8 owns documentation.
- **Global-plan consequence to record (orchestrator's call, not written here):** GR-003's precondition â€” "`mimo-v2.6-flash` is NOT part of the bundled 23-model default, so a catalog sync must run first" â€” becomes false once this lands. The *model preference* in GR-003 stands; only its sync precondition is retired. GR-003 also says "the bundled 23-model list is unchanged by this ruling", which stays true of GR-003 (it is this sub-plan that changes the list).
- **Cross-plan note:** `allice-computer-control.md:173` assumes a vision-capable default in the bundled catalog. After this change the vision *default* is mimo, tagged `text`. SP-6 must either verify mimo against a real image or pick a vision-tagged model there; this plan does not decide it.
- **Why the clear control rather than a copy fix:** the copy promised a control that did not exist, and the control is also the only way to reach a newly seeded model when an older synced cache shadows it. Editing the sentence instead would have been smaller but would have removed the only recovery path short of a successful network sync â€” the smaller change was rejected for that reason.
- **Two `MODELS_ENDPOINT` declarations exist** (`shared/catalog.ts:34`, `tabs/catalogSync.ts:24`). Not unified here (out of the change's blast radius); if a later pass touches it, keep one export and import it.
- The seed is frozen (`Object.freeze`) and never written to; a sync still goes to `settings.opencode.catalog.models` only. Do not "seed the cache" to make mimo appear â€” that would make an offline fallback look like a sync.
- `avatar.enabled`, `keyStatus`, the chat page and the sidecar supervisor are untouched by every node here.

## Plan Rulings (append-only â€” never edit or delete a ruling)

- R-001 [2026-10-27 11:16] Sub-plan created â€” **mimo-v2.6-flash becomes the seeded model and the default for chat, vision and utility, with a GR-002-conformant sync.** (1) *Seed*: one entry added at index 13 of both frozen lists (`mimo-v2.6-flash`, `modality: "text"`, `endpointStyle: "openai-completions"`), because the catalog schema is a single modality value and no evidence in this repo says the model accepts images; `modality` gates nothing (it drives a badge and a caption only), so withholding the claim costs no behaviour. (2) *Defaults*: `MODEL_DEFAULTS` Ã—3 mimo in `src/shared/settings.ts` and `core/allice_core/config.py`; consequences accepted explicitly â€” the Google-style fallback in `opencode.py:184-197` now routes through mimo, and `resolver.py`'s `DEFAULT_MODEL` becomes mimo. (3) *Existing documents*: a whole-trio one-shot migration in `loadSettings` (`migrateModelDefaults` + `LEGACY_MODEL_DEFAULTS`), chosen over per-slot rewriting (which re-applies forever without a marker key) and over "make the user pick" (which does not meet the requirement); a partially customised document is left alone by design. (4) *Sync*: `User-Agent: allice/1.0` + a page-lifetime `x-opencode-session` on `fetchLiveCatalog`, mirroring `opencode.py:62-63`; recorded as **conformance, not a fix** â€” the endpoint answered 200 without them. (5) *Catalog UI*: a "Clear synced catalog" control plus honest copy, instead of correcting the sentence, because the control is the only recovery path when an older synced cache shadows the newly seeded id. (6) *Scope*: TS settings/catalog/models + the Python catalog/config mirror and their tests; no Rust, no inference transport, no overlay, no voice, no README. â€” by: planner â€” basis: user instruction 2026-10-27 (all three slots and the saved catalog must be `mimo-v2.6-flash`) + a read-only investigation of this tree on 2026-10-27 (`src/shared/catalog.ts`, `settings.ts`, `tabs/{models,catalogSync}.ts` and their tests; `core/allice_core/{config,llm/catalog,llm/resolver,llm/opencode,agent,app}.py` and `core/tests/*`; the locked `tauri-plugin-http 2.8.3` crate source; `%APPDATA%\Allice\settings.json`) + the recorded live-sync evidence in `.aiw/worklogs/allice-skeleton-shell.md` and `.aiw/worklogs/allice-avatar-overlay.md` Â· supersedes: none Â· approved-by: user (requirement stated 2026-10-27)

CONFIDENCE: 8/10 â€” every routing and precedence claim is read out of this repo (resolver order, `modality` consumers, `activeCatalog` precedence, the load path that calls the migration at boot), the header behaviour is verified in the locked plugin crate rather than assumed, and each node names real files/symbols and the real gate commands. The residual 2 points: (a) whether `mimo-v2.6-flash` accepts images is **unknown** and deliberately not asserted â€” the vision slot will name a model whose image capability is unverified until a real image request settles it (SP-6/SP-7), and (b) the GR-002 headers are proven by a unit test plus the crate source, not by a wire capture, so their effect on the endpoint is unmeasured by construction (it answered 200 without them).
