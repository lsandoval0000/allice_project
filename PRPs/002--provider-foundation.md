# PRP: Base multi-proveedor (registro, claves, settings, resolver)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** In Progress — código hecho; falta añadir `keyring` al lock (sin red). Ver `.aiw/worklogs/providers.md`
> **Sub-plan:** none — nueva regla GR-007 (multi-proveedor con selector). Serie: 002 → 003 → 004 → 005
> **Layers touched:** [x] Frontend (TS, solo schema) · [ ] Rust shell · [x] Python core (`core/`)

---

## Goal

El core sabe trabajar con **varios proveedores** de modelos y cada ranura (`chat`, `vision`,
`utility`) elige **proveedor + modelo**. Este PRP crea la infraestructura y migra opencode-go a
ella **sin cambiar su comportamiento**: tras implementarlo, Allice funciona exactamente igual que
hoy con la misma clave y los mismos settings. Los adaptadores nuevos llegan en 003 (nube) y 004
(local); la UI en 005.

## Why

- Decisión del usuario 2026-10-27: añadir proveedores con selector conservando opencode-go
  (OpenRouter, OpenAI, Anthropic, Gemini, Ollama, LM Studio).
- Hoy todo está acoplado a opencode-go: una sola variable de clave, un `build_model` con URLs de
  opencode, un catálogo único y `models.chat` como id "desnudo".
- Separar "qué proveedor" de "qué modelo" es la pieza que desbloquea los otros tres PRPs.

## What

### Success Criteria

- [ ] `ProviderId` = `opencode | openrouter | openai | anthropic | gemini | ollama | lmstudio`, con un registro único en Python y su espejo en TS.
- [ ] Settings: `models.providers.{chat,vision,utility}` (default `"opencode"`) y nueva sección `providers.<id>` (`enabled`, `baseUrl?`, `catalog`). Un `settings.json` existente se lee **sin cambios** y resuelve a opencode.
- [ ] Claves: variable de entorno por proveedor **o** llavero del sistema (Windows Credential Manager / macOS Keychain). La clave nunca vuelve al frontend, nunca se loguea.
- [ ] Endpoints: `GET /providers` (estado sin secretos), `PUT /providers/{id}/key`, `DELETE /providers/{id}/key`.
- [ ] `build_model` despacha por proveedor; opencode conserva URLs, `User-Agent` y `x-opencode-session`.
- [ ] Un proveedor aún sin adaptador (todos salvo opencode en este PRP) produce un `reply.error` claro, no un crash.
- [ ] Todos los tests existentes siguen pasando; gates limpios.
- [ ] GR-007 registrada en `.aiw/global-plan.md`.

---

## All Needed Context

### Documentation & References

```yaml
- file: core/allice_core/llm/opencode.py
  why: build_model actual, RoutedModel, cabeceras, NoKeyError, KEY_ENV_VAR — el patrón a generalizar
- file: core/allice_core/llm/resolver.py
  why: Orden de resolución (catálogo activo → seed → default); se añade la dimensión proveedor
- file: core/allice_core/llm/catalog.py
  why: ModelInfo / EndpointStyle; endpoint_style sigue siendo relevante solo dentro de opencode
- file: core/allice_core/config.py
  why: Settings pydantic (ModelSelection l.76, CatalogCache l.93, OpenCodeSettings l.122); extra="ignore", frozen
- file: core/allice_core/agent.py
  why: l.126 captura NoKeyError; l.187-192 resolver + build_model(info, base_url=settings.opencode.base_url)
- file: core/allice_core/app.py
  why: l.394 has_subscription_key → backend.status; patrón de rutas @app.get(..., tags=[...]) desde l.478
- file: src/shared/settings.ts
  why: Schema TS (OpenCodeSettings l.116, Settings l.122, SETTINGS_SECTIONS l.133, normalización l.287, serialización l.345)
- file: src/shared/catalog.ts
  why: Fuente única del catálogo opencode; activeCatalog() — no se toca su semántica
- file: src-tauri/src/main.rs
  why: key_status / SUBSCRIPTION_KEY_ENV — se mantiene para opencode (lo usa keyStatus.ts) hasta 005
- file: .aiw/global-plan.md
  why: GR-001/GR-002 (opencode-only) quedan superadas en parte por GR-007

- url: https://ai.pydantic.dev/models/overview/
  why: Proveedores nativos de pydantic-ai 2.61 (openai, anthropic, google, openrouter, ollama presentes en .venv)
- url: https://pypi.org/project/keyring/
  why: Backends WinVaultKeyring (Windows) y macOS Keychain; API get_password/set_password/delete_password
```

### Decisiones de diseño (tomadas aquí; revisar antes de implementar si alguna no encaja)

```text
D1 Selección: se AÑADE models.providers {chat, vision, utility} en vez de cambiar models.chat a
   "proveedor/modelo". Motivo: ids de OpenRouter ya contienen "/" ("anthropic/claude-…"), y así
   un settings.json antiguo sigue siendo válido (proveedor ausente ⇒ "opencode").
D2 Catálogos: cada proveedor tiene providers.<id>.catalog (misma forma CatalogCache). La sección
   `opencode` se queda donde está — no se migra — para no tocar catalogSync.ts ni datos guardados.
D3 Claves: el CORE es el único dueño del llavero (librería `keyring`, servicio "Allice",
   usuario = provider id). Orden de lectura: variable de entorno > llavero. El frontend solo
   ESCRIBE (PUT) — nunca lee. Rust no toca el llavero (evita dos implementaciones con formatos
   distintos de Credential Manager).
D4 El core sigue siendo de solo lectura sobre settings.json; los catálogos remotos (003/004) los
   devuelve el core y los guarda el frontend.
```

### Variables de entorno de claves

```text
opencode   ALLICE_OPEN_CODE_SUBSCRIPTION_KEY   (sin cambios)
openrouter ALLICE_OPENROUTER_API_KEY
openai     ALLICE_OPENAI_API_KEY
anthropic  ALLICE_ANTHROPIC_API_KEY
gemini     ALLICE_GEMINI_API_KEY
ollama     — (sin clave; opcional ALLICE_OLLAMA_API_KEY para instancias remotas con proxy)
lmstudio   — (sin clave)
```
Prefijo `ALLICE_` a propósito: no recoger por accidente un `OPENAI_API_KEY` del entorno del
desarrollador.

### Desired Structure

```text
core/allice_core/llm/
  providers.py     # NUEVO: ProviderId, ProviderSpec (label, needs_key, env var, default base URL, kind cloud/local)
  keys.py          # NUEVO: KeyStore (env > keyring), key_source(), set/delete, NoKeyError genérico
  factory.py       # NUEVO: build_model(provider, info, settings) → RoutedModel; despacha a adaptadores
  opencode.py      # se queda: adaptador opencode (build_opencode_model), re-exporta nombres antiguos
  resolver.py      # resolve() → (ProviderId, ModelInfo)
core/allice_core/config.py      # ModelSelection.providers, ProvidersSettings
core/allice_core/app.py         # /providers rutas; backend.status según proveedor de chat
core/allice_core/agent.py       # usa factory.build_model
core/tests/test_providers.py, test_keys.py, test_factory.py  # NUEVOS
src/shared/providers.ts         # NUEVO: espejo TS de ProviderId + metadatos de UI
src/shared/settings.ts          # schema + defaults + normalización + serialización
src/shared/settings.test.ts     # documento antiguo → providers por defecto
```

### Known Gotchas & Project Rules

```text
# CRITICAL: Compatibilidad hacia atrás. Settings sin `models.providers` ni `providers` ⇒ todo
#   "opencode". El test REAL_DOCUMENT de tests/test_config.py debe seguir pasando sin editarlo.
# CRITICAL: Un settings.json corrupto se pone en cuarentena, nunca se sobrescribe (settings.rs).
#   Las ampliaciones del schema TS deben tolerar campos ausentes/mal tipados como hoy (record()).
# CRITICAL: La clave nunca se loguea ni sale en errores. reply.error ya redacta la clave de
#   opencode; generalizar la redacción a TODAS las claves cargadas (keys.redact(text)).
# CRITICAL: PUT /providers/{id}/key acepta el secreto en el body JSON, responde solo
#   {configured: true, source}. Nunca un GET que devuelva el valor. Rechazar ids desconocidos
#   (422) y valores vacíos.
# CRITICAL: El core escucha en 127.0.0.1 con CORS de lista blanca — eso es lo que hace aceptable
#   un PUT de secretos por HTTP local. No ampliar CORS.
# GOTCHA: `keyring` en macOS: el ítem lo crea el binario python de uv; Keychain puede pedir
#   permiso si cambia el binario (p. ej. tras `uv python upgrade`). Si keyring falla o no hay
#   backend (CI, Linux sin secret service), degradar a "solo variable de entorno" con un log de
#   advertencia — nunca romper el arranque. Tests: keyring.set_keyring(InMemoryKeyring de test).
# GOTCHA: keyring en Windows (WinVaultKeyring) tiene límite ~2.5 KB por secreto; las API keys caben.
# GOTCHA: mypy strict — keyring trae tipos; si no, añadir a overrides de pyproject.
# GOTCHA: frozen pydantic + alias camelCase (populate_by_name=True) como el resto de config.py.
# GOTCHA: `agent.py` importa KEY_ENV_VAR de opencode para un mensaje: mantener el nombre exportado.
# RULE: Tests offline siempre (FunctionModel/TestModel). Ninguna llamada real en este PRP.
```

---

## Implementation Blueprint

### Contratos

```python
# providers.py
ProviderId = Literal["opencode", "openrouter", "openai", "anthropic", "gemini", "ollama", "lmstudio"]
@dataclass(frozen=True, slots=True)
class ProviderSpec:
    id: ProviderId
    label: str                  # "OpenRouter"
    kind: Literal["cloud", "local"]
    key_env: str | None         # None ⇒ no necesita clave
    default_base_url: str
PROVIDERS: Final[Mapping[ProviderId, ProviderSpec]]
DEFAULT_PROVIDER: Final = "opencode"
```
```python
# keys.py
KEYRING_SERVICE: Final = "Allice"
KeySource = Literal["env", "keychain"]
class NoKeyError(RuntimeError): provider: ProviderId           # mensaje incluye el env var, nunca el valor
def key_source(provider) -> KeySource | None
def get_key(provider) -> str                                    # NoKeyError si needs_key y no hay
def set_key(provider, value: str) -> KeySource                  # escribe en keyring
def delete_key(provider) -> None
def redact(text: str) -> str                                    # sustituye cualquier clave cargada por "***"
```
```python
# config.py
class ModelProviders(BaseModel): chat/vision/utility: ProviderId = "opencode"
class ModelSelection: ... + providers: ModelProviders = ModelProviders()
class ProviderSettings(BaseModel): enabled: bool = False; base_url: str | None (alias baseUrl); catalog: CatalogCache
class ProvidersSettings(BaseModel): openrouter/openai/anthropic/gemini/ollama/lmstudio: ProviderSettings
class Settings: ... + providers: ProvidersSettings
# Valor de proveedor desconocido en el JSON ⇒ "opencode" + warning (validador before), nunca excepción.
```
```text
GET    /providers           → [{id, label, kind, enabled, needsKey, configured, keySource, baseUrl}]
PUT    /providers/{id}/key  {key} → {configured: true, keySource: "keychain"}   | 422
DELETE /providers/{id}/key  → {configured: <true si queda env var>, keySource}
backend.status: "error" si el proveedor de la ranura chat necesita clave y no la tiene
               (detail nombra el proveedor y su env var). Se re-publica tras PUT/DELETE.
```
```ts
// src/shared/providers.ts
export const PROVIDER_IDS = ["opencode","openrouter","openai","anthropic","gemini","ollama","lmstudio"] as const;
export type ProviderId = (typeof PROVIDER_IDS)[number];
export const PROVIDER_META: Record<ProviderId, {label: string; kind: "cloud"|"local"; needsKey: boolean; defaultBaseUrl: string}>;
// settings.ts: ModelSelection.providers, ProviderSettings, Settings.providers, "providers" en SETTINGS_SECTIONS
```

### Tasks (in execution order)

```yaml
Task 0: Regla global
  - APPEND .aiw/global-plan.md: GR-007 (2026-10-27) — multi-proveedor con selector; opencode-go se
    conserva como proveedor por defecto; supersedes GR-001 en el punto "no Anthropic/OpenAI
    direct APIs" y GR-002 en "único proveedor"; GR-003 sigue aplicando a opencode. approved-by: user.

Task 1: providers.py + tests (registro, ids únicos, env vars con prefijo ALLICE_, locales sin clave)

Task 2: keys.py + tests
  - ADD dependency: `keyring>=25` en core/pyproject.toml; uv lock (verificar win + mac como en PRP 001)
  - TEST con keyring en memoria (keyring.backend.KeyringBackend mínimo en conftest); env > keychain;
    redact(); backend ausente ⇒ solo env, sin excepción

Task 3: config.py — schema nuevo + tests de compatibilidad (REAL_DOCUMENT intacto ⇒ todo opencode;
        proveedor inválido ⇒ opencode; providers.<id> parcial ⇒ defaults)

Task 4: resolver.py — resolve(modality) → ResolvedModel(provider, info)
  - opencode: lógica actual sin cambios
  - otros: buscar id en providers.<id>.catalog; si no está, ModelInfo(id=requested, modality="text")
    (los catálogos remotos no son exhaustivos y el usuario puede escribir un id a mano en 005)
  - ACTUALIZAR tests de resolver para la nueva forma de retorno

Task 5: factory.py — build_model(resolved, settings)
  - opencode → opencode.build_opencode_model (renombrado; mantener alias build_model en opencode.py)
  - resto → raise ProviderNotAvailableError(provider) (lo implementan 003/004)
  - MODIFY agent.py: usar factory; capturar NoKeyError y ProviderNotAvailableError → reply.error con
    detail seguro (redactado)

Task 6: app.py — rutas /providers + backend.status por proveedor
  - MIRROR estilo de las rutas /voice/* (tags, modelos pydantic de respuesta)
  - tests en core/tests/test_app_ipc.py o nuevo test_providers_api.py con httpx AsyncClient

Task 7: TS — providers.ts + settings.ts (schema, defaults, normalización, serialización) + tests
  - Sin UI todavía. activeCatalog() sigue leyendo solo `opencode`.

Task 8: Docs — README (tabla IPC: /providers; settings), core/README.md, worklog
```

### Pseudocode

```python
def get_key(provider: ProviderId) -> str:
    spec = PROVIDERS[provider]
    if spec.key_env is None:
        return ""                                   # local
    value = os.environ.get(spec.key_env, "").strip()
    if value:
        return value
    try:
        stored = keyring.get_password(KEYRING_SERVICE, provider)
    except keyring.errors.KeyringError:
        logger.warning("system keychain unavailable; %s only from %s", provider, spec.key_env)
        stored = None
    if stored:
        return stored
    raise NoKeyError(provider, f"{spec.label}: set {spec.key_env} or add the key in Settings → Providers")
```

### Integration Points

```yaml
SETTINGS: settings.ts ↔ config.py (models.providers, providers.<id>)
IPC: /providers* nuevas; backend.status detail cambia de texto (sigue mismo evento)
AGENT: agent.py → factory.build_model
DEPS: keyring (core)
```

---

## Validation Loop

```bash
cd core && uv lock && uv sync && uv run ruff check . && uv run mypy . && uv run pytest -q; cd ..
pnpm lint && pnpm typecheck && pnpm test
cd src-tauri && cargo clippy --all-targets -- -D warnings && cargo test; cd ..
```
Manual (Mac): `pnpm tauri dev` con `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` → el chat responde igual que
antes; `curl -s 127.0.0.1:$PORT/providers` muestra opencode `configured: true, keySource: "env"` y
ningún valor de clave.

## Final Checklist

- [ ] Comportamiento de opencode idéntico (tests existentes sin editar salvo resolver)
- [ ] settings.json antiguo funciona sin migración
- [ ] Ningún endpoint devuelve una clave; grep de logs en tests sin secretos
- [ ] Gates limpios (mismas excepciones preexistentes del PRP 001 en Mac)
- [ ] GR-007 + README + worklog

## Anti-Patterns to Avoid

- ❌ Renombrar/mover la sección `opencode` del settings (rompe datos guardados y catalogSync.ts)
- ❌ Leer `OPENAI_API_KEY` & co. sin prefijo
- ❌ Guardar claves en settings.json o en tauri-plugin-store
- ❌ Que Rust y Python escriban ambos en el llavero

## Notes

- Confianza: **8/10**. Riesgo principal: comportamiento de `keyring` con el python de uv en macOS
  (posible diálogo de Keychain) — mitigado por "env var gana" y degradación sin crash.
