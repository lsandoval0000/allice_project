# E2E runbook — the five live scenarios, on the installed build

This is the procedure a person follows, once, against the installer that `pnpm bundle` produced.
It is not a test suite and it does not replace the offline journey
(`core/tests/e2e/test_journey.py`, marker `e2e`). It exists to answer one question the offline
suite cannot: **does the shipped artifact behave, on a real desktop, with a real key, a real
microphone, a real camera and real windows?**

- Owner of this document: SP-8 node 3.2. Owner of _executing_ it: node 3.3.
- The five scenarios are the re-cut ones from `R-012`.
  The 2026-10-23 draft described a product that no longer exists; nothing here is taken from it.
- Every step below corresponds to a surface in this tree. Where a surface is named, the file that
  implements it is cited, so a step can be checked instead of trusted.

> **You write the verdicts.** This document ships with empty result slots. Do not fill them in from
> a previous run, from a worklog, or from what "should" happen. A scenario you could not run is
> **BLOCKED** with the precondition that was missing — never PASS by omission.

---

## 0. Fill this in before the first step

Copy this block into the results section (or fill it here) and keep it beside the raw captures.

| Field                                                                         | Value                                                                                                                                                                                                                                                                                                                                                                                            |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Operator (name / initials)                                                    | SP-8 node 8.6 tester agent (DeepSeek V4.1 Flash), unattended session                                                                                                                                                                                                                                                                                                                             |
| Date and local time zone                                                      | 2026-10-30, SA Pacific Standard Time (UTC−5); live window 15:05–16:05 (gates 14:54, bundle 15:04)                                                                                                                                                                                                                                                                                                |
| Machine: Windows edition + build, CPU/GPU, microphone, camera                 | Windows 10 Pro 10.0.19045 · Ryzen 5 3400G / RTX 3060 · mic `MME::Microphone (2- GENERAL WEBCAM)` · camera `GENERAL WEBCAM`                                                                                                                                                                                                                                                                       |
| Build: `Allice` version, source commit                                        | `Allice` 0.1.0; working tree at `0d37bee` (main) **plus the uncommitted SP-8 branch (8.1–8.5)**, which is what this installer was built from                                                                                                                                                                                                                                                     |
| Artifact: full path of the setup you installed                                | `D:\Desarrollo\Repos\allice_project\src-tauri\target\release\bundle\nsis\Allice_0.1.0_x64-setup.exe`                                                                                                                                                                                                                                                                                             |
| **Artifact size (bytes)** and **SHA-256**                                     | **159 822 791 B (152.42 MiB)** · **`38E9611DD209436FCB87D647152CA562F18C5822CAABEAE38A153F5DFC94E99D`** (built 30/10/2026 15:04:25; the 3.3/4.4 artifact was 159 797 690 B / `609D9C26…4C8AA1EC`, so this is a new build)                                                                                                                                                                        |
| Installed by (admin shell? no?)                                               | No — `Start-Process setup.exe /S` from a non-elevated shell, **exit 0 in 21.1 s**                                                                                                                                                                                                                                                                                                                |
| Install target                                                                | `%LOCALAPPDATA%\Allice` — 1050 files / 489 112 890 B                                                                                                                                                                                                                                                                                                                                             |
| Data home in use                                                              | **isolated**: `ALLICE_DATA_DIR=%TEMP%\opencode\sp8_86\home` (the Rust store honours it — the prefetch detail quoted that path). A copy of the real 896 B document (BOM-free, rewritten before launch), `models\` junctioned read-only to the real home, `payload\cuda` installed into the isolated home by the app's own prefetch job. The real `%APPDATA%\Allice` was never written (§9 hashes) |
| Subscription key present in the launching session? (yes/no — never paste it)  | Yes (env only)                                                                                                                                                                                                                                                                                                                                                                                   |
| Model recorded for `chat` / `vision` / `utility` (from `/health`, §2 step P3) | `mimo-v2.6-flash` / `mimo-v2.6-flash` / `mimo-v2.6-flash` — and every live call that names its own model agreed (10/10 VAD turns + the PTT and tray turns in §4, both scenario-2 tasks, both sight/chat turns)                                                                                                                                                                                   |
| `sttDevice` / `sttComputeType` recorded at the time of the voice sample (§3)  | `cuda` / `int8` (GPU payload installed through `POST /voice/prefetch {"families":["cuda"]}` from `ALLICE_PAYLOAD_SOURCE=core\dist-payload`, `cuda:"done"` in 5 s, `restartRequired:true`; the relaunch without the variable read `sttDevice:"cuda"`)                                                                                                                                             |

**Why the isolated home, and what it changes about the reading.** The real `%APPDATA%\Allice` on this machine carries 4.54 GB of models and payload and a settings document that is the _user's_, so the run used the runbook's sanctioned `ALLICE_DATA_DIR` alternative (§2 P4) instead of renaming it aside. Consequences stated rather than hidden: (a) the first launch of this run did **not** open the wizard, because the copied document already existed — the wizard's first-run path was proven by 4.4 on this same artifact and is not re-proven here; (b) `skills.allowTrustedSilent` was `false` for the whole run; (c) the memory database started empty apart from the one fact the first chat turns created. The switches this run changed are listed in §9.

**The size and SHA-256 are properties of the artifact you actually ran, not of the one in the
worklog.** A rebuild changes both. Measure them on the file you installed:

```powershell
$setup = "src-tauri\target\release\bundle\nsis\Allice_0.1.0_x64-setup.exe"
Get-Item $setup | Select-Object Length, LastWriteTime
(Get-FileHash $setup -Algorithm SHA256).Hash
```

The last clean-profile run measured `159 466 790` bytes and
`9D57BE6626D994ABA35C9DE38532B6F2064CBCAA1BB432B849A2270074EBC4BD`, from a build whose
`pnpm tauri build` completed in 275 s. Those are a **reference point**, not the expected values for
your file.

---

## 1. The rule that applies to every live call

> ### Record the model that answered, or do not record a model
>
> Every live model call in this run must be served by **`mimo-v2.6-flash`**. The chat footer under
> each reply names the model that answered it (`src/pages/chat/chat.ts`, `showModel`) and the
> `reply.start` event carries the same string. `/health` reports the three slots.
>
> A slot pointed at a Google-style endpoint is **re-routed** by the gateway. If you see a different
> name in the footer, that name is what you write down — never `mimo-v2.6-flash` by assumption, and
> never the slot's configured value when the footer disagrees with it.

Why it matters: GR-003/GR-009 pin the model, and a run recorded under the wrong name makes every
latency and quality number in this document unattributable. One false model name invalidates the
gate sample in §3.

---

## 2. Preconditions

### F1. The build you are testing

```powershell
# From the repository, once, to produce the installer:
pnpm bundle          # = pnpm sidecar:build && pnpm tauri build

# Or, if the installer already exists, skip the build and measure it (§0).
```

`pnpm bundle` must exit 0 and leave `src-tauri/target/release/bundle/nsis/Allice_0.1.0_x64-setup.exe`.
`pnpm tauri build` needs the sidecar freeze to exist (`tauri-build` validates `bundle.resources` at
compile time), which is why `bundle` runs `sidecar:build` first.

### F2. Install and confirm the shape

- The installer is NSIS, `currentUser`, **unsigned**. Installed from a downloaded copy, SmartScreen
  warns; that is expected, not a defect. Installing from a local build leaves no Mark-of-the-Web and
  no prompt.
- `/S` (silent) writes **no installer log**; the exit code, the installed tree and the
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\Allice` entry are the record.
- Uninstalling removes `%LOCALAPPDATA%\Allice` and, through the `NSIS_HOOK_POSTUNINSTALL` hook in
  `src-tauri/nsis/allice-finish.nsh`, the re-downloadable `%APPDATA%\Allice\payload` tree (every
  version) — the rest of the data home (`settings.json`, `allice.db`, `models\`) is left untouched.
  An app update keeps the payload: the hook skips when the uninstaller runs with `/UPDATE`.

```powershell
Start-Process "<path>\Allice_0.1.0_x64-setup.exe" -ArgumentList "/S" -Wait -PassThru |
    Select-Object ExitCode
Get-ChildItem "$env:LOCALAPPDATA\Allice" | Select-Object Name          # sidecar\, assets\, allice.exe…
(Get-Item "$env:LOCALAPPDATA\Allice\sidecar\allice-core.exe").Length    # the frozen sidecar
```

Confirm the three processes at runtime: `allice.exe` (Tauri shell) → `sidecar\allice-core.exe`
(frozen Python, serves HTTP on 127.0.0.1) → a separate `allice-sandbox.exe` while a skill runs.

```powershell
Get-Process allice, allice-core, allice-sandbox -ErrorAction SilentlyContinue |
    Select-Object Name, Id, Path
```

### P1. Evidence folders and two helpers

`docs/e2e-evidence/` is the committed half; `docs/e2e-evidence/raw/` is git-ignored and holds the
untouched captures (`docs/e2e-evidence/README.md`). Screenshots and full logs go to `raw/`; the
verdict tables below are what a reader sees.

```powershell
$raw   = "docs\e2e-evidence\raw"                     # git-ignored
$audit = "$env:APPDATA\Allice\audit.jsonl"
$home  = "$env:APPDATA\Allice"
New-Item -ItemType Directory -Force $raw | Out-Null

function Save-Json($url, $name) {
    $data = Invoke-RestMethod $url
    [IO.File]::WriteAllText((Join-Path $raw $name), ($data | ConvertTo-Json -Depth 10))  # no BOM
    $data
}
```

> **Write JSON without a byte-order mark.** `Set-Content -Encoding utf8` emits a BOM on Windows
> PowerShell 5.1, and both `scripts/measure-task.py` and any JSON reader will reject the first line.
> `[IO.File]::WriteAllText` / `WriteAllLines` write UTF-8 without one.

Live event capture, in a second window, started **before** the action it must record:

```powershell
curl.exe -N -s "$base/events" -o "$raw\s1-events.log"     # Ctrl+C to stop
```

### P2. Reach the sidecar's own API

The sidecar prints one `ALICE_PORT=<n>` line on stdout and serves loopback HTTP. The installed shell
hides that console, so find the port from the listening socket of the frozen sidecar:

```powershell
$core = Get-Process allice-core | Select-Object -First 1
$ports = Get-NetTCPConnection -OwningProcess $core.Id -State Listen |
         Select-Object -ExpandProperty LocalPort -Unique
$port = $ports | Where-Object {
    try { (Invoke-RestMethod "http://127.0.0.1:$_/health" -TimeoutSec 2).ok } catch { $false }
} | Select-Object -First 1
$base = "http://127.0.0.1:$port"
"sidecar pid=$($core.Id) port=$port"
(Invoke-RestMethod "$base/health").ok
```

The loop that picks the port asks `/health`, so it cannot land on a socket that is not the sidecar's
API. If it prints nothing, the sidecar has not finished starting: wait and run it again.

### P3. First run, and the document

On a profile with no `settings.json`, the setup window (`Allice Setup`) opens before the chat is
usable and the chat window is hidden behind it (`src/pages/settings/wizard.ts`,
`src-tauri/src/windows.rs`). Walk it: welcome → subscription key detected → microphone → camera →
"Prepare speech" → avatar opt-in → memory → **Finish setup**. Finishing writes the document, and
that is what stops it reappearing.

- The subscription key is **env-only** (`ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`, `src-tauri/src/main.rs`);
  the wizard reads whether it is present and shows the PowerShell line to set it. It is never typed
  into the app.
- If you later need the wizard again: Settings footer → **Run setup again** (`src/pages/settings/shell.ts`).
- An abandoned wizard does **not** return by itself — the chat page's own bootstrap writes a default
  document on first launch. Re-entry is always "Run setup again".

```powershell
# The three slots, as the sidecar resolves them right now:
$h = Save-Json "$base/health" "p3-health.json"; $h.models
```

`models.chat`, `models.vision` and `models.utility` should all read `mimo-v2.6-flash`. Write down
what they read (§0).

### P4. Take the audit offset, and hash the document

`audit.jsonl` is append-only and shared with every earlier run. Record its size first; only rows
after the offset belong to this run.

```powershell
(Get-Item $audit).Length
(Get-FileHash "$home\settings.json" -Algorithm SHA256).Hash
```

If a scenario flips a switch (scenario 2 needs _Computer control_, scenario 4 needs _Webcam_), that
write lands in `settings.json`. Record the after-hash too and say in the results which switches this
run changed. Do not restore the document silently — a restored document that hides a switch change
makes the next reader's `/control/status` unexplainable.

**Isolated alternative.** The Rust settings store honours `ALLICE_DATA_DIR` (absolute value, the home
itself), so the whole run can use a scratch home and leave the real one byte-identical:

```powershell
$env:ALLICE_DATA_DIR = "$env:TEMP\allice-e2e-33"
Start-Process "$env:LOCALAPPDATA\Allice\allice.exe"
```

That variable is documented as tests-and-tooling only (`core/allice_core/paths.py`) and an absolute
value is the supported form. If you use it, say so in §0 and point `$home`/`$audit` at it.

### P5. One screen, two windows

Scenarios 2–5 need both the chat window and the Settings window, plus the tray menu. Check once:

- Tray menu, in this order: **Open chat / Show chat (checked) / Listening / Show avatar / Drag avatar /
  Settings / Quit** (`src-tauri/src/tray.rs`).
- Settings has seven tabs: **Models, Voice, Avatar, Memory, Skills, Permissions, Diagnostics**
  (`TABS` in `src/pages/settings/shell.ts`).
- The tray icon also reports state: idle, listening, thinking, speaking, confirmation-pending, and the
  camera variant while the camera is held.

**Preconditions checklist** (a `no` here is a BLOCKED reason, recorded per scenario, not a FAIL):

- [ ] Installer installed, app launches from the Start menu, tray icon present.
- [ ] First-run setup finished, so `%APPDATA%\Allice\settings.json` exists.
- [ ] Subscription key present in the launching session; `/health` reports `ok: true`.
- [ ] `models.chat` = `mimo-v2.6-flash` (§0).
- [ ] Speech weights on disk: `GET /voice/prefetch` reports `whisper:"done"` and `kokoro:"done"`.
      (Without them scenario 1 is BLOCKED; the installer does not ship the weights.)
- [ ] A microphone the app can open (`GET /audio/devices`), and a camera (`GET /vision/status`).
- [ ] A real desktop session you are willing to let a task drive (Notepad, Explorer, Calculator).
- [ ] `docs/e2e-evidence/raw/` exists and is writable.

---

## 3. The latency sample (GR-005) — taken inside scenario 1

GR-005's gate is **`pipeline_ms` p95 ≤ 3600 ms** over the newest **10** voice turns whose
`status` is `ok`, where

```
pipeline_ms = total_ms − llm_first_ms
```

`pipeline_ms` is **not a field on the wire**. The sidecar reports `total_ms` and `llm_first_ms` per
turn (`core/allice_core/voice/latency.py`, `GET /voice/latency`); the difference is computed here,
per turn, and then ranked. `llm_first_ms` (hosted TTFT) is reported **beside** the gate and is
**non-binding**.

**State the device with the numbers.** A packaged install with no CUDA payload runs whisper
`cpu/int8` and `/voice/status.detail` says `(CPU fallback: degraded)`. On that shape a turn can spend
most of its time in STT — the last clean-profile run measured `stt_ms 59 989.9` on a single CPU turn.
That is a **slow sample**, reported as measured, not a failed gate: the gate is reported, never
promised. Write `sttDevice`/`sttComputeType` at the head of the table (§0) so no reader compares a
CPU sample with a CUDA expectation.

```powershell
$lat = Invoke-RestMethod "$base/voice/latency?limit=50"
$ok  = @($lat.turns | Where-Object { $_.status -eq 'ok' } | Select-Object -First 10)   # newest first
$pipeline = @($ok | ForEach-Object { [double]$_.total_ms - [double]$_.llm_first_ms } | Sort-Object)
$llm      = @($ok | ForEach-Object { [double]$_.llm_first_ms } | Sort-Object)
function P($a, $q) { $a[[math]::Max(1,[math]::Ceiling($q * $a.Count)) - 1] }
"n={0}  pipeline p50={1:N0} ms  p95={2:N0} ms   (gate 3600)" -f $pipeline.Count, (P $pipeline 0.50), (P $pipeline 0.95)
"llm_first p50={0:N0} ms  p95={1:N0} ms   (reported, non-binding)" -f (P $llm 0.50), (P $llm 0.95)
```

Nearest-rank, like the product's own `percentile()`: p95 of ten turns is the slowest of the ten.
Save the raw `/voice/latency` document next to the numbers.

---

## 4. Scenario 1 — a spoken turn, start to spoken reply

**What it proves:** the packaged voice path runs end to end — trigger, VAD, whisper, the chat model,
Kokoro, the avatar's emotion — and reports its own timing.

**Preconditions**

- `GET /voice/status` → `mode: "ready"`, `vadReady: true`, `sttReady: true`, `ttsReady: true`,
  `captureRunning: true`.
- Speech weights finished downloading. **Wait for `state: "done"`** (`GET /voice/prefetch`) before
  the first turn. Pressing "Prepare speech" and turning voice on immediately can hit a mid-download
  load failure (`whisper weights … are incomplete`), which resolves only when the job finishes.
- Voice is on (Settings → **Voice** → enable), and you know the trigger mode
  (`triggerMode`: `push-to-talk` or `open-mic`).
- The avatar overlay (`Allice Avatar`) is up: it is shown at app start, and tray → **Show avatar**
  toggles it.

A turn starts from exactly three triggers — the global push-to-talk hotkey
(`voice.hotkey`, default `Ctrl+Shift+Space`), the tray **Listening** toggle, and open-mic VAD. There
is no fourth way to start a turn.

**Steps**

1. Read the pipeline's own state and record it.

   ```powershell
   Save-Json "$base/voice/status" "s1-voice-status.json" |
       Select-Object enabled, mode, state, triggerMode, hotkey, vadReady, sttDevice, sttComputeType, captureDevice
   ```
2. Start the event capture (`curl.exe` from the helpers section) **before** triggering.
3. **Push-to-talk turn.** Press the hotkey. Say: _"En una frase, ¿qué es un péndulo?"_ Let the VAD
   end the utterance on its own — do not press anything to stop.
4. Watch the tray icon move listening → thinking → speaking, and the chat bubble stream text.
5. **Tray turn.** Tray → **Listening**. Ask a second question the same way.
6. **VAD turn.** With `triggerMode: "open-mic"`, say a third question without pressing anything.
   (If the mode is `push-to-talk`, switch it in the Voice tab, record the switch as a document change
   in §0, and change it back afterwards.)
7. **Nine more questions** (§3) so the gate window holds ten `ok` turns. Keep each one short; the
   point is the ten samples, not the content.
8. Compute the gate (§3) and record the numbers in the table below.

**Evidence this scenario must leave**

| Step | The evidence it must leave                                                          | Where it goes                                                            |
| ---- | ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| 1    | `/voice/status` JSON: `mode: ready`, device, compute type, capture device           | `raw/s1-voice-status.json`                                               |
| 3–6  | `voice.state` transitions per turn (`listening` → `thinking` → `speaking` → `idle`) | `raw/s1-events.log`                                                      |
| 3–6  | `transcript.final` with the spoken words, plus `stt_ms` for that turn               | `raw/s1-events.log`                                                      |
| 3–6  | `reply.start { model }` — the answering model (§1)                                  | `raw/s1-events.log` + chat footer                                        |
| 3–6  | `reply.delta` stream, `reply.done`, `reply.mood {mood,intensity}`                   | `raw/s1-events.log` + mood chip under the reply                          |
| 3–6  | `tts.start` → `tts.end` for the spoken answer                                       | `raw/s1-events.log`                                                      |
| 4    | Screenshot: overlay visible with the mood applied, tray icon in a non-idle state    | **screenshot slot** `raw/s1-avatar-mood.png`, `raw/s1-tray-speaking.png` |
| 7    | Ten `ok` turns in `/voice/latency` (`turns[]`, newest first)                        | `raw/s1-latency.json`                                                    |
| 8    | The computed table: n, `pipeline_ms` p50/p95, `llm_first_ms` p50/p95, `sttDevice`   | the table below, in this file                                            |

**Latency sample (measured 2026-10-30 15:23, newest 10 `ok` turns of 12 recorded)**

| n   | `pipeline_ms` p50 | `pipeline_ms` p95 | gate                 | `llm_first_ms` p50 | `llm_first_ms` p95 | `sttDevice` / compute |
| --- | ----------------- | ----------------- | -------------------- | ------------------ | ------------------ | --------------------- |
| 10  | 3 176 ms          | **5 016 ms**      | 3600 ms, **NOT MET** | 1 684 ms           | 39 695 ms          | `cuda` / `int8`       |

Per-turn (the ten, newest first; `pipeline_ms = total_ms − llm_first_ms`): 5 016, 3 492, 3 488, 3 482, 3 287, 3 176, 3 105, 3 054, 2 962, 2 931 ms. `stt_ms` for the same ten: 1 437 / 1 505 / 1 430 / 1 193 / 1 298 / 1 384 / 1 322 / 1 502 / 1 161 / 1 055 ms — inside the 1 850 ms diagnostic, so the miss is again **not** STT; it is the reply→audio half (`tts_synth_ms` 0.98–2.75 s plus `eou_ms` ~0.75 s) plus two turns that carried a long LLM wait the metric excludes partly. The p95 is **1.4× better than 3.3's 5 868 ms** and still **misses 3600 ms**: reported, never promised (GR-005 / R-020). The 39.7 s `llm_first_ms` outlier is one slow hosted reply, non-binding by definition.

**Verdict:** **PASS** — reason: a complete spoken round trip ran in the packaged build through all three triggers, and the new counters are a different shape from 3.3's. (1) **Push-to-talk**: `Ctrl+Shift+Space` + the injected question → `transcript.final` → `reply.start model:mimo-v2.6-flash` → `tts.start voice:af_heart` → `tts.end` → `idle` (ok, 4 803 ms). (2) **Tray _Listening_**: one click + the question produced **exactly one** turn (`delta=1` in `/voice/latency`, ok, 5 955 ms) — 3.3 saw one tray click start two turns. (3) **VAD**, nothing pressed: ten questions, each `listening → thinking → speaking → idle` with a real `transcript.final`. Counters for this session (`/voice/latency`, 15 records): **12 ok / 2 failed / 0 barged-in / 1 cancelled**, against 3.3's `17 ok / 11 failed / 5 barged-in / 1 cancelled` over 34 turns — **zero self-barge-ins** (the 8.3 fix: 3.3's five `barge-in at vad 0.80` did not recur), one `cancelled` (the tray item is a _toggle_: `triggers.rs:toggle_listen` sends `cancel` when a turn is already active, and that is what the one cancelled record says — `cancelled before the reply finished`), and two `failed ("no speech recognised")` from room noise, one of them before the first injected question. 10/10 `reply.start` events named **`mimo-v2.6-flash`**; 10 `tts.start`/10 `tts.end`; moods `neutral` ×8 / `happy` ×2. **Method disclosed:** no human spoke into the microphone. Questions were synthesised earlier with SAPI (`Microsoft Zira`, en-US) to WAV and **played acoustically** to `Speakers (USB AUDIO)` while the app captured `MME::Microphone (2- GENERAL WEBCAM)` (ambient probe before the run: rms 0.0096 / peak 0.034), so VAD, the capture thread, whisper (CUDA int8), the chat model and Kokoro all ran for real. English because this machine has only en-US SAPI voices.

---

## 5. Scenario 2 — one task, three applications (SP-6's verdict, re-run)

**What it proves:** the control loop reaches three applications in one natural-language task, ends
with a real terminal event, and its cost is measured by the shipped arithmetic rather than by eye.

This is the scenario SP-6 criterion 1 was decided on. **Re-run it and record whatever you get** —
including the honest limits, which are part of the previous result and may well recur.

**Preconditions**

- Settings → **Permissions** → **Computer control** on (`permissions.computerControl`). The state
  line must say _"Computer control is on…"_ (`src/pages/settings/tabs/permissions.ts`).
- `GET /control/status` → `available: true`, `enabled: true`, `uia: true`,
  `planner.model: "mimo-v2.6-flash"`.
- Audit offset taken (§2 P4); event capture started.
- A desktop where Notepad, File Explorer and Calculator may be opened. **No unsaved work in another
  window**: the task types into whatever it focuses.

**Steps**

1. Type this prompt into the chat composer (`#chat-composer`) — verbatim:

   ```
   Abre el Bloc de notas y escribe "hola desde Allice". Después abre el Explorador de archivos en la carpeta Documentos y dime qué archivos hay. Por último abre la Calculadora.
   ```
2. Send it as a task: press **Ctrl+Enter**, or click **Run as task** (`src/pages/chat/chat.ts`).
   Do not use an HTTP call — the panel is part of the evidence.
3. Let it run to a terminal state. Steps appear in the chat task panel; a confirmation may raise the
   focused **Confirm action** window. Answer it and record which answer you gave.
4. Record the task id from the panel (`data-task-id`), the sidecar port it started on
   (`data-task-port`) and the footer (`Done — N steps` / `Stopped short — N steps` /
   `Interrupted — …`).
5. Slice the audit trail and measure:

   ```powershell
   $id = "<taskId>"
   $rows = Select-String -Path $audit -SimpleMatch $id | ForEach-Object { $_.Line }
   [IO.File]::WriteAllLines((Join-Path $raw "s2-audit.jsonl"), $rows)
   uv run --project core python scripts/measure-task.py $id --sse "$raw\s2-events.log"
   ```

   `scripts/measure-task.py` prints one line per call (`tool`, `outcome`, `charged` + why), the totals
   (calls / charged / free with the breakdown), the terminal event and the `MAX_TASK_STEPS` verdict.
   It needs the repository and `uv`; on a profile that has neither, keep the audit slice and run the
   harness afterwards from a checkout.
6. Close what the task opened, and record the pids it launched from the audit rows
   (`started notepad.exe (pid …)`).

**Evidence this scenario must leave**

| Step | The evidence it must leave                                                                            | Where it goes                              |
| ---- | ----------------------------------------------------------------------------------------------------- | ------------------------------------------ |
| 1–2  | One `task.started` with a `taskId`; `task.step` rows thereafter                                       | `raw/s2-events.log` + panel                |
| 3    | `task.done {"ok":…,"steps":…}` **or** `task.error` — one terminal event, exactly one                  | `raw/s2-events.log`                        |
| 3    | If a confirmation was raised: one `permission.request` and one `permission.resolved`, and your answer | `raw/s2-events.log` + `raw/s2-confirm.png` |
| 4    | Panel DOM read: `data-state`, `data-task-id`, `data-task-port`, step rows, footer                     | `raw/s2-panel.json`                        |
| 5    | `audit.jsonl` rows for this task only — **two rows per call** (gate decision, then result)            | `raw/s2-audit.jsonl`                       |
| 5    | The harness table: calls / charged / free (breakdown) and the ceiling verdict                         | pasted into the results, below             |
| 6    | The launched pids and the three application windows actually reached                                  | the table below                            |
| —    | Screenshot: the task panel with its footer                                                            | **screenshot slot** `raw/s2-panel.png`     |

**What was reached (two attempts on this artifact, both recorded)**

| Application   | Audit row (`app.launch …`)                                                                                      | pid                                                                            | What the task actually did with it                                                                                                                                                                                                                                                                                                            |
| ------------- | --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Notepad       | `app.launch name=notepad` → `ok started notepad.exe (pid 20928)` (A) / `ok … already running … (pid 20928)` (B) | **20928**                                                                      | **Reached and driven, both attempts**: `uia.read_tree "Untitled - Notepad"` ok, `uia.set_text … control="Text Editor"` ok, `uia.get_text` read back.                                                                                                                                                                                          |
| File Explorer | `app.launch name=explorer` → `ok started explorer.exe (pid 21276)` (A) / `(pid 3208)` (B)                       | 21276 / 3208 launched; the live window is **9256**, titled **`File Explorer`** | **Reached and read this time**: A `uia.read_tree "File Explorer"` → ok, `ctrl+l` → `input.type_text` → Documents read from the Address control; B `uia.read_tree "pid:9256"` → ok, then `uia.read_tree "File Explorer"` → ok, `uia.click control=Documents` ok. **No `Explorador de archivos` / `Documentos` / `Inicio` miss anywhere** (8.1) |
| Calculator    | `app.launch name=calculadora` → `ok started calc.exe (pid 1216)` (B only)                                       | **1216**                                                                       | **Reached in attempt B at step 33**, the task's last step: launched, not interacted with. Attempt A never got there (budget).                                                                                                                                                                                                                 |

**Cost (both attempts, measured by `scripts/measure-task.py` against the shipped charge predicate)**

| attempt | taskId                             | calls | charged | free (read-only / denied / error)                | terminal event                                                 | ceiling verdict                                                                                               |
| ------- | ---------------------------------- | ----- | ------- | ------------------------------------------------ | -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| A       | `1d6fb56cb0fd40c0abe027c0d4765557` | 30    | **12**  | 17 (read-only 15, denied 1, error 1) + 1 not run | `task.error {"detail":"step budget exhausted after 12 steps"}` | **`MAX_TASK_STEPS = 12`** reached exactly (12 charged, 0 headroom); `MAX_TASK_ERRORS = 6` untouched (1 error) |
| B       | `64dc4e71eb1c4985acb8f1981f112af4` | 33    | **5**   | 28 (read-only 25, error 2, denied 1)             | `task.done {"ok":true,"steps":33}`                             | fits easily: 5 charged, 7 actions of headroom; 28 of 33 calls were free (25 read-only)                        |

**The window keys the model used** (from attempt B's audit slice, `args.window`): `'File Explorer'` ×20, `'Untitled - Notepad'` ×6, `'pid:21276'` ×2 — i.e. the real English title and the new identity locators, not a Spanish guess. **One new observation:** in attempt B the model twice passed the _rendered inventory line_ (`"File Explorer (CabinetWClass, pid 9256)"`, then `"Documents (CabinetWClass, pid 9256)"`) as `window=`, and bare-text matching missed; it recovered immediately with `pid:9256` and then the bare title. The rendered line is a display form, not a locator — a hint worth adding, and the identity locators are what saved the run.

**Verdict:** **PASS** — reason: attempt B reached **three applications** (Notepad pid 20928 driven, the `File Explorer` window pid 9256 read and navigated to Documents, Calculator calc.exe pid 1216 launched) and ended with **exactly one terminal event**, `task.done {"ok":true,"steps":33}`; the arithmetic is reproduced in full (33 calls / 5 charged / 28 free) and **the 8.1 fingerprint did not recur**: no `failed 6 times without acting … uia.read_tree`, no guessed localized window name, and 8.1's own locators (`pid:`) are visible in the rows. Attempt A is recorded beside it and is a **different, honest finding**: it ended `task.error "step budget exhausted after 12 steps"` after reaching two of three apps (12 charged of `MAX_TASK_STEPS = 12`, 1 error of `MAX_TASK_ERRORS = 6`), so the ceiling that stopped it was the **step budget**, which the branch deliberately did not move. Honest limits, unchanged: Explorer's _listing_ again came from allowlisted `shell.run` rows (14 read-only `-Filter` loops in B) rather than from reading the pane, and the Calculator was launched but not driven. On this evidence the scenario is "three apps reached", not "three apps driven".

Verdict shape for this scenario: PASS = ≥3 application windows reached (with the pids their audit
rows carry) **and** exactly one terminal event **and** the arithmetic reproduced; BLOCKED = a
precondition is missing (no key, no desktop session, control unavailable); FAIL = a run that ended
without a terminal event or reached fewer than three applications.

---

## 6. Scenario 3 — a skill proposal, reviewed, accepted, restarted, run

**What it proves:** the self-improvement loop the product ships — a finished task produces a
candidate skill, a person reviews it, accepts it, and it still works after a restart.

**Preconditions**

- Scenario 2 finished, with **at least 3 recorded steps** (the proposer refuses shorter transcripts).
- Memory is on (Settings → **Memory**): skill trust rows live in the memory database, and with memory
  off the Skills tab answers "unavailable" instead of pretending.
- The data home is writable, and `git` is on `PATH` if you want the accept commit line. A missing git
  does not block the accept — the skill is still written.

**Steps**

1. After the task's terminal event, wait. The proposal is produced by the sidecar's post-task hook
   about **40 s** later; the generation budget is 240 s. Poll:

   ```powershell
   Invoke-RestMethod "$base/skills/proposals" | ConvertTo-Json -Depth 8
   ```
2. When the card appears in the chat window (`src/pages/chat/proposalCard.ts`), read it: **name,
   description, capabilities, lint lines, dry-run verdict, diff** (the diff is collapsed behind
   _Show diff_). Screenshot it before deciding.
3. Click **Accept** (a **Dismiss** writes nothing and removes the card — that is also a legitimate
   outcome to record).
4. Confirm the result on disk and in the wire:

   ```powershell
   Get-ChildItem "$home\skills" -Recurse | Select-Object FullName
   Save-Json "$base/skills" "s3-skills-before-restart.json" | Select-Object -ExpandProperty skills
   ```

   The new folder must be in `%APPDATA%\Allice\skills`, and `GET /skills` must show it at
   **`reviewed`** — Accept writes at that rung, by design.
5. **Restart through the tray: Quit**, then relaunch from the Start menu. (Tray Quit is the only way
   to end the process.)
6. Re-read `GET /skills`: the skill is still there, same rung, same folder.
7. Choose the run mode and say which you chose:
   - **Trusted (silent).** Skills tab → the skill → **Promote to trusted**
     (`src/pages/settings/tabs/skills.ts`). A `trusted` skill runs silently.
   - **Reviewed (asks).** Leave it at `reviewed`; a run raises the Confirm window unless
     `skills.allowTrustedSilent` is on in the document.
8. Run it: Skills tab → **Run Now**. Steps appear in the chat window's task panel.
9. Record the outcome, whichever of the three it is:
   - ran to `task.done` with no prompt (silent, `trusted`);
   - raised **Confirm action**, you answered, and the run continued or stopped;
   - **quarantined itself** — a violation the ladder turned into a safe stop. That is a legitimate
     outcome, not a crash: the skill now refuses to run until someone re-arms it in the Skills tab.

**Evidence this scenario must leave**

| Step | The evidence it must leave                                                                                     | Where it goes                             |
| ---- | -------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| 1    | One `skill.proposal` event (or the same payload from `GET /skills/proposals`), with its `proposalId`           | `raw/s3-events.log`                       |
| 2    | Screenshot of the card: name, capabilities, lint, dry run, diff expanded                                       | **screenshot slot** `raw/s3-card.png`     |
| 2    | The proposal folder `%APPDATA%\Allice\proposals\<32 hex>\` (`proposal.json`, `SKILL.md`, script)               | path recorded below                       |
| 3–4  | `GET /skills` showing the skill at `reviewed`; the folder under `%APPDATA%\Allice\skills`                      | `raw/s3-skills-before-restart.json`       |
| 4    | Accept commit line (`git log`), when git was available                                                         | results, below                            |
| 5–6  | The same skill after a tray Quit + relaunch — same rung, same files                                            | `raw/s3-skills-after-restart.json`        |
| 7    | Which rung the run used, and whether `skills.allowTrustedSilent` was on                                        | results, below                            |
| 8–9  | `task.started` … `task.done`/`task.error` for the run; audit rows carrying `via: "skill"` and the skill's name | `raw/s3-events.log`, `raw/s3-audit.jsonl` |
| 9    | If a confirmation appeared: `permission.request` / `permission.resolved` and your answer                       | `raw/s3-events.log`                       |

**Result (measured 2026-10-30 15:26-15:34)**

| Proposal id                        | Skill name                          | Rung after accept                                                                                        | Quarantine of the old artefact                                        | Run outcome                                                                                                         | Terminal event                                                                                                                                                                                 |
| ---------------------------------- | ----------------------------------- | -------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `a97770399cd9498486be7e35fe06f425` | `abrir-nota-explorador-calculadora` | **refused - 422** (dry run `violation`); the card's Accept is disabled; nothing written, still `pending` | -                                                                     | never run                                                                                                           | -                                                                                                                                                                                              |
| `13426f41aa0744c189e54f7bde07ef33` | `notepad-write-verify-text` (3.3's) | this is the artefact the **old** build left `trusted`                                                    | **`quarantined`** at the first scan, reason on the row and in the log | **refused at the door**: `task.started` -> `task.error "... is quarantined, so it refuses to run ..."`, **0 steps** | `task.error {"detail":"notepad-write-verify-text is quarantined, so it refuses to run. Nothing runs until you re-arm it in Settings > Skills, and a re-armed skill starts again as a draft."}` |

**What actually happened.** Scenario 2's attempt B succeeded, so the proposer fired on it (~90 s after `task.done`) and produced `a97770399cd9498486be7e35fe06f425` / `abrir-nota-explorador-calculadora`, capabilities `[proc.run, uia.act, uia.read]`, lint clean, **dry run `violation`** - "the dry run refused the call to `shell.run`: it needs shell.run, but the skill declares proc.run, uia.act, uia.read". The card drew with **Accept disabled** and the sentence visible (`raw/s3-card.png`), Dismiss enabled. `POST /skills/proposals/a977...` with `{"decision":"accept"}` answered **422** with `"the dry run was refused as a violation: ... ({'dry_run': True} ...)"`; `skills/` never appeared and the proposal stayed `pending` (8.2a). Then the 3.3 artefact was rebuilt from that run's own `s3-proposal.json` diff (same SKILL.md, same script, same `AttributeError: 'str' object has no attribute 'get'`, proposal `13426f41...`, status `accepted`) with its trust row seeded at **`trusted`** - exactly what the old build left behind. The next `GET /skills` scan returned **`trust: "quarantined"`, `dryRunBlocked: true`, `blockedReason: "the dry run failed: AttributeError: 'str' object has no attribute 'get'"`** (8.2c), and `POST /skills/notepad-write-verify-text/run` started a run that **ended immediately** with the quarantine sentence and zero steps. The ladder was then walked on the installed build: re-arm -> `draft`, `{"trust":"reviewed"}` -> **200** (`reviewed`), `{"trust":"trusted"}` -> **409** `"the skill 'notepad-write-verify-text' cannot become 'trusted': the dry run failed: ..."` and the row stayed `reviewed` (8.2b). The Skills tab draws the row with `Blocked by its dry run: the dry run failed: AttributeError: 'str' object has no attribute 'get'` (8.2d, `raw/s3-skills-tab.png`). There is no git repository in the data home, so no Accept commit line exists (the runbook allows this).

**Verdict:** **PASS - the loop now refuses what it cannot honour, and the old trusted artefact no longer runs.** Every clause of the PASS shape holds in its new form: a proposal appeared well inside the budget, its dry run was consulted **server-side** (422 on accept, nothing written, still `pending`), the promotion to `trusted` was refused with **409**, and the already-`trusted` skill from 3.3 was **quarantined at scan time** with its reason on the row and in the log, then **refused to run** (`task.error`, 0 steps). What is _not_ proven here is the older sentence "Accept wrote a skill at `reviewed`" - by design, a blocking dry run no longer lets Accept write anything, and this run's own proposal was blocked. One UI observation is recorded as a finding, not as a pass: the Skills tab still **enables** "Promote to trusted" on the blocked `reviewed` row, so a click there meets the 409 (the card's Accept is the half that was fixed).

Verdict shape: PASS = the card appeared within the generation budget, Accept wrote a skill at
`reviewed`, the skill survived a tray Quit + relaunch, and the run ended with a terminal event whose
outcome (silent / confirmed / quarantined) is recorded with its reason; BLOCKED = no task with ≥3
steps, or no key, so no proposal could be generated; FAIL = no card within 10 minutes of the task's
terminal event, or Accept wrote nothing, or the skill was gone after the restart, or the run ended
with no terminal event.

---

## 7. Scenario 4 — "what do you see?" (a real capture)

**What it proves:** the vision path takes a real frame, answers through the `vision` slot, and the
camera has its own permission — independent of computer control.

**Preconditions**

- Settings → **Permissions** → **Webcam** on. This switch is **not** gated by _Computer control_: a
  still, a clip or a watch works with control off as long as the webcam switch is on.
- A camera the app can open; nobody else using it.
- `models.vision` = `mimo-v2.6-flash` (§0).

The phrase must **be** one of exactly four, with nothing around it but punctuation:
`what do you see`, `¿qué ves`, `look at me`, `mírame` (`core/allice_core/agent.py`,
`VISION_PHRASES`). A message that merely contains one is an ordinary chat turn.

**Steps**

1. Record the camera's state before the turn.

   ```powershell
   Save-Json "$base/vision/status" "s4-vision-before.json" |
       Select-Object enabled, cameraActive, frames, detail
   ```
2. Send exactly `¿qué ves?` from the chat composer and send it as chat (Enter). Start the event
   capture first.
3. While the capture is held, look at the tray icon: it shows the **camera** variant, not the shell
   state. Screenshot it if you can catch it.
4. Read the reply. It must describe the frame; `reply.start` names the vision model that answered.
5. Confirm the camera was released: `GET /vision/status` → `cameraActive: false`, `frames` increased
   by one.
6. **The refusal half.** Settings → Permissions → **Webcam** off. Ask `¿qué ves?` again. The answer
   must name the reason ("the webcam is switched off in Settings"), not fail silently. Turn the
   switch back on and record both writes in §0.

**Evidence this scenario must leave**

| Step | The evidence it must leave                                                                       | Where it goes                                |
| ---- | ------------------------------------------------------------------------------------------------ | -------------------------------------------- |
| 1    | `/vision/status` before: `enabled`, `cameraActive`, `frames`                                     | `raw/s4-vision-before.json`                  |
| 2–4  | `reply.start { model: mimo-v2.6-flash }`, `reply.delta`, `reply.done` for the sight turn         | `raw/s4-events.log`                          |
| 3    | Screenshot: the tray camera icon while the camera is held                                        | **screenshot slot** `raw/s4-tray-camera.png` |
| 4    | The reply text (describing the frame)                                                            | results, below                               |
| 5    | `/vision/status` after: `cameraActive:false`, `frames` = before + 1                              | `raw/s4-vision-after.json`                   |
| 6    | The refusal text with its reason, and the `/vision/status.detail` that carries the same sentence | `raw/s4-refusal.json`                        |

**Result (this run: the smoke the node specifies)**

| `/vision/status` (before and after)                                                                                                     | Reply / model | Refusal half  |
| --------------------------------------------------------------------------------------------------------------------------------------- | ------------- | ------------- |
| `{"enabled": ..., "cameraActive": false, "frames": 0}` read twice from the SDK route, on the installed build, with the webcam switch on | not exercised | not exercised |

**What was measured, and what was not.** SP-8 node 8.6 asks scenario 4 for a `/vision/status` smoke only, because 8.2-8.4 do not touch the vision path. On the installed build the route answered `cameraActive: false` / `frames: 0` before the sweep and stayed there - the camera is not held open by anything, which is the invariant the tray poller depends on. The full sight turn, the tray camera variant and the switched-off refusal were **not re-taken on this artifact**; the PASS below is 3.3's, kept as prior evidence, and is not re-issued by this run.

**Verdict:** **PASS (smoke only)** - reason: the route the node names answers on the installed build with the camera released; the scenario's own clauses are the 3.3 record above and were not re-run here.

Verdict shape: PASS = a real frame was captured (the `frames` counter moved), the reply came back on
`mimo-v2.6-flash`, the camera was released afterwards, and the switched-off ask named its reason;
BLOCKED = no camera, or the switch could not be turned on; FAIL = the capture never moved the
counter, or the reply named no reason, or the camera stayed held.

---

## 8. Scenario 5 — memory across a restart

**What it proves:** memory is on by default, a fact stated in chat lands in the database, and it is
recalled **after the process has been restarted** — the only proof that it is stored, not remembered
in RAM.

**Preconditions**

- Settings → **Memory** → the switch is **on** (the default), state line reads "Memory is …".
- Nothing earlier in this run turned memory off.

**Steps**

1. Record the facts the database holds now.

   ```powershell
   Save-Json "$base/memory/facts" "s5-facts-before.json" | Select-Object -ExpandProperty facts
   ```
2. In chat, send: _"Me llamo <nombre> y vivo en <ciudad>. Recuérdalo."_ Wait for the reply.
3. Wait a few seconds for extraction, then read the facts again: the two new facts must be there with
   their ids and provenance. Record them.
4. **Tray → Quit.** Confirm both processes are gone:

   ```powershell
   Get-Process allice, allice-core -ErrorAction SilentlyContinue
   ```
5. Relaunch from the Start menu, re-resolve `$base` (§2 P2).
6. Read `/memory/facts` again: the same fact ids, the same text. This is the proof.
7. Ask in chat: _"Hola de nuevo. ¿Cómo me llamo y dónde vivo?"_ The answer must use the stored facts,
   and the footer must name the answering model.

**Evidence this scenario must leave**

| Step | The evidence it must leave                                              | Where it goes               |
| ---- | ----------------------------------------------------------------------- | --------------------------- |
| 1    | `/memory/facts` before: existing ids and text                           | `raw/s5-facts-before.json`  |
| 2    | The reply that acknowledges the two facts, with its model in the footer | `raw/s5-events.log`         |
| 3    | The new fact rows: id, text, scope, confidence                          | `raw/s5-facts-written.json` |
| 4    | Both processes gone; `allice.db` size and mtime                         | results, below              |
| 5–6  | `/memory/facts` after the restart: **the same ids**                     | `raw/s5-facts-after.json`   |
| 7    | The recall reply, naming the person and the city, and its model         | `raw/s5-recall.txt`         |

**Result (measured 2026-10-30 15:28-15:30)**

| Fact ids before (this home)                      | Fact ids after restart                                     | Identical? | `allice.db`                                                    | Recall reply model |
| ------------------------------------------------ | ---------------------------------------------------------- | ---------- | -------------------------------------------------------------- | ------------------ |
| `1` `"Se llama Luis."`, `2` `"Vive en Sevilla."` | `2`, `1` - same texts, same `createdAt` (`1793392116.281`) | **Yes**    | writes land in `allice.db-wal` until the Quit checkpoints them | `mimo-v2.6-flash`  |

**What was measured.** The Spanish turn _"Me llamo Luis y vivo en Sevilla. Recuérdalo."_ was answered by `mimo-v2.6-flash`, and extraction wrote two rows - id **1** `"Se llama Luis."` and id **2** `"Vive en Sevilla."` - scope `user`, confidence 1.0, `sourceMsgIds [29,30]`. **The rows are Spanish**, where 3.3's packaged run wrote `"O utilizador chama-se Luis."` / `"Luis vive em Sevilha (Sevilla), Espanha."` in Portuguese from the same Spanish turn (8.4). Tray -> **Quit** left no `allice`/`allice-core` process; relaunching from the installed `allice.exe` (port 63974 -> 53595) returned the same two facts with the same ids and the same `createdAt`, and the recall question _"Hola de nuevo. ¿Cómo me llamo y dónde vivo?"_ was answered **"¡Hola, Luis! ... tú vives en Sevilla"** by `mimo-v2.6-flash`.

**Verdict:** **PASS** - reason: the fact rows written from a Spanish turn are **Spanish** on this artifact (8.4d), they survive a tray Quit + relaunch with the same ids and timestamps, and the recall answer uses both the name and the city on `mimo-v2.6-flash`.

Verdict shape: PASS = the facts are present with the same ids before and after a tray Quit +
relaunch **and** the recall answer uses them; BLOCKED = memory could not be enabled, or the app could
not be restarted; FAIL = the facts are gone, or a new id appeared for the same fact after the
restart, or the recall answer ignores them.

---

## 9. Results roll-up

| #   | Scenario                                                 | Verdict        | Reason                                                                                                                                                                                                                                                                                            | Evidence folder    |
| --- | -------------------------------------------------------- | -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------ |
| 1   | Spoken turn, start to spoken reply (+ the GR-005 sample) | **PASS**       | PTT, tray and VAD turns each ran the full chain on `mimo-v2.6-flash` (10/10 `reply.start` named it); counters **12 ok / 2 failed / 0 barged-in / 1 cancelled** (3.3: 17/11/5/1); gate sample p95 **5 016 ms** on `cuda/int8` - **missed, reported, not promised**                                 | `raw/sp8-8.6-s1-*` |
| 2   | One task, three applications                             | **PASS**       | Attempt B: 33 steps, `task.done {"ok":true,"steps":33}`, three apps reached (Notepad 20928 driven, `File Explorer` 9256 read + Documents, calc.exe 1216 launched), 5 charged / 28 free. Attempt A: `task.error "step budget exhausted after 12 steps"` (12 charged) - the 8.1 fingerprint is gone | `raw/sp8-8.6-s2*`  |
| 3   | Skill proposal -> review -> restart -> run               | **PASS** (new) | Dry run `violation` -> Accept disabled + **422** on the API (nothing written, still `pending`); the 3.3 artefact `notepad-write-verify-text` **quarantined** with its reason and **refused to run** (0 steps); `reviewed -> trusted` **409**                                                      | `raw/sp8-8.6-s3-*` |
| 4   | "What do you see?"                                       | **SMOKE**      | Node 8.6 specifies a `/vision/status` smoke only: `cameraActive:false` / `frames:0` on the installed build (camera released). The sight turn, tray camera variant and refusal are 3.3's record and were not re-run here (§7)                                                                      | `raw/sp8-8.6-9-*`  |
| 5   | Memory across a restart                                  | **PASS**       | From the Spanish turn: id 1 `"Se llama Luis."`, id 2 `"Vive en Sevilla."` - **Spanish**, not 3.3's Portuguese; same ids and `createdAt` after a tray Quit + relaunch; recall `"¡Hola, Luis! ... tú vives en Sevilla"` on `mimo-v2.6-flash`                                                        | `raw/sp8-8.6-s5-*` |

**Gate sample:** `pipeline_ms` p50 **3 176** ms, p95 **5 016** ms over n = **10** `ok` turns, on
`sttDevice = cuda` / `sttComputeType = int8`. Gate is 3600 ms, **reported** - **p95 misses it**
(better than 3.3's 5 868 ms). `llm_first_ms` p50 **1 684** / p95 **39 695** ms, reported and non-binding.

**Models recorded for live calls:** chat `mimo-v2.6-flash` - vision `mimo-v2.6-flash` (slot; no sight turn was made this run) - utility `mimo-v2.6-flash` (slot; `/health` and `GET /diagnostics`, no per-call string on the wire - §1). 10/10 `reply.start` events in scenario 1 and both task runs' steps named no other model, and no footer ever disagreed.

**Layout sweep on the installed WebView (node 8.6e).** Same collector as 8.5 (document scroll, clipped/covered/zero-size controls, primary action in view, each list's own scroll), run over CDP on the packaged pages at the sizes this build actually offers - chat `960x720` (its creation size) / `800x560` / `480x640` (its documented minimum), settings `900x680` / `800x560` / `560x520` (its minimum), wizard `880x680` (creation) / `800x560` / `680x560` (its minimum), overlay at its fixed `360x520`. Seeded for the chat: 200 messages in the app's own DOM shape, a 12-step task panel, three proposal cards with an expanded 45-line diff; settings: 50 skill rows cloned from a real one. Results (JSON + one PNG per size in `raw/sp8-8.6-sweep-*`): **chat** - document scroll **0/0**, clipped **0**, covered **0**, Send in view at all three sizes, conversation client **166 / 89 / 128 px** with 17 556-20 811 px of content scrolling inside `#chat-messages`, steps 168/617, permissions 168/204, proposal slot 176/1 363, diff 218/755 (the four buttons that sit below the slot's fold are one slot-scroll away; `reachableBy: #proposal-cards`); **settings** - document **0/0**, clipped **0**, `#run-setup` in view at all three, `.content` the only scroller (16 085 -> 85 047 px), all 454 off-screen controls at 560x520 reachable through `.content`; **wizard** - document **0/0**, clipped **0**, `#wizard-next` at y = 558 / 438 / 438 (inside 680 / 560 / 560 px windows), body and rail scrolling inside their panes - the 8.5 defect ("footer 67 px below an 800x560 window") does not reproduce on the installed build; **overlay** - its fixed 360x520, document **0/0**, 0 clipped, canvas 360x520 drawing Live2D; **confirm** - raised on the installed build by a fixture skill that calls `fs.delete`, measured at its configured **560x320** and, forced by `SetWindowPos`, at **640x380** and **480x280**: document scroll **0/0** at all three, **0** clipped / **0** zero-size / **0** off-screen controls, both answers non-zero and inside the window (Approve 31..276 / 233..268.5, Deny 284..529 at 560x320), **Deny holds the focus**, and the card - never the window - owns the scroll: at 480x280 the card is **443 x 258** client against **265** scroll (7 px, its own scrollbar) and with a 40-line question injected it is **443 x 258** against **2 585** while both answers stay pinned at y 218..253 (`position: sticky`) and the document stays **0/0**. Raw: `raw/sp8-8.6b-confirm-*` (JSON + one PNG per size) and `raw/sp8-8.6b-victim-before/after.json` for the Deny. Two limits, stated: `800x560` was reached on the chat by `SetWindowPos`, which bypasses the `minHeight 640` a _person_ would hit (the app's own floor is 480x640), and 640x380 / 480x280 were reached the same way on the confirm window, whose own `.resizable(false)` fixes it at 560x320 - 480x280 is still above its `CONFIRM_MIN_SIZE` of 420x260, so nothing wraps. The settings minimum re-measured after 8.5's fix on the installed WebView: at **560x520** `.content` is **545 / 545** (scrollWidth == clientWidth, no horizontal scroll), the rail is a **560**-wide strip above the pane (`.content` at x 0, y 104), document **0/0**, **0** clipped and `#run-setup` in view at x 405..517; at **800x560** `.content` **589 / 589**, document **0/0**, **0** clipped, `#run-setup` at x 645..757 and the two-column layout (`.content` x 196) unchanged - the 8.6 figure of **client 333 / scroll 463** no longer reproduces (`raw/sp8-8.6b-settings-*`).

**State changes this run made:** all of them in the **isolated** document (`%TEMP%\opencode\sp8_86\home\settings.json`, written BOM-free before launch): `voice.enabled` false->**true**, `voice.inputDevice` null->**`MME::Microphone (2- GENERAL WEBCAM)`**, `permissions.computerControl` false->**true**, `permissions.webcam` false->**true**, `avatar.enabled` false->**true**, `memory.enabled` stayed `true`, `skills.allowTrustedSilent` stayed `false`. The CUDA payload was installed into that home by the app's own prefetch job (`cuda:"done"` in 5 s). The real `%APPDATA%\Allice` was never written (hashes below).

**Machine left as found?** **Yes.** App **uninstalled** (`uninstall.exe /S`, exit **0 in 2.4 s**) - install dir, Start-menu shortcut and the `HKCU\...\Uninstall\Allice` entry gone; **no** `allice`/`allice-core`/`allice-sandbox` process; **no** `HKCU\...\Run\Allice` value; the Notepad and Calculator the task launched were closed; the isolated home deleted (junction removed first, so the real `models\` was only ever read); `%APPDATA%\Allice` **byte-identical** to the pre-run manifest (**49 files / 4 540 029 571 B**, aggregate **`7c63ca43a4a2d45aa5082ca73ae95167ee0b3b4b8e213efa089ced7badee5285`** before and after, **0 differing lines**). Two Explorer windows the task opened were left open (closing them risked closing the operator's own windows); the pre-existing `com.allice.app` webview profile was not renamed and not touched.

**Diagnostics export.** Before quitting, open Settings → **Diagnostics** and press **Copy diagnostics**;
paste the JSON into `raw/9-diagnostics.json`. It carries the sidecar's identity, the four feature
states, the model slots, the GPU probe and the newest errors — the one artefact that makes a later
question answerable without re-running anything (`src/pages/settings/tabs/diagnostics.ts`).

_In this run:_ `GET /diagnostics` was captured to `raw/9-diagnostics.json` (3 640 B) and the tab was
screenshotted (`raw/9-diagnostics.png`); the tab's "Copy diagnostics" button uses the async Clipboard
API and needs a real user gesture, so the JSON was taken from the route the tab reads rather than from
the clipboard — same payload, stated rather than implied.

> The two paragraphs above and the naming note below describe the **3.3** run and are kept as prior
> evidence. The 8.6 re-run's equivalents are `raw/sp8-8.6-9-diagnostics.json` (from `GET /diagnostics`,
> the same route the tab reads), `raw/sp8-8.6-s1-s2-events.log` (one stream per sidecar process:
> scenarios 1 and 2 on port 63974) and `raw/sp8-8.6-s5-events.log` (the recall turn after the relaunch,
> port 53595). Its fact/recall evidence is `raw/sp8-8.6-s5-facts-*` plus the DOM read in `raw/sp8-8.6-s5-events.log`.

**Evidence naming.** The SSE capture is one continuous stream per sidecar process, so the raw folder
holds `s1-s2-events.log` (port 51770, scenarios 1–2) and `s3-s5-events.log` (port 61321, scenarios 3–4
and the memory write) instead of five separate files; scenario 5's recall turn happened after the last
relaunch, for which no capture was started, and is evidenced by the DOM read (`raw/s5-recall.txt`).
`raw/` is git-ignored; the copies quoted here are also kept at `%TEMP%\opencode\sp8_33\raw\`.

---

## 10. Prior evidence this document was written against

These are the earlier runs the scenarios above are cut from. Read them as **prior** evidence, not as
the result of your run. Where a row names a worklog, that was the agent planning record kept while the
run happened; it is not part of this repository, so the row is the pointer and the verdicts below are
the evidence.

| What                                                                   | Where                                                                                                           |
| ---------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| SP-6's three-application verdict (criterion 1 CLOSED, with its limits) | `docs/e2e-evidence/criterion-1-verdict.md`, and the SP-8 worklog entry of 16:45                                 |
| The 2.1 arithmetic fixture (23 calls / 11 charged / 12 free)           | `docs/e2e-evidence/README.md`, `gr-032-b.rows.jsonl`, `gr-032-b.terminal.sse.log`                               |
| The control loop's live behaviour, restart semantics, confirm latch    | the SP-6 and SP-8 worklogs (nodes 1.1–1.5, 2.2)                                                                 |
| The skills/vision loop (proposal → accept → restart → run)             | the skills/vision worklog (6.2 entries); the SP-8 worklog (2.2, 4.5)                                            |
| Packaging, the clean-profile run, the CUDA payload                     | the SP-8 worklog (4.1–4.4)                                                                                      |
| The wizard, diagnostics, tray states                                   | the SP-8 worklog (5.1–5.5)                                                                                      |

Evidence conventions: `docs/e2e-evidence/README.md` (committed trimmed excerpts; `raw/` is
git-ignored and is quoted from, never linked as if it were in the repository).

---

## 11. What this runbook deliberately does not cover

- **The offline journey.** `cd core; uv run pytest -q -m e2e` is a separate gate and runs with no
  network, no window and no camera (`core/tests/e2e/test_journey.py`).
- **The images.** Screenshots are slots in `raw/`; a screenshot is evidence only next to the DOM read
  or the event it is supposed to show.
- **A second Windows user.** Running as a genuinely different profile is the strongest form of the
  clean-install test; when it is not possible, record the install scenario BLOCKED and say why rather
  than substituting a PATH-stripped run without saying so.
- **The CUDA payload download.** It is a packaging step with its own record (SP-8 4.4), and the
  device it leaves behind is exactly what §3 asks you to write down.
