# Allice — Options Report (2026)

> Pre-planning research · Generated 2026-10-23 · Read-only environment; report only.
> Scope: Windows desktop AI companion — full computer control, two-way voice, webcam vision, roaming emotional avatar, tray + settings, vector memory, self-created skills.

---

## 0. Executive Verdict (TL;DR)

| Area | Pick (v1) | Runner-up |
|---|---|---|
| Local audio | **YES — viable** (RTX 3060 12GB) | All-cloud fallback |
| STT | faster-whisper `medium` int8 on GPU | Deepgram (cloud) |
| TTS | Kokoro-82M (local) → cloud TTS fallback | Piper local; ElevenLabs cloud |
| Wake word / VAD | openWakeWord + Silero VAD | Porcupine (closed, free tier) |
| Conversation engine | STT→text-LLM→streamed-TTS pipeline | gpt-realtime / Gemini Live optional premium mode |
| Chat / vision models | opencode-go catalog via per-modality picker | — (already decided) |
| Computer control | Homegrown hybrid loop: PowerShell/Win32 UIA-first → SendInput GUI fallback → OmniParser V2 grounding | UFO 2 (research framework), browser-use for web |
| Avatar | VRM 1.0 + three.js (`@pixiv/three-vrm`) in transparent always-on-top overlay | Live2D (costly licensing); VTube Studio bridge |
| Desktop shell | **Tauri 2 + Python sidecar** (FastAPI/uvicorn) | Electron (if overlay polish > footprint) |
| Memory | SQLite + sqlite-vec + schema for episodic/semantic/procedural; mem0-style fact extraction | Chroma; Letta/Zep if outsourced |
| Embeddings | Local: `fastembed`/bge-small on CPU (or opencode provider embeddings) | — |
| Skills | Anthropic **Agent Skills** open standard (SKILL.md folders) + git-versioned library + permission gate | Voyager-style library tailored to same format |
| Orchestration | PydanticAI for conversation/memory + hand-rolled planner–executor loop for computer control | LangGraph; Claude Agent SDK |

---

## 1. Hardware Check — VERDICT: local audio viable

Commands run (2026-10-23): `nvidia-smi --query-gpu`, `Get-CimInstance Win32_VideoController / Win32_Processor / Win32_ComputerSystem`.

| Component | Detected | Notes |
|---|---|---|
| Discrete GPU | NVIDIA **GeForce RTX 3060, 12,288 MiB VRAM** (driver 616.92) | Ampere, solid CUDA/CUDA toolkit support incl. cuBLAS, faster-whisper CTranslate2, onnxruntime-gpu |
| Display iGPU | AMD Radeon (TM) RX Vega 11 Graphics | Display-out likely handled by Vega or the 3060; multi-monitor via mix |
| CPU | AMD Ryzen 5 3400G — 4C/8T, 3.7 GHz | 2019 APU; fine for VAD/wake-word/wake/embeddings |
| RAM | 32 GB (~321.3 GB raw = 30 GiB usable) | Plenty; models can spill to host RAM if needed |
| Motherboard | MSI MS-7A38 (B450-class) | PCIe 3.0 x16 to dGPU |

Local VRAM headroom math (RTX 3060, 12 GB):

| Component | VRAM estimate | Source basis |
|---|---|---|
| faster-whisper `medium` (int8, CTranslate2, ~1.5B params class) | ~2.2 GB | 5× community guides recommend `medium.en` for 8 GB and `large-v3` for 16 GB; `medium` multilingual in int8 fits comfortably with headroom ([modal.com/blog/choosing-whisper-variants](https://modal.com/blog/choosing-whisper-variants)) |
| Kokoro-82M TTS (fp32/fp16) | ~0.5–1 GB | Weights ≈310 MB; "under 1 GB" per latency bench ([gigagpu.com/tts-latency-benchmarks](https://gigagpu.com/tts-latency-benchmarks/)) |
| Silero VAD | <0.1 GB | Tiny onnx model, CPU or GPU |
| openWakeWord | ~0.3 GB (CPU) | 82M-class onnx, CPU-friendly ([github.com/dscripka/openWakeWord](https://github.com/dscripka/openWakeWord)) |
| Overshoot allowance (CTranslate2 CUDA graphs, encoder buffers, fragmentation) | ~1.5 GB | — |
| **Total local-audio stack** | **≈4–5 GB of 12 GB** | **~7 GB headroom for OmniParser/grounding model or a future small local VLM** |

Verdict details:
- **STT**: `faster-whisper` `medium` is the sweet spot for es/en. `large-v3` (~10 GB fp16) is *possible* alone but not alongside TTS; do not plan for it. Streaming partial transcripts via VAD-chunked segments get you ~200–400 ms first-pass latency.
- **TTS**: Kokoro-82M is the best local quality/latency/VRAM trade-off; runs realtime on a 3060. Piper (MIT) is a fine CPU-only plan B. XTTS-v2 (4–6 GB VRAM) fits but is **Coqui CPML — non-commercial license** and slower; skip for v1 ([gigagpu.com](https://gigagpu.com/tts-latency-benchmarks/)). Chatterbox (MIT, ~2–3 GB) is a solid mid-tier alternate if Kokoro's Spanish voice disappoints. All: VRAM figures per ([localaimaster.com](https://localaimaster.com/blog/voice-ai-vram-requirements-by-gpu)).
- **Wake word + VAD**: openWakeWord (can train a custom "Allice" model via [openwakeword.com](https://openwakeword.com/)) and Silero VAD are negligible load; run 24/7 on CPU.
- **Local small vision/LLM**: not required for v1 (cloud strategy), and 12 GB is too tight *while* audio is resident — only mention Qwen3-VL-4B/8B-class int4 as a later offline-fallback experiment; do not co-resident with large-v3.
- **Bottom-line recommendation**: `medium` STT + Kokoro TTS + silero VAD + openWakeWord all resident locally; chat/vision/models from the opencode-go catalog; all-audio-to-cloud only when a quality/fallback need arises (e.g., if the user wants large-v3-grade STT quality, or when the GPU is briefly unavailable).

---

## 2a. Computer-Use Agent Stack

The 2026 field splits into (i) provider-native computer-use APIs tied to *their* hosted/managed environment, and (ii) open agent harnesses that drive *your* screen.

| Option | What it is | Maturity | License / cost | Pros | Cons |
|---|---|---|---|---|---|
| **Anthropic Claude computer use** (tool on Claude API, driven via Agent SDK) | Screenshots + structured actions returned by Claude; app executes on user's machine ([platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use)) | Production via Claude Agent SDK; active SDK dev through Mar 2026 | API tokens via Claude subscription/API; SDK MIT | Strong grounded clicks yet mature docs; subscription route possible via OpenCode relay | One-model-locked; cost scales with screenshots; safety checks you still must implement |
| **OpenAI computer use / Agents API** (Sep 2026 private beta of hosted-browser Agents API; `computer` tool for *your* environment) | `computer_call` structured actions; hosted variant runs their browser ([developers.openai.com/api/docs/guides/tools-computer-use](https://developers.openai.com/api/docs/guides/tools-computer-use), [developers.openai.com/api/docs/changelog](https://developers.openai.com/api/docs/changelog)) | Public beta | Tokens; model-tier pricing | Batched actions per turn; SDK drivers for your own desktop; robust safety-check callbacks ([integration recipes](https://developers.openai.com/api/docs/guides/tools-computer-use-integration)) | not provider-agnostic; hosted agent variant isn't your machine |
| **Gemini computer use** (built-in tool for Gemini 3.x/3.5 Flash, browser+mobile+desktop) | Model returns clicks/keystrokes; app executes ([ai.google.dev/gemini-api/docs/computer-use](https://ai.google.dev/gemini-api/docs/computer-use)) | Shipped in 3.5 Flash (2026) | Token-priced | Cheap fast-tier; already in your catalog (gemini-4-argon) | Grounding still best at browser/mobile; desktop-vision loop less polished than Claude's |
| **UFO 2 "Desktop AgentOS"** (Microsoft research) | HostAgent + per-app AppAgents; **hybrid UIA + vision** control detection; PiP virtual desktop ([arxiv.org/html/2504.14603v2](https://arxiv.org/html/2504.14603v2)) | Research framework, code on GitHub (microsoft/UFO) | MIT-style OSS | Windows-first; exactly the API+GUI hybrid pattern you want; pattern rich | Prototype-grade productization; heavy to adopt wholesale |
| **UI-TARS / UI-TARS-2 (ByteDance)** | End-to-end screenshot→action GUI model; 47.5 OSWorld / 50.6 WindowsAgentArena ([arxiv.org/abs/2509.02544](https://arxiv.org/html/2509.02544v2) / [github.com/bytedance/UI-TARS-desktop](https://github.com/bytedance/ui-tars)) | Open weights + desktop app | OSS (MIT) | Local grounding model possible; strong benchmark | 7B–72B compute; multi-GB VRAM competes with audio stack on this machine; app targets *their* desktop |
| **Agent S2 / S3 (Simular)** | Compositional agent; OSWorld SOTA ~63.5 (S3 + bBoN) ([codesota.com](https://www.codesota.com/benchmark/osworld)) | OSS research | MIT | State-of-the-art open pipeline | Complex harness meant for eval cluster, not consumer app |
| **OmniParser V2 (+ OmniTool)** (Microsoft) | Screenshot → interactable elements + captions; ScreenSpot Pro 39.6; ~0.6s/frame on A100 (~1s on 3060) ([microsoft/OmniParser](https://github.com/microsoft/OmniParser), [HF OmniParser-v2.0](https://huggingface.co/microsoft/OmniParser-v2.0)) | Stable OSS | OSS detector MIT-flavored; model weights mixed CC-BY-4.0 | Ideal as *grounding layer* inside your own loop | Needs GPU briefly each capture; not a full agent |
| **browser-use** | Web-agent Python/T-SDK harness; ~110k★ MIT; cloud $0.02/hr ([github.com/browser-use/browser-use](https://github.com/browser-use/browser-use)) | Very mature for web subset | MIT OSS | Perfect for "do it in the browser" tasks | Web only — no native apps |
| **Open Interpreter / self-operating-computer lineage** | Code-actor agents for desktop | Aging (pre-agent era) | OSS | Good historical inspiration | Largely superseded by the above |

Recommended **Windows orchestration primitives** under your own algorithm (for your hybrid API+GUI mandate), in priority order:
1. **Native/API layer**: PowerShell `AutomationElement` / cmdlets fitting; WMI/COM when programmatically supported (Office COM, etc.); Win32 UIA via **pywinauto** `backend="uia"` ([github.com/pywinauto/pywinauto](https://github.com/pywinauto/pywinauto)) and UI Automation C#-harness for structured trees.
2. **Human-GUI fallback**: **pynput / pyautogui / nut.js** using SendInput; AutoHotkey v2 shipped as a helper "sacred" companion exe — v2 is OSS (GPLv2) for noncommercial; keep it optional.
3. **Vision layer for grounded clicks**: **OmniParser V2** averages [0.6s on A100](https://huggingface.co/microsoft/OmniParser-v2.0), run as on-demand GPU microservice when UIA tree is unusable (games, custom-toolkit apps). Screenshot→bbox→ActionTarget list fed to LLM.
4. **OCR**: Windows.Media.Ocr (free, built-in, es+en) or RapidOCR; skip Tesseract as primary (slower, worse Windows UX).

**Recommendation:** Don't bolt onto a single provider's CUA. Build a small **planner–executor loop of your own** grounded on UIA-first → OmniParser fallback → SendInput click layer, feeding *any* of the catalog VLMs the UIA tree preview. Use Claude-computer-use or GPT-6-family `computer` tool as alternate executor back-ends (plugin interface) when their pricing/skill-lineup wins. Use UFO 2's hybrid-detection pattern as a doc reference, not a dependency.

---

## 2b. Voice Conversation Stack

Latency budget for natural conversation: aim for **first-audio-out ≤ 500–800 ms after EOU**; across three cloud hops accept up to ~1.2 s. Interaction: stream partial STT, allow barge-in (silero VAD triggers TTS-stop + LLM-cancel).

| Option | Category | Maturity | License/cost (2026) | Notes for your case |
|---|---|---|---|---|
| **faster-whisper (medium, int8, GPU)** | Local STT | Production-grade; the default choice in 2026 local pipelines ([modal.com](https://modal.com/blog/choosing-whisper-variants), [gigagpu.com](https://gigagpu.com/whisper-vs-faster-whisper-vs-whisperx/)) | MIT; free | es+en strong; ~150–350 ms partials; code-switching within an utterance best-effort (Whisper is language-per-segment; es/En mix usually acceptable, expect a few word drops) |
| **WhisperX** | Local STT + align + diarization | Mature | OSS | Word timestamps/diarization — useful for post-hoc memory, not needed for realtime loop |
| **Deepgram / Azure STT / OpenAI transcription** | Cloud STT | Production | $/min | Fallback when GPU busy or quality upgrade desired; Deepgram Nova-3 is fast (sub-300ms) |
| **gpt-realtime / gpt-realtime-2.x (OpenAI)** | Cloud realtime S2S | Production ([developers.openai.com](https://developers.openai.com/api/docs/changelog)) | ≈ $0.06/min ≈ gpt-realtime-2.1 $32/1M audio-tok ([forasoft](https://www.forasoft.com/blog/article/openai-realtime-api-pricing), [flowtivity.ai](https://flowtivity.ai/blog/gemini-3-1-flash-live-vs-gpt-realtime-1-5-voice-agent-comparison-2026/)) | Highest-sentience round-trip; but locks voice+reasoning to one model; not your normal path |
| **Gemini Live API (3.x/3.5-class) / Gemini Live** | Cloud realtime S2S | Public GA-ish, moving fast | ≈$0.005/min in + $0.018/min out ([justthink.ai](https://www.justthink.ai/compare/openai-realtime-vs-gemini-live-api), [tech-insider](https://tech-insider.org/openai-vs-google-vs-qwen-voice-ai-apis-2026/)) | 5–10× cheaper than OpenAI realtime; es/en/code-switching excellent; the better "premium fallback" |
| **Kokoro-82M** | Local TTS | Rising star 2025–26; consumers run realtime on modest GPUs ([kokorottsai.com](https://kokorottsai.com/)) | **Apache-2.0**; free | First pick; es voice acceptable; male/female; stream-friendly (chunk text → audio chunks) |
| **Piper** | Local TTS | Mature, boring, stable ([github.com/rhasspy/piper](https://github.com/rhasspy/piper)) | MIT; free | CPU-only fallback; robotic-ish but many es voices |
| **Chatterbox (Resemble)** | Local TTS + voice cloning | Production-ish 2025–26 | MIT; VRAM ~2–3 GB | Alternate if you want a cloned/branded voice |
| **XTTS-v2 (Coqui)** | Local TTS | Stable | **CPML — non-commercial**; 4–6 GB | Skip for v1 |
| **ElevenLabs (v3/multilingual v2, streaming websocket)** | Cloud TTS | Market gold standard for expressiveness ([elevenlabs docs](https://elevenlabs.io/docs/overview/models)) | Subscription tiers | Great es voice; use only if Kokoro quality fails on a specific voice |
| **Azure Speech TTS** | Cloud TTS | Production; cheap at scale ([migration comparison](https://aloa.co/ai/comparisons/ai-voice-comparison/elevenlabs-vs-azure-speech)) | ~$15–16/1M chars, free F0 anchor possible | There is actually a **free F0 tier** on Azure for days with ≤5M chars; good es-MX/es-ES voices; best cheap cloud fallback |
| **openWakeWord** | Wake word | OSS production ([docs](https://github.com/dscripka/openWakeWord)) | Apache-2.0; can custom-train "Allice" on [openwakeword.com](https://openwakeword.com/) | First pick |
| **Porcupine (Picovoice)** | Wake word | Production; best accuracy ([picovoice.ai](https://picovoice.ai/products/voice/wake-word/)) | Free tier w/ cloud account; closed SDK | Alternative if openWakeWord misses too often |
| **Silero VAD** | Voice activity | De-facto standard | MIT; free | Feed to all STT chunking + barge-in |

**Recommended voice architecture (hybrid, matching your GPU verdict):**
- Always-on: silero VAD + openWakeWord on CPU; faster-whisper `medium` on GPU (int8); Kokoro on GPU or CPU.
- Chat: cloud LLM from opencode-go:streamed text → Kokoro on-the-fly 300–500 ms chunks; camera-free.
- Optional premium mode: **Gemini Live** for times where emotional/expression quality matters most (a "cinematic" toggle), since it is the cheaper of the two realtime APIs; keep gpt-realtime as a second slot.
- Barge-in: pause TTS + cancel the current LLM turn on user speech start (VAD crossing threshold); if speaker output is used, prefer headphones or enable OS echo cancellation so the mic doesn't self-trigger.

---

## 2c. Animated Avatar with Emotions + Multi-monitor Roaming

| Option | Maturity | License/cost | Pros | Cons |
|---|---|---|---|---|
| **VRM 1.0 + three.js via `@pixiv/three-vrm`** (WebGL in webview) | The standard path for 2026 AI-companion / VTuber apps ([github.com/topics/vrm](https://github.com/topics/vrm?l=javascript&o=desc&s=updated), [dev.to Tauri+three-vrm companion](https://dev.to/animate/show-dev-a-vrm-desktop-companion-built-with-tauri-threejs-and-the-three-things-that-fought-ba4), [gabber.dev blog on realtime AI+three-vrm](https://gabber.dev/blog/build-a-threejs-3d-avatar-with-realtime-ai-vision-voice-lip-sync-nextjs)) | MIT | BlendShapes (emo: happy/sad/angry/surprised/neutral + blink), lip-sync morph targets, VRMA animation files, thousands of free avatars from VRoid Studio | Need to rig emotions → expressions mapping yourself; webview GPU perf is fine |
| **VRMA animation lib + own library** | Growing OSS | MIT (`@pixiv/three-vrm-animation`) | Pre-authored idle/greeting/dance motions; emotion state machine on top | You author/collect the animation set |
| **Live2D Cubism SDK** | Mature 2D vtuber look ([live2d.com/en/sdk/license/](https://www.live2d.com/en/sdk/license/)) | SDK free to develop; **publishing requires negotiated license + fees**; editor ~$102/yr or $15/mo semi ([reddit/146w130](https://www.reddit.com/r/Live2D/comments/146w130/is_live2d_free/)); pro rigs $100–800 ([kudos.tv](https://kudos.tv/blogs/stream-blog/live2d)) | Gorgeous expressive 2D | Licensing complexity; 2D only; model art cost; not ideal for OSS-ish homebrew |
| **Unity / Godot embedded window** | Unity's transparent window plugins flaky; Godot 4 requires tricks for transparent win | Unity runtime license; Godot MIT | Full 3D power | Heaviest path; separate process + IPC; overkill for v1 |
| **VTube Studio bridge** | Windows app + public websocket API for plugins ([DenchiSoft/VTubeStudio API](https://github.com/DenchiSoft/VTubeStudio), [api doc](https://denchisoft.com/wp-content/uploads/2021/05/VTube_Studio_Documentation_1_8_5_c.pdf)) | Free app; 3rd-party plugin use free | Ready-made animated 2D Live2D mascot with hotkey/parameter API | Requires VTS app running (extra weight); 2D only; not "own" rendering |

Transparent overlay + roaming (Windows, per-monitor DPI):
- Tauri 2: `transparent: true`, `alwaysOnTop: true`, `skipTaskbar`, `decorations: false`, `set_ignore_cursor_events(true)` for click-through; supports multi-window; *watch* a known 2025 bug with multi-monitor multi-window creation ([tauri#14019](https://github.com/tauri-apps/tauri/issues/14019)) — workaround: create windows serially and reposition; per-monitor DPI is handled by tao/wry since v2.
- Electron: most battle-tested combo for glassy overlays (used by every overlay companion in market); heavier.
- Roaming logic: single overlay window repositioned across monitors via `window.setPosition(...)` + DPI-scale adjustment; "roam" = idle wander animation + coordinate drift, snapped to monitor alive-range; if user sits still for >N minutes, fade out.
- Emotion engine: map LLM "mood" output (sad/happy/anxious/excited + intensity 0–1 message included in every turn) → VRM expression weights + a VRMA gesture bank + talk-gesture combos; lip sync = amplitude-based visemes with occasional phoneme overrides.

**Recommendation:** VRM + three.js in a transparent Tauri overlay window; emotions = expression blendshapes + small VRMA library; lip-sync = audio RMS-driven morphs; VTube Studio as an easy add-on later for streaming overlay use, not the core.

---

## 2d. Desktop Shell Framework

| Option | Tray | Transparent overlay | Multi-monitor | Footprint / energy | Other notes |
|---|---|---|---|---|---|
| **Electron (2026, ≥v38)** | ✅ mature | ✅ best-of-breed | ✅ solid; good multi-monitor APIs | ~93–168 MB idle RAM (debated: [Elanis benchmark](https://news.ycombinator.com/item?id=44120552); claims ~168 MB vs Tauri 42 MB [tech-insider](https://tech-insider.org/tauri-vs-electron-2026/)) | Bundle 80–150 MB; bundles Chromium; mature docs for overlays |
| **Tauri 2** | ✅ | ✅ (`transparent+alwaysOnTop`) | ✅ with the caveat bug fixed in later v2 points ([#14019](https://github.com/tauri-apps/tauri/issues/14019)) | ~42–86 MB idle; tiny bins ([rustify.rs](https://rustify.rs/articles/rust-tauri-vs-electron-2026)) | Rust bg; **can spawn any binary as sidecar** (e.g., Python or Go agent); WebView2 = no extra engine; tray API good ([tauri window ref](https://v2.tauri.app/reference/javascript/api/namespacewindow/), [multi-window/tray guide](https://www.oflight.co.jp/en/columns/tauri-v2-multi-window-system-tray)) |
| **Wails v3** (Go) | ✅ | ✅ (Windows API surface) | ✅ | ~85–163 MB per benchmark | Elegant Go bindings, but **v3 still maturing**; fewer companion-app templates |
| **Flutter desktop** | ✅ w/ plugins | ⚠️ Windows: tedious to get fully transparent + click-through with GL | Mixed window support | Mid | Own UI toolkit; not webview; overlay + multi-window needs work; fine if you'd prefer Dart |
| **Neutralino** | ✅ | ✅ | ⚠️ | Small | Lightweight but still least capable of this class; partner-less ecosystem |
| **Native C++/WinUI + WebView2** | ✅ | ✅ | ✅ | smallest | Highest dev cost; least portable |
| **Pure Python + pystray/pywebview** | ✅ | ⚠️ | ⚠️ | low | Interesting due to your Python AI stack match, but overlay/roaming/DPI feels fragile |

**Recommendation:** **Tauri 2** as shell + a **Python sidecar** carrying the whisper/Kokoro/OmniParser computer-control logic (both Apache/MIT, no ad-hoc webview). Electron is the runner-up if you want to eventually ship "consumer-polished" overlays without Rust involvement; Wails v3 is a clean middle option for Go lovers but still pre-1.0. This matches the three-process reality of this app (UI shell / Python AI services / tray+overlay windows) either way.

---

## 2e. Memory / Vector Store

Vector stores:

| Option | Type | License | Footprint | Verdict for Allice |
|---|---|---|---|---|
| **Chroma** | Embedded, SQLite under the hood | Apache-2.0 | ~few hundred MB RAM module | Easiest drop-in; but its abstractions move fast, and "chroma as a service" temptation creeps in |
| **SQLite-vec (+ sqlite-fts5)** | Embedded, tiny C extension | MIT | <10 MB | Matches the fact that you already use SQLite as your main app db; no extra service |
| **Qdrant** | Server | Apache-2.0 | separate service | Overkill for a personal machine today |
| **pgvector + Postgres** | Server | OSS | service + Postgres | Great if you want a heavy relational memory core; not v1 |
| **LanceDB** | Embedded columnar w/ native HNSW | Apache-2.0 | ~tens of MB | Excellent embedded middle ground for larger corpora |
| **DuckDB-VSS / FAISS** | Library | — | vary | niche |
Sources: [firecrawl comparison](https://www.firecrawl.dev/blog/best-vector-databases), [kanopylabs embedded trio](https://kanopylabs.com/blog/lancedb-vs-chroma-vs-sqlite-vec), [braintrust 2026](https://www.braintrust.dev/articles/best-vector-databases-for-rag-2026), [encore](https://encore.dev/articles/best-vector-databases), [iternal](https://iternal.ai/insights/best-vector-databases-2026).

Agent-memory layers:

| Option | License | Access model | Notes |
|---|---|---|---|
| **mem0** | Apache-2.0 OSS core | Facts extraction + search over user/agent/run scopes | Most "drop-in"; published benchmarks are disputed ([digitalapplied](https://www.digitalapplied.com/blog/open-source-agent-memory-mem0-letta-zep-compared), [plur.ai](https://plur.ai/blog/mem0-vs-letta-vs-zep/), [devgenius](https://blog.devgenius.io/ai-agent-memory-systems-in-2026-mem0-zep-hindsight-memvid-and-everything-in-between-compared-96e35b818da8)) |
| **Letta (MemGPT)** | Apache-2.0 | Full agent server; tiers of memory; self-editing memory | Very powerful but installs a whole agent runtime alongside yours |
| **Zep** | Professional OSS core (community) | Temporal Knowledge Graph (Graphiti) | Strong for time-aware relation queries; heavier to host |
| **LangGraph memory** | MIT | Checkpoint/threads in-graph | Great partner if you adopt LangGraph |

**Pragmatic default recommendation:**
- Single **SQLite** file: tables for `messages` (raw chronology), `episodes` (task/dialogue sessions, summarized), `semantic_facts` (mem0-style extracted bullets, embedded), `procedural_skills` (pointer to skill folder), plus an HNSW **sqlite-vec** index.
- Write-ahead pipeline: after each conversation turn, ask the chat model to emit structured "memory ops" (add/update/delete facts, summarize episode) — fast, local, controllable, no extra dependency; this is the same *shape* mem0 sells but costs zero extra service and is auditable.
- Embeddings: local **fastembed** (bge-small / mxbai, int8, CPU — trivial on this Ryzen/32GB) OR the provider's embedding endpoint; prefer local for privacy and offline-resilience.
- Add **Letta** later if you want richer autonomous self-writing memory/notes; don't co-host Zep's whole server for a personal app.

---

## 2f. Self-Improvement / Skills System

| Pattern | Maturity | License | Pros | Cons |
|---|---|---|---|---|
| **Anthropic Agent Skills (SKILL.md folders)** | Public **open standard** since Dec 2025 ([anthropic.com research](https://www.anthropic.com/research/equipping-agents-for-the-real-world-with-agent-skills), [platform docs](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview), [agentskills.io spec](https://agentman.ai/blog/agent-skills-ecosystem-report-2026)) | OSS standard | Simple folder+markdown(→scripts) format; progressive disclosure; growing tool ecosystem; skills interoperable across Claude/other harnesses | You author a gating + sandboxing policy yourself |
| **Voyager-style skill library** | Research staple | OSS | Code-as-skill, stored + retrieved by embedding; self-verifying | Life-long self-run loops are unsafe without review gates |
| **Letta memory-as-skills** | Production | OSS core | Self-editing procedures via core/block memory | Whole additional runtime |
| **Homegrown "skill repo + compiler"** | Standard | — | Yourself; best control | Most work |

**Recommended architecture (safe-first):**
1. Use the **Agent Skills** folder format: `skills/<name>/SKILL.md` + optional `scripts/` + `assets/` + `metadata.json` (version, trust level, capabilities, allowed_paths).
2. **Trust ladder**: `draft → reviewed → trusted → quarantined` (auto-quarantine on policy violation). A skill is only auto-executable at `trusted`.
3. **Generation loop (Voyager-lite)**: after a successful task, the agent proposes a SKILL.md + minimal script; it must pass (a) lint on paths/regex (deny secrets/destructive patterns), (b) dry-run sandbox (restricted PowerShell AppLocker-ish runbox or temp dir), (c) token-level summary shown to user → accept as `reviewed`.
4. **Runtime sandbox**: skills run only behind capability-gated APIs (`fs.read`, `fs.write` to white-list dirs, `ui.click`, `proc.run` w/ confirmation) enforced by the Tauri/Python host; no raw shell passthrough from skill code.
5. **Versioning & audit**: skills live in the Allice working repo under git; every auto-edit = a commit with a generated diff message; chat-log hook records which skill ran and when.

---

## 2g. Orchestration Framework

| Option | Language | Maturity / 2026 status | Pros | Cons for Allice |
|---|---|---|---|---|
| **LangGraph** | Python/JS | Everywhere; durable runtime ([langfuse comparison](https://langfuse.com/blog/2025-03-19-ai-agent-comparison), [diagrid](https://www.diagrid.io/blog/ai-agent-frameworks)) | Graph state machines; human-in-loop; persistence; huge ecosystem | Some ceremony for a desktop single-node agent |
| **OpenAI Agents SDK** | Python/TS | Production | Lightweight handoffs; tracing | Model-list convenience leans OpenAI; want to stay provider-agnostic |
| **Claude Agent SDK** | TS/Python | Grown fast; computer-use tooling most mature here ([aiagentshub guide](https://www.aiagentshub.net/blog/claude-agent-sdk-guide)) | Best-in-class for agent-on-machine orchestration, MCP + permissions + skills built-in | Tight coupling to Claude models (works via your relay, but limits the per-modality model picker) |
| **PydanticAI** | Python | 2026 favorite "no framework framework" | Type-safe agents, multi-model switching, small API; runs any OpenAI-compatible endpoint incl. your opencode-go relay | Fewer batteries (that's the point) |
| **Mastra (TS)** | TypeScript/Node | Popular in TS circles | Good for all-TS app | Would conflict with your Python AI layer requirement |
| **Homegrown loop** | Any | — | Zero ceremony; you already need a custom planner–executor loop for computer control | You own the tools-protocol code |

**Recommendation:** **PydanticAI** as the conversation/memory/skills router inside the Python sidecar (type-safe output structs drive TTS and avatar emotion perfectly), plus a **small homegrown planner–executor loop** for computer control that can call any catalog model and executes your UIA/OmniParser/SendInput primitive set. LangGraph only if you later want durable multi-agent flows; Claude Agent SDK as an *optional plug-in executor backend* rather than the spine.

---

## 3. Recommended Stack (v1)

```
┌──────────────────────────────────────────────────────────────────────┐
│ Tauri 2 shell (Rust)                                                 │
│  • tray icon + menu + autoswitch                                     │
│  • chat/settings window (WebView2, TS UI)                            │
│  • transparent always-on-top rover overlay window (three.js + VRM)   │
│  • per-monitor DPI + click-through + roaming logic                   │
│  • sidecar: python main app (fastapi, hidden console)                │
├──────────────────────────────────────────────────────────────────────┤
│ Python sidecar "allice-core"                                         │
│  • PydanticAI orchestrator + tool registry (provider-agnostic)       │
│  • model resolver → opencode-go endpoint, per-modality catalog       │
│  • voice: silero VAD → openWakeWord → faster-whisper(medium,int8)     │
│    → LLM stream → Kokoro-82M TTS (cloud fallback: Gemini Live opt)   │
│  • computer control: UIA/PowerShell first → OmniParser V2 grounding  │
│    fallback → SendInput executor (pynput/pywinauto)                  │
│  • memory: SQLite + sqlite-vec (episodic / semantic / procedural)    │
│  • embeddings: fastembed local (CPU)                                 │
│  • skills: SKILL.md Agent-Skills folders + trust gate + sandbox      │
└──────────────────────────────────────────────────────────────────────┘
```

Per-modality default picker from your catalog:
- Chat: glm-5.3 / deepseek-v4-pro / claude-haiku-5.5 (cheap) — user selectable.
- Vision (webcam + screenshots): gemini-4-argon-contributor / glm-5.3 / qwen3.8-max — user selectable.
- Audio slot kept **local** per hardware verdict; realtime S2S (Gemini Live cheapest, gpt-realtime premium) only as an optional mode.

---

## 4. Build-Phase Breakdown (MVP-first)

**Phase 0 — Skeleton (1–2 wk)**: Tauri 2 app w/ tray, settings window, config store, env-var auth (`ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`), simple chat window wired to opencode-go via per-modality picker. *Exit criterion:* "type → see streamed reply."

**Phase 1 — Voice loop (2–3 wk)**: silero VAD + openWakeWord + faster-whisper `medium` + Kokoro on-device streaming; barge-in support. *Exit:* "say 'Allice' → chat → hear reply <800 ms after final word."

**Phase 2 — Avatar (2 wk)**: transparent rover overlay (three.js + `@pixiv/three-vrm`), mood-driven expression blendshapes + lip sync, multi-monitor moves. *Exit:* visible emotion changes and lip sync matching TTS chunks.

**Phase 3 — Memory (1–2 wk)**: SQLite + sqlite-vec + mem0-style fact extraction after each turn + episode summaries. *Exit:* "remembers X from last session."

**Phase 4 — Computer control (3–4 wk)**: UIA tree + PowerShell + SendInput tools with permission gate; OmniParser V2 vision fallback service; screenshot→LLM action loop; approval prompts in tray for destructive ops. *Exit:* multi-step Windows tasks (>3 apps) with UIA first, GUI fallback.

**Phase 5 — Skills + vision (2–3 wk)**: SKILL.md skill library + trust ladder + sandboxed runner + git versioning; webcam capture (5s clips / 1–2 fps stills) wired to selected vision model. *Exit:* auto-created skill survives restart and runs safely.

**Phase 6 — Polish (ongoing)**: multi-voice management, streaming-text emotion tags, roaming frequency, auto-update of skills, telemetry of failures.

Total realistic MVP: voice+avatar+memory+basic-control ≈ 8–10 weeks part-time.

---

## 5. Open Questions (for the user)

1. Where should "Allice" data live — plain SQLite file in the project dir vs. a user-profile location (`%APPDATA%\Allice`)?
2. Trust ladder defaults: auto-execute `reviewed` skills silently, or always confirm until you have lived with them for a while?
3. Avatar style preference: anime/VRoid 3D vs. other? Affects who has to rig emotions/gestures and how cute-roaming feels.
4. Do you want "premium" realtime voice modes (Gemini Live) as a paid extra, or is local audio + text-model always good enough?
5. Which Windows version(s) does this machine run (10/11)? (Tray + UIA behaviors + WebView2 updates differ slightly.)

---

*Citations are inline as URLs. Web search failures: none — all topics returned usable 2025–2026 sources.*
