# PRP: Proveedores locales (Ollama, LM Studio)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** Completed (real round trips with a running Ollama / LM Studio = HUMAN check)
> **Sub-plan:** GR-007. Serie: 002 → 003 → **004** → 005
> **Layers touched:** [ ] Frontend (TS) · [ ] Rust shell · [x] Python core (`core/`)

---

## Goal

Allice puede conversar con un modelo que corre **en la propia máquina** vía Ollama o LM Studio,
sin clave ni coste. El core detecta si el servidor local está levantado, lista sus modelos
instalados y da errores accionables ("Ollama no está corriendo en localhost:11434").

## Why

- Cumple GR-007 para los proveedores locales.
- Encaja con el port a Mac (Apple Silicon corre bien modelos locales) y con la regla de privacidad
  ya aplicada al audio.

## What

### Success Criteria

- [ ] `ollama` y `lmstudio` construyen modelo y hacen streaming con mood como los demás.
- [ ] `GET /providers/{id}/models` lista modelos instalados (Ollama `/api/tags`, LM Studio `/v1/models`).
- [ ] `POST /providers/{id}/test` distingue: servidor no accesible / accesible sin modelos / ok.
- [ ] `baseUrl` configurable (otra máquina de la LAN); por defecto `http://127.0.0.1:11434` y `http://127.0.0.1:1234/v1`.
- [ ] Primer turno con un modelo frío (carga en RAM) no da timeout prematuro.
- [ ] Gates limpios, suite offline.

---

## All Needed Context

### Documentation & References

```yaml
- file: PRPs/002--provider-foundation.md   # ProviderSpec (kind "local", key_env None), factory
- file: PRPs/003--cloud-providers.md       # catalog_fetch.py, contrato de adaptador, endpoints /models y /test
- url: https://ai.pydantic.dev/models/openai/#ollama
  why: OllamaProvider (presente en pydantic_ai 2.61: providers/ollama.py) sobre la API compatible OpenAI (/v1)
- url: https://github.com/ollama/ollama/blob/main/docs/api.md#list-local-models
  critical: GET /api/tags (sin /v1) → models[].name ("llama3.2:3b"); /api/show da capabilities ("vision")
- url: https://github.com/ollama/ollama/blob/main/docs/openai.md
  critical: chat por /v1/chat/completions; api_key cualquiera no vacía ("ollama")
- url: https://lmstudio.ai/docs/app/api/endpoints/openai
  critical: OpenAI-compatible en :1234/v1; /v1/models lista modelos descargados/cargados
- url: https://lmstudio.ai/docs/app/api/endpoints/rest
  why: /api/v0/models da type ("llm"/"vlm"/"embeddings") y state (loaded/not-loaded) — mejor metadata
```

### Desired Structure

```text
core/allice_core/llm/adapters/ollama.py    # build (OllamaProvider, base_url + "/v1"), list_models (/api/tags + /api/show)
core/allice_core/llm/adapters/lmstudio.py  # build (OpenAIProvider base_url), list_models (/api/v0/models, fallback /v1/models)
core/allice_core/llm/factory.py            # despacho
core/tests/adapters/test_ollama.py, test_lmstudio.py
```

### Known Gotchas & Project Rules

```text
# CRITICAL: Ollama tiene DOS bases: nativa (http://host:11434/api/...) y OpenAI (/v1). Guardar en
#   settings la base nativa (sin /v1) y derivar la otra; documentarlo en ProviderSpec.
# CRITICAL: LM Studio al revés: el usuario conoce "http://localhost:1234/v1"; derivar /api/v0 quitando /v1.
# CRITICAL: Timeouts: la carga de un modelo frío puede tardar >30 s. Conexión corta (2 s, para
#   detectar "no está corriendo" rápido) + lectura larga (p. ej. 300 s) solo para el turno.
# CRITICAL: baseUrl apunta a la LAN como mucho; validar esquema http/https y no seguir redirecciones.
#   El core sigue escuchando solo en 127.0.0.1 — esto es saliente, no cambia la superficie.
# GOTCHA: Ollama exige api_key no vacía en el cliente OpenAI aunque la ignore → "ollama".
# GOTCHA: excluir modelos de embeddings de la lista (Ollama: families/capabilities; LM Studio: type).
# GOTCHA: /api/show es una petición por modelo; limitar concurrencia (p. ej. 4) y tolerar fallos
#   (modality "text" si no se puede saber).
# GOTCHA: modelos pequeños locales a menudo ignoran el formato [mood:…] — el parser ya tolera su
#   ausencia; no endurecer el prompt aquí.
# RULE: tests offline con httpx.MockTransport; live con marca `live` (requiere servidor local).
```

---

## Implementation Blueprint

### Tasks (in execution order)

```yaml
Task 1: ProviderSpec — default_base_url correctos; helper de bases derivadas + tests
Task 2: adapters/ollama.py — build + list_models (+ /api/show para vision) + tests
Task 3: adapters/lmstudio.py — build + list_models (/api/v0 con fallback /v1) + tests
Task 4: catalog_fetch / test endpoint — mensajes específicos de "no accesible" para kind=local
Task 5: Timeouts diferenciados en el cliente del turno para kind=local + test
Task 6: factory despacho; docs README (sección "Modelos locales": instalar Ollama/LM Studio,
        `ollama pull …`), worklog
```

### Pseudocode

```python
async def list_models(*, key, base_url, client):
    native = (base_url or OLLAMA_BASE).rstrip("/")
    tags = (await client.get(f"{native}/api/tags", timeout=CONNECT_PROBE)).json()["models"]
    infos = await gather_limited(4, [_describe(client, native, t["name"]) for t in tags])
    return [i for i in infos if i is not None]          # None = embeddings

async def _describe(client, native, name):
    try:
        caps = (await client.post(f"{native}/api/show", json={"model": name})).json().get("capabilities", [])
    except httpx.HTTPError:
        caps = []
    if "embedding" in caps and "completion" not in caps:
        return None
    return ModelInfo(id=name, modality="vision" if "vision" in caps else "text", endpoint_style="openai-completions")
```

---

## Validation Loop

```bash
cd core && uv run ruff check . && uv run mypy . && uv run pytest -q; cd ..
# Live: ollama serve & ; ollama pull qwen3:4b ; uv run pytest -q -m live -k ollama
```
Manual: Ollama apagado → `/providers/ollama/test` dice que no está corriendo; encendido con un
modelo → turno real en streaming desde Allice (settings editados a mano hasta 005).

## Final Checklist

- [ ] Ambos adaptadores + listados + tests
- [ ] Errores accionables cuando el servidor no está
- [ ] Turno frío no corta por timeout
- [ ] Docs + worklog

## Anti-Patterns to Avoid

- ❌ Arrancar/instalar Ollama desde Allice (fuera de alcance; solo detectar)
- ❌ Timeout único corto para todo

## Notes

- Confianza: **8/10**.
