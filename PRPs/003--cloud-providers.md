# PRP: Proveedores en la nube (OpenRouter, OpenAI, Anthropic, Gemini)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** Completed (live round trips = HUMAN check with real keys)
> **Sub-plan:** GR-007 (multi-proveedor). Serie: 002 → **003** → 004 → 005
> **Layers touched:** [ ] Frontend (TS) · [ ] Rust shell · [x] Python core (`core/`)

---

## Goal

Con una clave configurada (variable `ALLICE_*_API_KEY` o llavero), elegir OpenRouter, OpenAI,
Anthropic o Gemini en una ranura hace que el turno **salga por ese proveedor** con streaming,
mood y errores iguales que con opencode. El core puede además **listar los modelos** de cada
proveedor para que el frontend (005) los guarde como catálogo.

## Why

- Cumple GR-007 para los cuatro proveedores en la nube.
- Gemini nativo también da por fin una ruta real a modelos estilo Google (hoy caen al modelo de chat).

## What

### Success Criteria

- [ ] `factory.build_model` construye el modelo correcto para `openrouter`, `openai`, `anthropic`, `gemini`.
- [ ] `GET /providers/{id}/models` devuelve `[{id, modality, label?}]` normalizado, usando la clave del core; errores (401, red, timeout) → `{error: "<detalle seguro>"}` con código 502/401, nunca la clave.
- [ ] `POST /providers/{id}/test` hace la llamada más barata posible (listar modelos) y responde `{ok, detail}`; la usará el botón "Probar conexión" de 005.
- [ ] Streaming `reply.delta` + `reply.mood` + `reply.done` funcionan con cada proveedor (tests offline con transporte HTTP simulado).
- [ ] `reply.start.model` muestra `"<proveedor>:<id>"` para no-opencode (opencode queda igual).
- [ ] Gates limpios; ninguna llamada de red en la suite por defecto.

---

## All Needed Context

### Documentation & References

```yaml
- file: PRPs/002--provider-foundation.md
  why: ProviderSpec, keys.get_key, factory, ResolvedModel — este PRP rellena los adaptadores
- file: core/allice_core/llm/opencode.py
  why: Patrón de adaptador: cliente SDK propio con default_headers, import perezoso, RoutedModel
- file: core/tests/test_opencode.py
  why: Cómo se testea un adaptador sin red (mirror)
- file: core/tests/test_agent_stream.py
  why: FunctionModel para streaming; el mood parser no depende del proveedor

- url: https://ai.pydantic.dev/models/openrouter/
  why: OpenRouterModel/OpenRouterProvider (presentes en pydantic_ai 2.61: providers/openrouter.py)
- url: https://openrouter.ai/docs/api-reference/list-available-models
  critical: GET https://openrouter.ai/api/v1/models es público; architecture.input_modalities incluye "image" ⇒ vision
- url: https://openrouter.ai/docs/api-reference/overview#headers
  why: HTTP-Referer / X-Title opcionales (app attribution) — enviar X-Title: Allice
- url: https://ai.pydantic.dev/models/openai/
- url: https://platform.openai.com/docs/api-reference/models/list
  critical: /v1/models no trae capacidades; incluye embeddings/tts/whisper/dall-e — filtrar
- url: https://ai.pydantic.dev/models/anthropic/
- url: https://docs.anthropic.com/en/api/models-list
  critical: cabeceras x-api-key + anthropic-version; paginado (has_more/last_id)
- url: https://ai.pydantic.dev/models/google/
  critical: GoogleModel requiere el extra `google` (paquete google-genai)
- url: https://ai.google.dev/api/models#method:-models.list
  critical: cabecera x-goog-api-key (no ?key= en la URL: acabaría en logs); filtrar supportedGenerationMethods ∋ "generateContent"; paginado (nextPageToken)
```

### Desired Structure

```text
core/allice_core/llm/adapters/
  __init__.py
  openrouter.py   # build(info, key, base_url) → RoutedModel ; list_models(key, base_url)
  openai.py
  anthropic.py
  gemini.py
core/allice_core/llm/factory.py      # despacha a adapters.*
core/allice_core/llm/catalog_fetch.py# list_models(provider) común: timeout, errores seguros, normalización
core/allice_core/app.py              # GET /providers/{id}/models, POST /providers/{id}/test
core/pyproject.toml                  # pydantic-ai-slim[openai,anthropic,google]==2.61.0
core/tests/adapters/test_*.py        # NUEVOS (httpx.MockTransport)
```

### Known Gotchas & Project Rules

```text
# CRITICAL: Imports perezosos de cada SDK dentro de build() — el arranque del sidecar no debe
#   pagar anthropic/google-genai (ver nota "First Anthropic-style turn is slow" en README).
# CRITICAL: Nunca poner la clave en una URL (Gemini acepta ?key=): siempre cabecera.
# CRITICAL: Redactar con keys.redact() TODO texto de excepción antes de reply.error / respuesta HTTP.
# CRITICAL: RoutedModel.client hoy es AsyncOpenAI | AsyncAnthropic — ampliar el tipo (o Any con
#   comentario) para google-genai; el agente cierra/reutiliza clientes igual que hoy.
# GOTCHA: pydantic-ai-slim está fijado ==2.61.0; añadir solo el extra [google] y regenerar lock
#   para win + mac (required-environments del PRP 001).
# GOTCHA: OpenAI /v1/models: quedarse con ids que empiezan por gpt-, o1/o3/o4…, chatgpt-; descartar
#   embedding, tts, whisper, dall-e, moderation, realtime, audio, transcribe, image. Modality:
#   "vision" para familias multimodales conocidas, "text" resto (advisory, como hoy).
# GOTCHA: Anthropic: todos los modelos actuales aceptan imagen ⇒ modality "vision".
# GOTCHA: Gemini ids vienen como "models/gemini-…" — quitar el prefijo al normalizar.
# GOTCHA: OpenRouter ids contienen "/" (anthropic/claude-…) — son ids opacos, no partir.
# GOTCHA: Límite de respuesta en list_models: timeout 10 s, máx. ~2000 modelos (OpenRouter tiene
#   cientos), ordenar por id.
# RULE: Suite offline. Las pruebas reales van con marca nueva `live` (deselected por defecto,
#   como `gpu`) y necesitan la clave en el entorno.
```

---

## Implementation Blueprint

### Contratos

```python
# adapters/<p>.py
def build(info: ModelInfo, *, key: str, base_url: str | None) -> RoutedModel: ...
async def list_models(*, key: str, base_url: str | None, client: httpx.AsyncClient) -> list[ModelInfo]: ...

# catalog_fetch.py
class CatalogFetchError(Exception): status: int; detail: str   # detail ya redactado
async def fetch_catalog(provider: ProviderId, settings: Settings) -> list[ModelInfo]
```
```text
GET  /providers/{id}/models → 200 {models: [{id, modality, label?}], fetchedAt}
                            → 401 {error} sin clave / clave rechazada · 502 {error} red/proveedor
POST /providers/{id}/test   → 200 {ok: bool, detail}   (nunca 5xx: es un diagnóstico)
```

### Tasks (in execution order)

```yaml
Task 1: Dependencias — extra [google] en pydantic-ai-slim; uv lock; verificar árbol win/mac
Task 2: catalog_fetch.py — cliente httpx compartido, timeout, mapeo de errores, redacción + tests
Task 3: adapters/openrouter.py (OpenRouterProvider; X-Title: Allice) + list_models + tests
Task 4: adapters/openai.py (OpenAIChatModel + OpenAIProvider; filtro de ids) + tests
Task 5: adapters/anthropic.py (AnthropicModel; paginación) + tests
Task 6: adapters/gemini.py (GoogleModel + GoogleProvider; cabecera; paginación; quitar "models/") + tests
Task 7: factory.py despacha; quitar ProviderNotAvailableError para estos 4
Task 8: app.py — /providers/{id}/models y /providers/{id}/test + tests
Task 9: agent.py — reply.start.model con prefijo de proveedor (no opencode) + test
Task 10: pytest marker `live` + un test live por proveedor (skip si falta su env var)
Task 11: Docs — README (IPC, providers, limitaciones: modality advisory), worklog
```

### Pseudocode

```python
# adapters/openrouter.py
def build(info, *, key, base_url):
    from pydantic_ai.models.openrouter import OpenRouterModel
    from pydantic_ai.providers.openrouter import OpenRouterProvider
    provider = OpenRouterProvider(api_key=key, app_title="Allice")   # verificar nombre de parámetro en 2.61
    return RoutedModel(info=info, model=OpenRouterModel(info.id, provider=provider), ...)

async def list_models(*, key, base_url, client):
    r = await client.get(f"{base_url or OPENROUTER_BASE}/models")
    r.raise_for_status()
    return [ModelInfo(id=m["id"],
                      modality="vision" if "image" in m["architecture"]["input_modalities"] else "text",
                      endpoint_style="openai-completions")
            for m in r.json()["data"]]
```

---

## Validation Loop

```bash
cd core && uv lock && uv sync && uv run ruff check . && uv run mypy . && uv run pytest -q; cd ..
# Live (opcional, cuesta tokens): export ALLICE_OPENROUTER_API_KEY=… ; uv run pytest -q -m live
```
Manual: con una clave de cada uno, editar `models.providers.chat` y `models.chat` en settings.json
(la UI llega en 005) → turno real en streaming; `curl /providers/openrouter/models | head`.

## Final Checklist

- [ ] 4 adaptadores con build + list_models + tests offline
- [ ] Ninguna clave en URL, log o respuesta
- [ ] Lock válido win + mac
- [ ] Gates + docs + worklog

## Anti-Patterns to Avoid

- ❌ Importar SDKs a nivel de módulo
- ❌ Un adaptador "genérico OpenAI" para Anthropic/Gemini (pierden features y errores claros)
- ❌ Tests que llamen a la red sin marca `live`

## Notes

- Confianza: **7/10** — dependencia de los nombres exactos de parámetros de pydantic-ai 2.61 para
  OpenRouter/Google (verificar en `.venv/.../pydantic_ai/providers/*.py` antes de escribir).
- Fuera de alcance: usar GoogleModel también para los modelos `google` de opencode (posible PRP aparte).
