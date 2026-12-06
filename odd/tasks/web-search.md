# Web search for the Allice assistant

Host-side `web_search` tool for the chat agent: the model decides when to search, the Python
core executes the query through a provider seam (Exa primary, using the user's
`EXA_API_KEY`), and the reply cites source URLs. Live probes on 2026-12-06 confirmed both
halves (see Log L4).

## Specs

- S1: The assistant can search the internet when answering. Original request: "is possible to
  add that the assistant search on internet? check it or check for options" (approved with
  "yeah go for it, if you need to do live calls, do it").
- S2: Exa is the provider. Original request: "i have an env variable EXA_API_KEY, for exa ai,
  can you check it, could be an option". The key is confirmed present in the Windows User env
  scope (36 chars, never printed). Exa API facts (verified 2026-12-06 against exa.ai docs):
  `POST https://api.exa.ai/search`, auth `Authorization: Bearer $EXA_API_KEY` (or
  `x-api-key`), body `{"query": "...", "numResults": N, "type": "auto"}`, free Starter plan
  $10 credits/month (~2,500 Lite searches), throttle is a clean 429 with `Retry-After`.
- S3: When search is unavailable (no key, provider error, or the feature toggle is off), the
  assistant answers without web context; it must never claim the web was searched.
- S4: Search is host-side in the core (urllib opener-seam style, like
  `core/allice_core/diagnostics.py`); the skills sandbox stays network-blocked, and no new
  Tauri WebView HTTP permission is added (`src-tauri/capabilities/default.json` unchanged).

## Probe evidence (2026-12-06, reference machine)

- Gateway tool-calling: `POST https://opencode.ai/inference/go/openai/v1/chat/completions`
  with model `mimo-v2.6-flash` and a `tools` array returned `finish_reason: "tool_calls"`
  and a well-formed `web_search({"query": "latest version of Bun JavaScript runtime"})`
  function call. pydantic-ai tool registration is therefore viable end to end.
- Exa live call with the user's key returned 3 ranked results with titles and URLs for
  "latest stable Bun JavaScript runtime release version" (requestId
  `3e1a7617082f6978c6031b7b84c7aa12`).

## Tasks

| ID  | Specs | Route | Commit |
| --- | --- | --- | --- |
| T1  | S2, S3, S4 | Provider module `core/allice_core/websearch.py` + tests | `517dbb6` |
| T2  | S1, S3 | Chat agent integration in `core/allice_core/agent.py` + tests | `07c1796` |
| T3  | S1, S3 | Settings toggle (core config + `src/shared/settings.ts` + settings UI) + README | `abdfcde` |

## Log

- L1 (2026-12-06): "is possible to add that the assistant search on internet? check it or
  check for options, I have to leave so wont be able to answer back for some time, cya"
- L2 (2026-12-06): "will the duckduckgo options have any drawbacks ?" — decision: DuckDuckGo
  (`ddgs`) has real drawbacks (unofficial scraping, 202 rate limits masked as "No results
  found", no SLA); Exa chosen as primary instead. DuckDuckGo keyless fallback is deferred,
  not dropped: the provider seam keeps it a small follow-up, but `ddgs` is not added to the
  frozen PyInstaller bundle now.
- L3 (2026-12-06): "i have an env variable EXA_API_KEY, for exa ai, can you check it, could
  be an option" — key confirmed in Windows User env scope; live Exa call succeeded.
- L4 (2026-12-06): "yeah go for it, if you need to do live calls, do it" — implementation
  authorized, live calls authorized and run (gateway tool-calling probe + Exa probe both
  passed; see Probe evidence). Branch `feature/web-search` created from `main` at `0ac0011`.
- L5 (2026-12-06): T1 done and committed as `517dbb6` (885 authored lines: the module plus 29
  offline tests are one inseparable unit; slice boundary recorded here — publishing shape to
  be decided when the feature closes). Spot check re-ran
  `cd core && uv run pytest -q tests/test_websearch.py` → 29 passed.
- L6 (2026-12-06): T2 done and committed as `07c1796` (+466 lines; feature total 1351 lines in
  2 commits — slice boundaries recorded here; delivery shape decided at close). Spot check re-ran
  `cd core && uv run pytest -q tests/test_agent_websearch.py tests/test_agent_stream.py` → 39 passed.
  Notable: pydantic-ai `Agent.tool()` forces `takes_ctx=True`, so the plain `query: str` tool is
  registered with `tool_plain` instead of the planner's `agent.tool`.
- L7 (2026-12-06): T3 done and committed as `abdfcde` (+302/-24). Placement decision (parent):
  `permissions.webSearch` — the `permissions.grounding` precedent, one generic switch row, no new
  section; `src/shared/settings.test.ts` joined the edit surfaces because the toggle changes its
  pinned literal objects. `ChatAgent` gains a `settings_provider` seam (per-turn read; a *raising*
  provider ⇒ off, while an unreadable or malformed document falls back to the defaults like every
  other setting, so the switch keeps its own default, which is on). Feature total: 3 work-unit
  commits, 1649 authored lines on `feature/web-search`
  since origin/main. Spot checks: core focused 29 passed; `pnpm test` 615/615 exit 0. Full core
  suite 1603 passed. Risk: item 2 (untrusted web snippets enter the model context and an API key
  is handled; mitigations: bounded snippets, results framed as data in SYSTEM_PROMPT, key never in
  any reason/log) → independent verifier added at close.
- L8 (2026-12-06): Independent verifier (gentle-ai-verify, scratch-copy isolation) passed S1-S4
  and the risk checks, with three advisory findings; a bounded hardening round fixed all three:
  `_redact` now covers `EXA_API_KEY` (key can no longer reach any `_describe_failure` log),
  title/url are length-bounded (MAX_TITLE_CHARS=120, MAX_URL_CHARS=200) and `format_results`
  neutralizes the `<web_search_results>` delimiters in every field at a fixed point (a hostile
  title cannot close the block; 5 worst-case results render 3102 chars, one closing tag).
  Doc corrected per parent decision: an unreadable settings document falls back to `load_settings`
  defaults like every other setting (search default on); only a *raising* settings provider turns
  the tool off — L7's earlier "unreadable ⇒ off" claim overstated the real behavior. Full core
  suite 1607 passed; focused 44 passed (spot-checked by parent).
- L9 (2026-12-06): Native review closed **approved** (lineage `review-762bf93606c6ae9c`, target
  `sha256:2a4eba74…6582b`, 3 lenses: risk on `opencode-go/glm-5.3`, resilience and reliability on
  `glm-5.3-flash`; ~0.49 total model cost; authority burned after acknowledgement). Eight advisory
  findings, all informational and non-blocking (recorded for later work, not this candidate):
  R1-001 residual prompt-injection influence via hostile page content (structural mitigations
  present and tested; reachable impact limited to biased reply wording/citations); R1-002 route the
  unavailable block's `code` through the same delimiter-neutralizing helper; R1-003 defense-in-depth:
  bearer header would survive a 301/302/303 redirect (build a no-redirect opener); R1-004 unreadable
  settings document re-enables search after an explicit off (same app-wide fallback policy; recorded
  as durability note); R3-001 widen `search_web`'s except ladder to enforce its never-raises contract
  (agent catch-all already bounds the harm); R3-002 comment inaccuracies: "five of six ship off" /
  "the one switch this section ships on" — actually two defaults are on (`destructiveAlwaysConfirm`,
  `webSearch`); R4-search-deadline the 15 s bound is per-socket, not a total deadline (hung DNS/
  drip-fed body can stall a turn); R4-thread-lifecycle a barged-in search keeps its executor thread.
  Delivery (push/PR) remains the user's decision under ordinary repository policy.
- L10 (2026-12-06): User approved the follow-ups ("go with the follow ups, also …"). Fixed in
  `97e8ae4`: R3-001 (except-Exception ladder in `search_web`, non-OSError transport failures →
  transport-error outcome), R4-search-deadline + R4-thread-lifecycle (total wall-clock budget via
  asyncio.wait with abandon-on-deadline and cancel-and-reraise on barge-in, plus a module-owned
  two-worker executor so searches can never stall camera capture), R3-002 comment accuracy (two of
  six switches ship on). Full core suite 1614 passed; `pnpm test` 615/615; focused 39 passed
  (spot-checked). Known remaining comment inaccuracies of the same kind, off-surface in that
  round: `src/pages/settings/tabs/permissions.ts:26` and
  `src/pages/settings/settings.ui.test.ts:1229` — delegated as a micro unit alongside the spoken-text
  feature. The spoken-text half of the same user message is tracked in
  `odd/tasks/spoken-text.md`.
