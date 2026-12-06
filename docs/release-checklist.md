# Release checklist — `Allice`

- **Current version (live tree):** `0.2.0` — carried by `package.json`, `src-tauri/Cargo.toml`,
  `src-tauri/Cargo.lock`, `src-tauri/tauri.conf.json`, `core/pyproject.toml` and `core/uv.lock`;
  `v0.1.3` is tagged on `d923189`, the merge
  commit of its version-bump PR, and that Release is published. Cutting a release is one act — merge the
  PR that bumps the version; the tag and the release build follow (§0).
- **Executed run recorded below:** `0.1.0`, the first release (2026-10-30). Its numbers, artifacts and
  evidence are that run's, kept as measured.

## 0. Automated release — merging the version-bump PR

`.github/workflows/release.yml` (GitHub Actions, `windows-latest`) replaces the manual build-and-stage
half of this checklist for 0.1.1 and later. Releasing is one act: **merge the PR that bumps the version
and stop there** — no `git tag`, no `git push origin v…`. `.github/workflows/tag-on-merge.yml` reads the
merged version, creates the tag and starts the build.

**The chain is two workflows, for one reason.** A tag pushed by a workflow's own `GITHUB_TOKEN` does
not fire a tag-push workflow run: GitHub suppresses events caused by that token so a workflow cannot
trigger itself into a loop. So `tag-on-merge.yml` pushes the annotated tag `v<version>`
(`Allice <version>`, the shape every tag in `git tag -l` has) on the PR's merge commit, then dispatches
`release.yml` through the Actions API at that tag ref — the one trigger that token can fire.
`release.yml`'s `workflow_dispatch:` entry exists only for this caller.

**When it does nothing.** `tag-on-merge.yml` runs when a PR closes against `main` and stops before any
tag if `merged` is false (a PR that was only closed). It skips with `v<version> already released;
nothing to do` when `git ls-remote --tags --refs origin` already has the tag, so a merge without a version
bump and a re-merge of an already-released tree both end there, with no build. Before tagging it also
refuses — creating no tag — when `package.json` or `core/pyproject.toml` disagree with
`src-tauri/tauri.conf.json`, or when the version is not `MAJOR.MINOR.PATCH`: a tag `release.yml` would
refuse would otherwise exist on the remote and block that version from ever being released.

**Fallbacks.** If the dispatch step fails *after* the tag was pushed, the tag is on the remote and a
re-run of the merge workflow would correctly only skip it; start the build by hand with
`gh workflow run release.yml --ref v<version>`. If the workflow cannot run at all — a fork PR gets a
read-only token, and the push needs `contents: write` — the old manual path still works:
`git tag -a v<version> -m "Allice <version>" <merge commit>` then `git push origin v<version>`, which
fires the tag-push trigger `release.yml` has always had.

The five steps `release.yml` runs once either entry starts it — unchanged by the chain:

1. **Duplicate-release refusal first** — `gh api …/releases/tags/<tag>`: only a parsed `HTTP 404`
   continues; `200`, an unparsed response or any other status stops the run *before* the ~1 h build,
   because a second publish would silently replace the bytes people already downloaded. Recovery from
   a Release left partially uploaded by a failed publish is manual: `gh release delete <tag>
   --cleanup-tag`, then re-run.
2. **Version guard** — the automated form of §1: the tag's version must equal
   `src-tauri/tauri.conf.json`, `package.json` and `core/pyproject.toml` (`src-tauri/Cargo.toml` is
   not read by this check).
3. **Build** — `pnpm install --frozen-lockfile` → `pnpm sidecar:build` → `pnpm tauri build`: §4's two
   commands without `release:stage`, which needs `core/dist-payload/<version>/manifest.json` and is
   therefore never run in CI.
4. **Package** — the bundler's `Allice_<version>_x64-setup.exe`, resolved by name from
   `src-tauri/target/release/bundle/nsis/` (never globbed), its lowercase SHA-256 in `SHA256SUMS.txt`,
   and the same exe zipped; the three files are also uploaded as a 7-day workflow artifact so a failed
   publish does not discard the build.
5. **Publish** — a GitHub Release `<productName> <version>` with the exe, the zip and `SHA256SUMS.txt`,
   the SHA-256 in the body, every action pinned to a full commit SHA. The GPU payload is **not**
   attached: `makensis` cannot carry it, and with no `payload/` folder beside the setup the finish page
   offers no GPU step — the installed app fetches it later from the payload Release (§0.1).

What stays manual, and is what the record below covers: §2 (dependency pass), §3 (gates), §5–§8 (the
install / chat / voice / diagnostics walk on the installed build) and §10 (cleanup). The workflow
publishes an installer; it runs no tests.

### 0.1. The CUDA payload Release — `payload-<version>`

The payload is never an asset of an installer Release (§0 step 5): it has a Release of its own, tagged
`payload-<version>` — `payload-1` today. One tag per payload version, never an in-place replacement,
and `--latest=false` on creation, so this Release is never the repository's latest one. Publish when
`PAYLOAD_VERSION` (`core/allice_core/voice/payload.py`) changes, or when the tree for a version that
is not published yet is rebuilt:

```powershell
pnpm payload:publish                                    # scripts/publish-payload.ps1
powershell -File scripts/publish-payload.ps1 -DryRun     # verify, map and plan; no network
```

The script hashes the staged `core/dist-payload/<version>/` tree against its own manifest (size and
sha256, in the pass that reads it) before uploading, uploads `manifest.json` plus one flat asset per
entry (`nvidia--cublas--bin--cublas64_12.dll`), and re-reads the Release afterwards: every expected
asset present exactly once, at the exact byte size; `-VerifyHashes` also downloads and re-hashes each
one. An existing `payload-<version>` tag is a refusal, never an overwrite — replaced bytes could never
verify against an installed app's `.complete` marker — and the script prints the one destructive
command with what it costs, for an operator to run on purpose.

No app release is needed for a new payload: the app names the tag from its own `PAYLOAD_VERSION`, so a
build carrying version `2` downloads `payload-2` through the same path and installs it under
`%APPDATA%\Allice\payload\cuda\2`, beside the version 1 tree. With no `payload/` folder beside the
app, Settings > Voice **Add GPU acceleration** downloads from that Release visibly — the detail line
names the manifest that was absent and the URL the bytes come from.

---

## The executed 0.1.0 run (first release)

Owner: tester (SP-8 node 6.3). This file **is** the artefact: it is the checklist that was executed,
with the evidence for every step pasted into its own slot. Every number below was produced by this
run on the final tree at `D:\Desarrollo\Repos\allice_project` on 2026-10-30, local time zone SA
Pacific (UTC−5). Where a step is not green, it says so and the ship line is answered accordingly.

- **Release version:** `0.1.0` — the first release; the product already carries it, so this run
  **verified** the three manifests agree and did not bump anything (the brief's version decision). The
  live tree is `0.2.0` today; see §0.
- **Operator:** SP-8 node 6.3 tester agent (DeepSeek V4.1 Flash), unattended session.
- **Machine:** Windows 10 Pro 10.0.19045 · Ryzen 5 3400G / RTX 3060 · mic `MME::Microphone (2- GENERAL WEBCAM)`.
- **Working tree:** `main` at `0d37bee` **plus the uncommitted SP-8 branch** (107 changed entries, 75
  files, +13 139/−970). **This is the tree the installer was built from** — ~~and the reason step 9 is
  BLOCKED rather than done~~ **and, at 16:48, the reason step 9 was blocked: the branch was committed
  and `v0.1.0` tagged on its last commit afterwards (step 9), so this tree is `b70fd93` today** —
  corrected 2026-10-30 22:22: the tag exists, so the block is the execution-time reading, not the state
  of record.

---

## 1. Version consistency — PASS

```text
package.json:3            "version": "0.1.0"
src-tauri/Cargo.toml:3    version = "0.1.0"
src-tauri/tauri.conf.json:4  "version": "0.1.0"
```

- All three agree on **`0.1.0`**; no file was edited.
- The installer's own filename carries it: `Allice_0.1.0_x64-setup.exe` (step 4).
- `/health` from the installed sidecar reports `"version": "0.1.0"`; the Diagnostics page draws
  `allice-core 0.1.0 · pid 9168 · port 50196` (step 8).

**The live tree today (`0.2.0`)** — the same consistency check, plus the file the automated guard in §0
also reads:

```text
package.json:3               "version": "0.2.0"
src-tauri/Cargo.toml:3       version = "0.2.0"
src-tauri/Cargo.lock:22      version = "0.2.0"
src-tauri/tauri.conf.json:4  "version": "0.2.0"
core/pyproject.toml:3        version = "0.2.0"
core/uv.lock:22              version = "0.2.0"
```

All six agree on `0.2.0`; `v0.1.1` is tagged on `a4911ef` and `v0.1.2` on `e89c4a4`. The workflow's guard compares `package.json`, `src-tauri/tauri.conf.json` and `core/pyproject.toml` (`Cargo.toml`, `Cargo.lock` and `uv.lock` are not read); this manual step stays the only place all six are listed.

## 2. Dependency pass closed (branch 7) — PASS, by record

Quoted from the dependency pass of 2026-10-30 — its map (the `§` references below) and its alert
triage — whose working notes are not part of this repository; not re-derived here.

| what                                 | record                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Counts (map §1)                      | `uv.lock` **119** `[[package]]` blocks (117 names, 108 installed), `Cargo.lock` **508** crates, `package.json` **5 runtime + 7 dev**, `pnpm-lock.yaml` 129 entries, `core/.python-version` **3.13**                                                                                                                                                                                                                                                                   |
| Do-not-bump list (map §9)            | `@jannchie/pixi-live2d-display` 1.4.0, `pixi.js` 8.22.0, the `tauri` 2.x family, `windows-sys` 0.61.2, `onnxruntime-gpu` 1.26.0 (`<1.27`), the cu12 pair, `pydantic-ai-slim ==2.61.0`, the `exclude-dependencies` guard, Python 3.13 — all unchanged                                                                                                                                                                                                                  |
| Net armed, still **no test CI** (map §14) | `.github/dependabot.yml` (3 `updates:` entries: npm `/`, cargo `/src-tauri`, uv `/core`), `SECURITY.md`, `CODEOWNERS`; `.github/workflows/` **did not exist** when this was measured (`Test-Path` → False), so every bump's evidence is a pasted transcript, never a PR check — **still true after §0**: `.github/workflows/release.yml` exists now, but it runs no test or lint, only a tagged build and publish                                                                                                                                                                                                               |
| Batches landed (map §15/§16)         | `a8875fa` cargo leaves, `e663449` cargo runtime, `6aee636` uv dev, `e69169c` uv runtime, `0d37bee` uv native; §15 records batches 1–2 **held** at the 7-day release-age window and the `tauri` 2.x lockstep, §16 records the four `uv` commits and the native hold table                                                                                                                                                                                              |
| Alerts (alerts §6, sign-off)         | **28 rows**: **1 open** (the GitHub moderate advisory, not identifiable from the tree), **5 unreachable** (`glib` 0.18.5 moderate; `proc-macro-error`, `zbus_names`, `zvariant`, `zvariant_derive` unmaintained — all cross-platform-only, `cargo tree -i` prints nothing for the host target), **5 held** (`@biomejs/biome` 2.6.4, `@types/node` 26.6.6, `tauri-plugin-single-instance` 2.5.5, `rustix`, `wasm-bindgen-futures`, each with its gate), **17 patched** |

**What "closed" means here.** It means GR-010's condition, quoted verbatim in the record:

> so the success condition is "every alert is patched, or documented as unreachable or deliberately
> held with a reason and a gate", never "zero alerts".

It does **not** mean zero alerts. One row is still open and is **not** resolved by this checklist:
the repository owner (`@lsandoval0000`, `.github/CODEOWNERS`) must open the GitHub **Security tab →
Dependabot alerts** and name that advisory's package/ecosystem/version. Measured today:
`pnpm audit --json` → 0 advisories over 129 deps; OSV over `uv.lock` → 0; OSV over `Cargo.lock` → 6
records over 5 crates (the five unreachable rows above). `cargo audit` is not installed.

## 3. Full gates on the final tree — PASS

Re-run in this pass, not quoted:

| layer     | command                                                                 | result                                                                              |
| --------- | ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| root      | `pnpm biome check .`                                                    | **Checked 101 files. No fixes applied.** (exit 0)                                   |
| root      | `pnpm exec tsc --noEmit`                                                | exit **0**, no output                                                               |
| root      | `pnpm test`                                                             | **32 files passed / 588 tests passed** (10.81 s)                                    |
| core      | `uv run ruff check .`                                                   | **All checks passed!**                                                              |
| core      | `uv run mypy .`                                                         | **Success: no issues found in 150 source files**                                    |
| core      | `uv run pytest -q`                                                      | **1524 passed, 15 deselected** in 74.17 s                                           |
| core      | `uv run pytest -q -m notepad`                                           | **6 passed, 1533 deselected** in 33.61 s (probe file on the Desktop, removed after) |
| core      | `uv run pytest -q -m gpu` (`ALLICE_MODELS_DIR=%APPDATA%\Allice\models`) | **5 passed, 1534 deselected** in 29.49 s                                            |
| src-tauri | `cargo fmt --check`                                                     | exit **0**, no diff                                                                 |
| src-tauri | `cargo clippy --all-targets -- -D warnings`                             | `Finished dev profile … in 0.93s`, exit **0**                                       |
| src-tauri | `cargo test`                                                            | **128 passed; 0 failed**                                                            |

Two preconditions are real and were honoured, not bypassed: `-m notepad` needs a file in the
Desktop folder (with only `desktop.ini` the 6th test fails on "No items match your search"), and
`-m gpu` needs `ALLICE_MODELS_DIR` because the suite's autouse fixture points `ALLICE_DATA_DIR` at
`tmp_path` (`map §16`). Both are documented in the README's gate table.

## 4. `pnpm bundle` — PASS, new artifact

```text
pnpm bundle  (sidecar:build + tauri build)            exit 0 in 7 m 30 s
  sidecar bundle ready: core\dist-sidecar\allice-core\allice-core.exe (1,047 files, 0.43 GB)
  skill sandbox:       core\dist-sidecar\allice-core\allice-sandbox.exe (8.0 MB, onefile)
  CPU shape (R-020):   no nvidia tree and no onnxruntime CUDA provider
  tauri:               Finished `release` profile in 1m 21s
  makensis:            Finished 1 bundle (152.42 MiB)
```

This 0.1.0 run predates the staging step: `pnpm bundle` is now
`sidecar:build && tauri build && release:stage`, and the last step (`scripts/stage-release.ps1`)
copies — never moves — the built setup and payload into a git-ignored `release/` at the project root.
The bundler's own copy, `src-tauri\target\release\bundle\nsis\`, is the build system's output, not the
artifact a person installs.

| field       | value                                                                                                                                                                   |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| path        | `release\Allice_0.1.1_x64-setup.exe`                                                                                                                                    |
| **size**    | **159 829 324 B** (152.43 MiB) — the 2026-10-31 build; a rebuild changes both numbers                                                                                   |
| **SHA-256** | **`2f55428e7dc0195bd294c6ec16a5774d5bf91d88a6a93ab69464a704dde4ce15`**                                                                                                  |
| beside it   | `release\payload\1\` (22 payload files plus `manifest.json`, 2 474 120 478 B) and `release\SHA256SUMS.txt` (24 lines: the setup, the manifest and the 22 payload files) |
| folder      | 25 files / 2 633 955 718 B                                                                                                                                              |
| built       | 2026-10-31 18:16:22 — the bundler's copy is byte-identical (same sha256)                                                                                                |

The finish page offers GPU acceleration only when `payload\1\manifest.json` sits **beside** the setup;
the installed app copies the payload from there after the click, so the setup never embeds it.

The 0.1.0 artifact this checklist itself built measured **159 827 390 B** /
**`130E0A138F0EEA629E0F2CD20523CB4FD7D3D3EF0ED70B4EB1DEB64E96DD4115`**, built 2026-10-30 16:48:59 at
`src-tauri\target\release\bundle\nsis\Allice_0.1.0_x64-setup.exe` — `release/` did not exist yet.
For that build this is a **third distinct hash**: the 8.6 artifact was `159 822 791 B` /
`38E9611D…C94E99D` and the 8.6b artifact `159 833 973 B` / `19A0098A…AA57EF`. It is **not**
identical to `19A0098A…`, so the source change (the confirm-window lifecycle) did land in the
artifact; the size delta against 8.6b is −6 583 B and against 8.6 +4 599 B, consistent with the
`confirm.ts` rewrite and the `sandbox.py`/`gate.py` edits it ships.

## 5. Clean-profile install re-run (4.4's method) — PASS

| step                              | evidence                                                                                                                                                                                                                                                                                                                                                                                                          |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| non-elevated install              | `admin=False` for the launching shell; `setup.exe /S` → **exit 0 in 21 s**                                                                                                                                                                                                                                                                                                                                        |
| install tree                      | `%LOCALAPPDATA%\Allice` → **1050 files / 489 117 747 B**; `allice.exe` 29 869 056 B, `sidecar\allice-core.exe` 28 393 146 B, `sidecar\allice-sandbox.exe` 8 437 285 B                                                                                                                                                                                                                                             |
| shortcuts/registry                | `Allice.lnk` in the Start menu; `HKCU\…\Uninstall\Allice` present                                                                                                                                                                                                                                                                                                                                                 |
| launch                            | installed `allice.exe` with `PATH=C:\Windows\system32;C:\Windows;C:\Windows\System32\Wbem;C:\Windows\System32\WindowsPowerShell\v1.0`, `ALLICE_DATA_DIR=%TEMP%\opencode\sp8_63\home` (empty of `settings.json`), `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9333`; `/health` `{ok:true, version 0.1.0, models: mimo-v2.6-flash ×3}`                                                           |
| **first launch opens the wizard** | CDP targets right after launch: `Allice Setup` / `http://tauri.localhost/wizard.html` **and** the hidden chat. Screenshot `docs/e2e-evidence/raw/sp8-6.3-wizard-open.png`                                                                                                                                                                                                                                         |
| **finishing it reveals the chat** | every step was walked with `Skip this step` (for the four call steps) + `Continue`; `Finish setup` wrote `settings.json` (**896 B**) and the wizard window closed itself — the CDP eval died mid-return with the window, which is the close. Only the chat target remained, `visibilityState:"visible"`, `#chat-composer` present and non-zero, body: "No messages yet. Say hello…" (`sp8-6.3-chat-revealed.png`) |
| real chat turn                    | 16:50:39 `reply.start model:mimo-v2.6-flash` → streamed `reply.delta` → `reply.done` 16:50:45, footer "¡Hola! Soy Allice, tu compañera de escritorio…", mood `happy`                                                                                                                                                                                                                                              |
| avatar                            | not part of node 6.3 and left off in this home (`avatar.enabled:false`); 4.4's PASS stands as the record for it                                                                                                                                                                                                                                                                                                   |
| voice turn                        | in step 6                                                                                                                                                                                                                                                                                                                                                                                                         |
| memory across restart             | not part of node 6.3; 8.6's scenario-5 PASS stands as the record                                                                                                                                                                                                                                                                                                                                                  |

Honest limits: this is the **same-user** clean-profile run 4.4 recorded (no second Windows account
was created), and the isolated home is `ALLICE_DATA_DIR`, so the real `%APPDATA%\Allice` was never
written (step 10 hashes it).

## 6. E2E green — PASS (record + one live confirmation)

The five scenario verdicts stand as `docs/e2e-runbook.md` records them; they were **not** re-run:

| scenario                                         | verdict in the runbook                                                                                                                                                                                                |
| ------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1 · a spoken turn, start to spoken reply         | **PASS** (§4): PTT, tray and VAD paths; 10/10 `reply.start` named `mimo-v2.6-flash`; counters 12 ok / 2 failed / 0 barged-in / 1 cancelled                                                                            |
| 2 · one task, three applications                 | **PASS** (§5) on the rebuilt installer: attempt B `task.done {"ok":true,"steps":33}` with **5 charged** actions; attempt A recorded beside it (`step budget exhausted after 12 steps`) and the 8.1 fingerprint absent |
| 3 · proposal, reviewed, accepted, restarted, run | **PASS** (§6): accept 422 on a blocking dry run, promote 409, the 3.3 artefact quarantined and refusing to run                                                                                                        |
| 4 · "what do you see?"                           | **PASS (smoke only)** (§7): `/vision/status` on the installed build                                                                                                                                                   |
| 5 · memory across a restart                      | **PASS** (§8): Spanish rows, same ids after tray Quit + relaunch, recall on `mimo-v2.6-flash`                                                                                                                         |

One live confirmation on **this** artifact that nothing regressed (both through the app's own path):

- **Chat turn** — 16:50:39–16:50:45, served by **`mimo-v2.6-flash`** (event + footer agree).
- **Voice turn** — acoustic injection, disclosed: `q1.wav` (a pre-recorded question, SAPI voice) was
  played to `Speakers (USB AUDIO)` while the app captured `MME::Microphone (2- GENERAL WEBCAM)`; no
  person spoke. Result: `voice.state listening 16:57:14 → thinking 16:57:17 → speaking 16:58:18 →
  idle 16:58:26`; `transcript.final "What is a pendulum in one sentence?"` (16:58:15.140);
  `reply.start model:mimo-v2.6-flash` (16:58:15.822); `tts.start voice:af_heart` (16:58:20.702) →
  `tts.end` (16:58:26.231). Latency record: `status:"ok"`, `stt_ms 58 003`, `llm_first_ms 2 794.9`,
  `total_ms 64 340.5` — **on CPU STT** (`sttDevice:"cpu"`, `whisper medium int8 on cpu (CPU fallback:
  degraded)`) because this isolated home carries no CUDA payload; GR-005's 3 600 ms gate is not
  re-measured here and its 8.6 record (p95 5 016 ms on `cuda/int8`) still stands as NOT MET. Three
  `failed "no speech recognised"` records in the same session are room-noise VAD bursts (STT-side,
  unchanged from 8.6's issue 5).

## 7. The last unverified change — confirm-window lifecycle, witnessed live twice — PASS

Fixture (no repo file touched): `%TEMP%\opencode\sp8_63\home\skills\delete-a-note` — `SKILL.md`
declaring `capabilities: [fs.delete]`, `allowed_paths: [<home>/fixture]`, `entry:
scripts/delete_note.py`; a second skill `delete-a-note-two` (same capability, `victim2.txt`) so two
runs can overlap. Trust was walked through the live route: `draft` (scan) → `reviewed` → `trusted`
(HTTP 200 twice). `permissions.destructiveAlwaysConfirm: true`, so every `fs.delete` asks.

### (i) An unanswered confirmation expires and the window closes itself

Two independent samples, because the first one's DOM read landed before the page's own poll.

|                       | sample 1                                                                                                                                                                                                                  | sample 2 (instrumented)                                                                                                      |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| run                   | `skill-delete-a-note-040e5527`                                                                                                                                                                                            | `skill-delete-a-note-cac4c41b`                                                                                               |
| `requestId`           | `292a5186f38644e9a4890eddf111a622`                                                                                                                                                                                        | `042661ba3b154cfdac37042f03961e5a`                                                                                           |
| request raised        | 16:51:50.645 (`expiresAt` −90 s = creation)                                                                                                                                                                               | epoch 1793397284.214                                                                                                         |
| **queue empties**     | **16:53:20.582** (`GET /control/pending` → `requests: []`)                                                                                                                                                                | **16:56:14.372**                                                                                                             |
| `permission.resolved` | 16:53:20.663 `decision:"timeout"`                                                                                                                                                                                         | 16:56:14.214 (audit row)                                                                                                     |
| **window disappears** | **16:53:21.218** → **636 ms** after the queue emptied                                                                                                                                                                     | gone by +2 s (target list has no `confirm.html`)                                                                             |
| **both answers dead** | not sampled before close (DOM at +0.5 s still read enabled — the page's poll had not fired yet)                                                                                                                           | **`approveDisabled:true, denyDisabled:true`** with the latch sentence, recorded **0.24 s after expiry** and before the close |
| audit row             | `decision:"timeout"`, `outcome:"denied"`, detail `"fs.delete path=victim.txt — no answer arrived within 90 s, so the confirmation expired without an answer"`                                                             | same shape, same sentence                                                                                                    |
| the run's own error   | `task.error "SkillCallDenied: fs.delete was refused: the user did not approve this action"` after **90.4 s** — the sandbox's **120 s** bound outlived the 90 s gate window, so no `the skill did not finish within 120 s` | same                                                                                                                         |
| victim                | `home\fixture\victim.txt` still 11 B                                                                                                                                                                                      | still 11 B                                                                                                                   |

Sample 2's observer record (`localStorage`, read back from the chat page — same origin):

```json
[
  {
    "t": 1793397286203,
    "a": false,
    "d": false,
    "status": "",
    "task": "skill-delete-a-note-cac4c41b"
  },
  {
    "t": 1793397374454,
    "a": true,
    "d": true,
    "status": "This request is no longer waiting for an answer — nothing is left to answer.",
    "task": "skill-delete-a-note-cac4c41b"
  }
]
```

### (ii) With a window open, the page adopts the newer request and the click answers **that** id

1. `POST /skills/delete-a-note/run` → `skill-delete-a-note-0a4cfcd1`, request
   `09fc8cb7ec704edf9356af83e5d34261`, window drawn (`fs.delete path=victim.txt`, both answers live).
2. `POST /skills/delete-a-note-two/run` **while that window is open** → `skill-delete-a-note-two-60a719c8`,
   request `82130d1c3040479dad854bf01d3a288f`. The queue now holds both.
3. `POST /control/requests/09fc8cb7…` (answered elsewhere, standing in for an expiry) → `200
   {"decision":"denied","resolved":true}`; the queue holds only B.
4. The **same window** (no new `confirm.html` target was created) redrew for B within one poll:
   `confirm task: skill-delete-a-note-two-60a719c8`, summary `fs.delete path=victim2.txt`, both
   answers live. Observer: card swapped at `t=1793397265703` from `…-0a4cfcd1` to `…-60a719c8`.
5. A **real CDP mouse click** on Deny at `(406.5, 250.75)`.

Result: `GET /control/pending` → empty; the window closed; the audit row written by the click is

```json
{
  "ts": "2026-10-30T21:54:33.949Z",
  "taskId": "skill-delete-a-note-two-60a719c8",
  "step": 1,
  "tool": "fs.delete",
  "capabilities": ["fs.delete"],
  "decision": "denied",
  "args": { "path": "victim2.txt" },
  "outcome": "denied",
  "detail": "fs.delete path=victim2.txt",
  "durationMs": null
}
```

i.e. the click answered **B** (`victim2.txt`), not the stale `09fc8cb7…` A2 (whose own row, written
by the out-of-band POST, is `…0a4cfcd1 … args victim.txt` at 21:54:24.796). A stale post would have
404'd and left B waiting; B did not stay. `victim.txt` and `victim2.txt` are both intact.

Note on the first, discarded attempt: a second run of the **same** skill is refused by the runner
("`delete-a-note` is already running … wait for that run to finish"), so the second request has to
come from a second skill — that is why `delete-a-note-two` exists. That refusal is not a
confirm-window defect and is recorded rather than worked around.

## 8. Diagnostics exported — PASS

Settings → Diagnostics (7th tab), a real click on `[data-tab="diagnostics"]`:

- **"Copy diagnostics"** (real click) put **4 197 characters** of JSON on the Windows clipboard
  (`Get-Clipboard`), which parsed. Trimmed excerpt (`sp8-6.3-diagnostics-clipboard.json`):

```json
{"sidecar":{"version":"0.1.0","pid":9168,"port":50196},
 "voice":{"state":"ready","detail":"voice: listening on MME::Microphone (2- GENERAL WEBCAM); whisper medium int8 on cpu (CPU fallback: degraded)",
          "facts":{"sttDevice":"cpu","sttModel":"medium","ttsModel":"82m","ttsVoice":"af_heart","capture":"running"}},
 "memory":{"state":"ready","facts":{"enabled":"true","facts":"0","episodes":"1","messages":"4","model":"BAAI/bge-small-en-v1.5","extractor":"true"}},
 "control":{"state":"ready","facts":{"enabled":"true","uia":"available","plannerModel":"mimo-v2.6-flash","pending":"0"}},
 "vision":{"state":"off","detail":"the webcam is switched off in Settings"},
 "models":{"chat":"mimo-v2.6-flash","vision":"mimo-v2.6-flash","utility":"mimo-v2.6-flash"},
 "gpu":{"available":true,"name":"NVIDIA GeForce RTX 3060","totalMb":12288,"usedMb":858,"detail":"nvidia-smi answered in 77 ms"},
 "endpoint":{"state":"unknown","url":"https://opencode.ai/inference/go/v1/models","status":null},
 "errors":[ 9 records ]}
```

The rendered page agreed: "allice-core 0.1.0 · pid 9168 · port 50196", `sttDevice: cpu`, `facts: 0`,
GPU 858/12288 MB, "9 of 9 shown" warnings, and the error ring's own entries (the CUDA fallback
warnings and the sandbox launcher-pid notices) — `sp8-6.3-diagnostics.png`.

- **The Startup toggle reads the registry truthfully.** Before any click, with no
  `HKCU\…\Run\Allice` value, the box was **unchecked** and said "Allice does not start with Windows.
  Turn this on to start her when you sign in." A real click wrote the value —
  `"C:\Users\Luis\AppData\Local\Allice\allice.exe"` (quoted, read back from the registry) — the box
  went checked and printed the same path. A second click removed the value, the box went unchecked
  and the sentence returned. The control was **enabled** (release build, so the debug-only "disabled
  with a reason" state does not apply), and it was left **off**.

## 9. `git tag` — ~~**BLOCKED: no tag was created**~~ **DONE: `v0.1.0`, annotated, on `b70fd93`** — corrected 2026-10-30 21:55: the SP-8 branch was committed and the tag created on its last commit after this run ended, so the block below records the state as executed, not the state of record; the measured tag facts close this step

**As executed (16:48) — the blocked reading, kept verbatim.**

```text
HEAD   = 0d37bee  "chore(deps): bump hf-xet in the native batch, and measure the CUDA stack at its ceiling"
branch = main
git status --porcelain → 107 entries  (75 files changed, +13 139 / −970)
git tag --list → (empty)
```

The artifact in step 4 was built from the **working tree**, and that tree is not `0d37bee`:
`src/pages/confirm/confirm.ts`, `core/allice_core/skills/sandbox.py` (`DEFAULT_TIMEOUT_S` 60 → 120),
`core/allice_core/control/gate.py`, `README.md`, `docs/e2e-runbook.md` and the whole 8.1–8.5 branch
are uncommitted. A `git tag v0.1.0` today would tag a commit that does **not** contain the code the
installer shipped — the tag would be false. The brief forbids committing source changes here, so the
tag step stops and reports:

- **What would unblock it:** the orchestrator (or whoever owns the commits) commits the SP-8 branch,
  then a tag can be created with:
  `git tag -a v0.1.0 -m "Allice 0.1.0 — artifact sha256 130E0A13…DD4115; gates: pytest 1524 / vitest 588 / cargo 128"`.
- ~~**No tag exists** (`git tag --list` is empty), so nothing downstream may assume one.~~ **The tag
  exists: `v0.1.0`, annotated, on `b70fd93`** — corrected 2026-10-30 21:55: it was created after this
  run, on the commit that carries the whole SP-8 work; `git tag --list` now prints `v0.1.0`, and the
  code block and paragraphs above describe the state at 16:48, not the state today.

**Corrected 2026-10-30 21:55 — the tag, its target and its message, measured on this machine.**

```text
git cat-file -t v0.1.0            → tag          (annotated, not lightweight)
git rev-parse 'v0.1.0^{commit}'   → b70fd93f00f9ab48778c7c67a94b3e428d5f97bb
that commit's committer date      → 2026-10-30T17:09:52-05:00
tag object's tagger date          → 2026-10-30T17:09:58-05:00
git log --oneline -1 at tag time  → b70fd93 docs: the README, the runbook and the release checklist
                                    describe the shipped build (SP-8 3.2, 6.1-6.3, 7.5)
tag message                       → Allice 0.1.0 — artifact sha256
                                    130E0A138F0EEA629E0F2CD20523CB4FD7D3D3EF0ED70B4EB1DEB64E96DD4115;
                                    gates: pytest 1524 / vitest 588 / cargo 128
```

- **The tag's commit was `HEAD` when the tag was created.** The tag object is six seconds younger than
  the commit it names (`17:09:58` vs `17:09:52`, both −05:00) and no commit landed in between, so no
  other commit can be the target.
- **It contains the whole SP-8 work:** the ten commits the release made on `0d37bee`, in order —
  `01a3fb2`, `ec94ff3`, `9ad170e`, `8f27793`, `b91feed`, `6f8955b`, `1ab4a56`, `9628da2`, `9d8ec38`,
  `b70fd93` (`git rev-list --count 0d37bee..b70fd93` = **10**).
- **Its message carries step 4's artifact and the shipped gates:** sha256 `130E0A13…DD4115` — the
  file this checklist built and installed (`159 827 390 B`) — with **pytest 1524 / vitest 588 /
  cargo 128**, the numbers §3 measured. So `v0.1.0` names a commit that contains the code the
  installer was built from, which is exactly the condition step 9 was waiting for.

## 10. Cleanup — PASS

| item               | result                                                                                                                                                                                                                                                       |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| uninstall          | `uninstall.exe /S` non-elevated → **exit 0 in 2 s**; install dir, `Allice.lnk` and the `Uninstall\Allice` key all gone                                                                                                                                       |
| autostart          | `HKCU\…\Run\Allice` **absent** (toggled on then off in step 8; verified empty)                                                                                                                                                                               |
| processes          | `Get-Process allice*` → **0**                                                                                                                                                                                                                                |
| `%APPDATA%\Allice` | **byte-identical**: 49 files / **4 540 029 571 B** before and after, aggregate SHA-256 **`751B5058311523C6ABF1EB810B8A3A47CF36CB7E3E4B7CC855E225301B1CBBBF`**, `Compare-Object` → **0 differing lines**                                                      |
| fixtures           | `home\skills\delete-a-note`, `home\skills\delete-a-note-two` and `home\fixture\` were inside the isolated home; the `models` **junction was deleted before the directory** (so the real cache was never traversed) and `%TEMP%\opencode\sp8_63\home` is gone |
| Desktop            | the `-m notepad` probe file was removed (`Desktop` holds `desktop.ini` only)                                                                                                                                                                                 |
| evidence kept      | `docs/e2e-evidence/raw/sp8-6.3-*` (15 files: events, audit rows, confirm timeline/observer/DOM/screenshot, diagnostics JSON + PNG, autostart states, wizard and chat screenshots, bundle log)                                                                |

## Ship?

**All ten checks pass**, ~~except the tag, which is blocked by an uncommitted working tree, not by a
red gate. As a _release candidate_ this build is green; as a _tagged release_ it is not yet
shippable, because the tag would name a commit that does not contain it.~~ **the tag included:
`v0.1.0`, annotated, on `b70fd93`** — corrected 2026-10-30 22:22: the SP-8 tree was committed and
tagged after this run ended, so as a _tagged release_ this build is shippable; the one commit after the
tag (`19d29a8`, the bookkeeping that carried this correction) was made deliberately and leaves `v0.1.0`
on `b70fd93`.

- **Artifact:** `Allice_0.1.0_x64-setup.exe`, **159 827 390 B**, sha256
  **`130E0A138F0EEA629E0F2CD20523CB4FD7D3D3EF0ED70B4EB1DEB64E96DD4115`**, built 2026-10-30 16:48:59.
- **Gates it shipped with:** biome 101 files clean · tsc 0 · **vitest 588 / 32 files** · ruff clean ·
  mypy 150 files · **pytest 1524 passed / 15 deselected** · `-m notepad` **6** · `-m gpu` **5** ·
  cargo fmt/clippy clean · **cargo test 128**.
- **Version:** 0.1.0 in `package.json`, `Cargo.toml` and `tauri.conf.json`; installer name carries it.
- **Tag:** ~~**none** — `v0.1.0` is blocked until the SP-8 tree is committed (step 9).~~ **`v0.1.0`**,
  annotated, on `b70fd93f00f9ab48778c7c67a94b3e428d5f97bb` (`git rev-parse 'v0.1.0^{commit}'`) —
  corrected 2026-10-30 22:22: it was created 2026-10-30 17:09:58 −05:00, six seconds after that commit's
  committer date, so it names the `HEAD` that already carried the whole SP-8 work and the artifact in
  step 4; the single commit after it, `19d29a8`, is deliberate bookkeeping and does not move the tag.

This section is the 0.1.0 ship record; for the artifact the build produces now, step 4's `release/` row is
the one to read (`release/` holds the setup, `payload/1/` and `SHA256SUMS.txt`).
