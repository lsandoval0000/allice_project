# PRP: Voz en macOS (STT/TTS en Apple Silicon + permiso de micrófono)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** Completed (TCC prompt in the bundled app and a spoken turn = HUMAN checks)
> **Sub-plan:** macOS port (continúa PRP 001). GR-004 (audio local) se mantiene.
> **Layers touched:** [ ] Frontend (TS) · [x] Rust shell (bundle) · [x] Python core (`core/`)

---

## Goal

En un Mac con Apple Silicon la voz funciona igual que en Windows: push-to-talk / micrófono abierto
→ Whisper transcribe → el chat responde → Kokoro habla. Sin CUDA, sin avisos de "degradado"
cuando la CPU es el camino *previsto*, y con un mensaje accionable cuando macOS bloquea el
micrófono.

## Why

- PRP 001 dejó la voz compilando pero sin adaptar: el ladder de Whisper prueba 3 variantes CUDA
  que en Mac nunca existen y acaba en CPU marcándolo como "degraded".
- macOS exige permiso de micrófono (TCC). Sin `NSMicrophoneUsageDescription` una app empaquetada
  no puede pedirlo, y un micrófono bloqueado entrega **silencio digital**, no un error.

## What

### Success Criteria

- [ ] darwin: Whisper carga directo en `cpu/int8`, con hilos = núcleos de rendimiento, sin
      marcarse como degradado; Windows/Linux sin cambios (ladder CUDA intacto).
- [ ] darwin: Kokoro usa el proveedor ONNX medido como más rápido en Apple Silicon (CPU vs
      CoreML), sin aviso de CUDA.
- [ ] Latencias medidas en este Mac (M4) documentadas: carga, transcripción de las fixtures es/en,
      síntesis de una frase. Si `medium` no cabe en el presupuesto, se documenta la alternativa.
- [ ] Captura que solo entrega ceros durante ≥ 2 s ⇒ `/voice/status` `detail` explica cómo dar
      permiso (Ajustes del Sistema → Privacidad y seguridad → Micrófono).
- [ ] `src-tauri/Info.plist` con `NSMicrophoneUsageDescription` (Tauri 2 lo fusiona al empaquetar).
- [ ] Tests offline de cada decisión por plataforma; gates limpios.

---

## All Needed Context

```yaml
- file: core/allice_core/voice/stt.py      # load_whisper ladder, SttBackend.describe, register_cuda_libraries
- file: core/allice_core/voice/tts.py      # default_kokoro_factory, KOKORO_PROVIDERS, load_kokoro
- file: core/allice_core/voice/capture.py  # sounddevice (Core Audio en Mac), frames
- file: core/allice_core/voice/runtime.py  # VoiceStatus detail, carga de modelos
- file: core/allice_core/paths.py          # patrón `platform: str = sys.platform` (mypy)
- url: https://v2.tauri.app/distribute/macos-application-bundle/#native-configuration
  why: src-tauri/Info.plist se fusiona en el bundle
- url: https://developer.apple.com/documentation/bundleresources/information-property-list/nsmicrophoneusagedescription
```

Hallazgos en este Mac (Apple M4, 4 P-cores, 24 GB):
`ctranslate2.get_cuda_device_count() == 0`, tipos CPU `{int8, int8_float32, float32}`;
ONNX Runtime 1.31 ofrece `CoreMLExecutionProvider` y `CPUExecutionProvider`; PortAudio solo
expone `Core Audio`; 4 micrófonos enumerados.

### Known Gotchas & Project Rules

```text
# CRITICAL: GR-004 — audio solo local. Nada de APIs de voz en la nube.
# CRITICAL: mypy poda ramas por plataforma: leer sys.platform en una variable `str` (paths.py).
# CRITICAL: no tocar el camino Windows (CUDA ladder, onnxruntime-gpu): solo se ramifica darwin.
# GOTCHA: CTranslate2 no tiene backend Metal; mlx-whisper sería otra dependencia y otro modelo —
#   fuera de alcance salvo que la medición muestre que CPU int8 no sirve.
# GOTCHA: CoreML EP con grafos de forma dinámica (Kokoro) puede compilar lento o caer a CPU por
#   nodos — medir, no suponer.
# GOTCHA: TCC atribuye el permiso al proceso "responsable": en `tauri dev` es la terminal; en la
#   app empaquetada, Allice.app. El sidecar Python hereda esa atribución.
# RULE: lo que solo se verifica con la app empaquetada (diálogo TCC) es HUMAN check.
```

---

## Implementation Blueprint

```yaml
Task 1: stt.py — plan de intentos por plataforma: darwin ⇒ [(cpu, int8)] no degradado,
        cpu_threads = hw.perflevel0.physicalcpu (fallback cpu_count//2); resto igual. Tests.
Task 2: tts.py — proveedor Kokoro en darwin según medición; tests del factory por plataforma.
Task 3: capture/runtime — detector de silencio digital (≥ 2 s de ceros exactos) ⇒ detail con
        la ruta de permisos de macOS (texto genérico en otras plataformas). Tests.
Task 4: src-tauri/Info.plist (NSMicrophoneUsageDescription).
Task 5: Medición real (prefetch + fixtures es/en + frase TTS) → README "Voice on macOS",
        worklog macos-port, HUMAN checks.
```

## Validation Loop

```bash
cd core && uv run ruff check . && uv run mypy . && uv run pytest -q && uv run pytest -q -m gpu; cd ..
cd src-tauri && cargo clippy --all-targets -- -D warnings && cargo test; cd ..
```
Manual: `pnpm tauri dev` → Settings → Voice: activar, elegir micrófono, mantener el atajo y
hablar → transcripción + respuesta hablada. Con el permiso de micrófono denegado → aviso.

## Anti-Patterns to Avoid

- ❌ Marcar la CPU como "degraded" en Mac (es el camino previsto)
- ❌ Añadir mlx/PyTorch sin una medición que lo justifique
- ❌ Romper el ladder CUDA de Windows

## Notes

- Confianza: **7/10** — depende de la latencia real de `medium` en CPU.
- Resultado de la medición (M4): `medium` en CPU tarda ~5,4 s por frase (descartado); `small`
  ~1,6 s con el mismo texto en las fixtures es/en; `base` ~0,5 s con errores en nombres
  propios. Decisión del usuario: **`small` en CPU** por defecto en macOS. mlx-whisper queda
  como opción futura si hace falta bajar de 1 s.
- Kokoro: CPU 0,80 s frente a CoreML 0,84 s para 3,9 s de audio (CoreML solo cubre 884 de 2.138
  nodos) ⇒ CPU, sin cambios de código.
- El ajuste `voice.stt` (hoy "auto") no se ha conectado a una elección de tamaño: queda para
  cuando la pestaña Voice tenga selector.
