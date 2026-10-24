# Worklog: Landscape Research — Allice Assistant
> Sub-plan: pre-planning research · Created 2026-10-23 · Goal: survey options for a hybrid desktop AI companion with computer control, voice, vision, avatar, memory, and self-improving skills

---

## 2026-10-23 — Hardware check + options research (subagent)
- Time: ~2026-10-23 (research session)
- What was done:
  - Hardware check via `nvidia-smi` + PowerShell `Get-CimInstance` (VideoController / Processor / ComputerSystem).
  - Web research (2025–2026 sources) across all seven option areas: computer-use agents, voice stack, avatars, desktop shells, memory/vector stores, skills systems, orchestration frameworks.
  - Wrote full decision-ready report to `.aiw/research/options-report.md` (options tables + per-area recommendations + Recommended Stack v1 + MVP phase plan + citations).
- Hardware verdict: **RTX 3060 12 GB** (driver 616.92) + Ryzen 5 3400G 4C/8T + 32 GB RAM. Local audio stack (faster-whisper medium int8 ~2.2 GB + Kokoro-82M ~1 GB + Silero VAD + openWakeWord) fits in ~4–5 GB VRAM, leaving ~7 GB headroom. **Verdict: local audio viable**; keep chat/vision on the opencode-go cloud catalog.
- Top recommendations:
  - Computer control: homegrown planner–executor hybrid — PowerShell/Win32 UIA (pywinauto) first, OmniParser V2 vision grounding fallback, SendInput executor; providers' computer-use APIs as pluggable executor backends.
  - Voice: faster-whisper medium (local) → catalog chat LLM (streamed) → Kokoro TTS (local); Silero VAD + openWakeWord always-on; Gemini Live as optional premium realtime mode (cheaper than OpenAI realtime).
  - Avatar: VRM 1.0 + three.js (`@pixiv/three-vrm`) in transparent always-on-top Tauri overlay window; blendshape emotions + VRMA gestures; Live2D skipped (licensing cost).
  - Shell: Tauri 2 + Python sidecar (Electron runner-up if Rust is a dealbreaker).
  - Memory: single SQLite + sqlite-vec; mem0-style fact extraction pipeline implemented in-house (no extra service); local CPU embeddings (fastembed).
  - Skills: Anthropic Agent Skills open standard (SKILL.md folders) + trust ladder (draft→reviewed→trusted→quarantined) + git versioning + capability-gated sandbox.
  - Orchestration: PydanticAI for conversation/memory routing + small homegrown loop for computer control.
- Open questions for the user (≤5):
  1. Data location: project dir vs `%APPDATA%\Allice`?
  2. Skill trust defaults: silent auto-execute for `reviewed` skills or always confirm first?
  3. Avatar style preference (anime/VRoid 3D vs other)?
  4. Want a paid premium realtime-voice mode (Gemini Live), or is local audio + text LLM always enough?
  5. Which Windows version (10/11) is this machine running?
- Issues: none — all web searches returned usable sources; all diagnostic commands succeeded.
