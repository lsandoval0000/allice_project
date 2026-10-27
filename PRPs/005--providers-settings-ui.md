# PRP: UI de proveedores (pestaña Providers + selector proveedor/modelo)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** Completed (visual check and real keychain round trip = HUMAN checks)
> **Sub-plan:** GR-007. Serie: 002 → 003 → 004 → **005**
> **Layers touched:** [x] Frontend (TS) · [x] Rust shell (mínimo) · [ ] Python core

---

## Goal

Desde Settings el usuario puede, sin tocar archivos ni variables de entorno:
1. ver los 7 proveedores, activarlos, pegar una clave (que nunca se vuelve a mostrar), cambiar la
   URL base, **probar la conexión** y **sincronizar** su lista de modelos;
2. en la pestaña Models, elegir para chat / vision / utility **un proveedor y luego un modelo**.

## Why

- Cierra GR-007: sin UI, cambiar de proveedor exige editar `settings.json` a mano.
- Sustituye el aviso rojo actual ("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set") por un estado por
  proveedor accionable.

## What

### Success Criteria

- [ ] Nueva pestaña **Providers**: una tarjeta por proveedor con estado (Sin clave / Clave en entorno / Clave en llavero / Servidor local no accesible / OK), switch "Enabled", campo de clave **solo escritura** (cloud), Base URL (todos), botones "Probar conexión", "Sincronizar modelos", "Borrar clave".
- [ ] Guardar una clave hace `PUT /providers/{id}/key`, limpia el input y nunca guarda la clave en el store ni en memoria más allá de la petición.
- [ ] "Sincronizar modelos" llama a `GET /providers/{id}/models` y guarda el resultado en `providers.<id>.catalog` (un solo save); opencode sigue usando su sync actual (`catalogSync.ts`).
- [ ] Pestaña **Models**: por ranura, select de proveedor (solo activos/configurados + el actual) y select de modelo de ese proveedor; opción "Otro id…" para escribir un id a mano. Cambiar de proveedor elige un modelo por defecto razonable (primero del catálogo, o el anterior si existe).
- [ ] Ventana de chat: el aviso de cabecera refleja el proveedor de chat activo (`backend.status`), y el pie del mensaje muestra `proveedor:modelo`.
- [ ] Settings funciona con el sidecar caído (estado "sidecar no disponible", nada se rompe) — mismo contrato que `voiceApi.ts`.
- [ ] Tests vitest de la lógica (vistas de estado, opciones de select, flujo de guardado) y gates limpios.

---

## All Needed Context

### Documentation & References

```yaml
- file: src/pages/settings/voiceApi.ts
  why: Patrón exacto de cliente settings→sidecar (get_sidecar_port, fetch loopback, nunca lanza, fallo como dato)
- file: src/pages/settings/tabs/models.ts
  why: renderModelsTab, pickerOptions, modelField, chooseModel, persistCatalogChange — a extender
- file: src/pages/settings/tabs/catalogSync.ts
  why: Sync de opencode (tauri-plugin-http); se conserva tal cual para opencode
- file: src/pages/settings/tabs/voice.ts + voice.test.ts
  why: Pestaña más reciente: estructura, toasts, estados de carga, estilo de tests
- file: src/pages/settings/shell.ts
  why: Registro de pestañas (añadir "providers")
- file: src/pages/settings/keyStatus.ts
  why: Pill actual basado en el comando Rust key_status — pasar a datos de GET /providers
- file: src/pages/settings/session.ts, dom.ts (h(), toast, messageOf)
- file: src/shared/providers.ts, settings.ts   # del PRP 002
- file: src/pages/chat/   # aviso de cabecera y pie de modelo
- file: src-tauri/src/main.rs
  why: key_status / SUBSCRIPTION_KEY_ENV: deprecar o mantener solo para compat; decidir en Task 1
```

### Known Gotchas & Project Rules

```text
# CRITICAL: La clave nunca se escribe en tauri-plugin-store ni en settings.json, ni en logs/console.
#   <input type="password" autocomplete="off" spellcheck="false">; limpiar value tras el PUT
#   (éxito o error). Nunca pre-rellenar: el core no devuelve claves.
# CRITICAL: Transporte a 127.0.0.1 con fetch del navegador (como voiceApi.ts) — NO tauri-plugin-http
#   (su capability solo permite opencode.ai, y no debe ampliarse).
# CRITICAL: El puerto del sidecar cambia en cada reinicio: pedirlo con get_sidecar_port en cada
#   operación, no cachear URL.
# CRITICAL: Settings: un solo save por acción (como persistCatalogChange) para no dejar el
#   documento a medias.
# GOTCHA: Catálogos grandes (OpenRouter ~cientos): select con <optgroup> por prefijo
#   (anthropic/, google/…) o input con <datalist>; no renderizar miles de nodos sin necesidad.
# GOTCHA: Un modelo seleccionado que no está en el catálogo del proveedor se muestra igual con
#   "(not in the catalog)" — mismo patrón que pickerOptions.
# GOTCHA: Biome + tsc strict (noUnusedLocals, verbatimModuleSyntax: `import type`).
# GOTCHA: Tests en environment node; DOM con happy-dom por archivo (ver settings.ui.test.ts).
# RULE: Las comprobaciones visuales (aspecto de tarjetas) son HUMAN checks; documentarlas.
```

### Desired Structure

```text
src/pages/settings/
  providersApi.ts          # NUEVO: listProviders, setKey, deleteKey, testProvider, fetchModels (nunca lanzan)
  providersApi.test.ts
  tabs/providers.ts        # NUEVO: pestaña Providers
  tabs/providers.test.ts
  tabs/models.ts           # selector proveedor + modelo
  tabs/models.test.ts
  keyStatus.ts             # estado desde /providers (proveedor de chat)
  shell.ts                 # registrar pestaña
  settings.css             # tarjetas de proveedor (reusar tokens existentes)
src/pages/chat/            # pie "proveedor:modelo", aviso por proveedor
```

---

## Implementation Blueprint

### Tasks (in execution order)

```yaml
Task 1: providersApi.ts + tests (MIRROR voiceApi.ts: resultados como datos {available, ...})
  - Decidir key_status Rust: mantener (compat) pero dejar de usarlo en UI; anotar en Notes.
Task 2: tabs/providers.ts — tarjetas, estados, acciones; toasts como voice.ts + tests de vistas
Task 3: tabs/models.ts — select proveedor por ranura → select modelo (activeCatalog para opencode,
        providers.<id>.catalog para el resto) + "Otro id…" + tests de pickerOptions por proveedor
Task 4: keyStatus.ts + aviso de chat por proveedor (backend.status detail) + tests
Task 5: Pie de mensaje proveedor:modelo (reply.start.model del PRP 003) + test
Task 6: Docs (README: sección Providers con capturas como HUMAN check), worklog
```

### Pseudocode

```ts
// providersApi.ts
export async function setProviderKey(
  id: ProviderId,
  key: string,
): Promise<ApiResult<ProviderStatus>> {
  const base = await sidecarBase(); // invoke("get_sidecar_port") → null ⇒ unavailable
  if (!base) return { available: false, detail: "Allice core is not running yet" };
  try {
    const r = await fetch(`${base}/providers/${id}/key`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    return r.ok
      ? { available: true, value: await r.json() }
      : { available: false, detail: await errorDetail(r) };
  } catch (error) {
    return { available: false, detail: messageOf(error) }; // nunca incluye la clave
  }
}
```

---

## Validation Loop

```bash
pnpm lint && pnpm typecheck && pnpm test
cd src-tauri && cargo clippy --all-targets -- -D warnings && cargo test; cd ..
```
Manual (Mac y Windows):
1. Providers → OpenRouter: pegar clave → estado "Clave en llavero"; reiniciar Allice → sigue configurada.
2. Probar conexión con clave inválida → error legible sin la clave.
3. Sincronizar modelos → Models muestra la lista de OpenRouter.
4. Models → chat = OpenRouter / un modelo → mensaje en chat responde; pie `openrouter:<id>`.
5. Ollama apagado → tarjeta "no accesible"; encendido → sincroniza y responde.
6. Volver a opencode → todo como antes.

## Final Checklist

- [ ] Ninguna clave persistida fuera del llavero / visible tras guardar
- [ ] Settings usable con sidecar caído
- [ ] Gates + HUMAN checks documentados + worklog

## Anti-Patterns to Avoid

- ❌ Mostrar claves enmascaradas "sk-…abcd" (implica que el core devuelve parte del secreto)
- ❌ Ampliar la capability http de Tauri
- ❌ Duplicar la lista de proveedores fuera de src/shared/providers.ts

## Notes

- Ejecución: `key_status` (Rust) se mantiene por compatibilidad pero la UI ya no lo llama; el
  pill sigue al proveedor del chat vía `GET /providers` y se refresca con el evento
  `allice:providers-changed`.
- Tareas 4–5 del chat no requirieron código: el core ya publica `backend.status` por proveedor y
  `reply.start.model` como `proveedor:modelo` (PRPs 002/003).
- "Otro id…" es un botón que despliega un input (no una opción del select), para no mezclar
  valores centinela con ids reales.

- Confianza: **7/10** — el riesgo es de UX (catálogos grandes, estados intermedios), no técnico.
