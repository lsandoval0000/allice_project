/**
 * The bundled opencode-go model catalog.
 *
 * This module is the SINGLE TypeScript source of the model list. The model pickers, the
 * catalog-sync action and every later sub-plan read models from here — either the bundled
 * list below or the synced cache in the settings store, never a locally re-typed list.
 *
 * `GET https://opencode.ai/inference/go/v1/models` publishes bare ids only (`glm-5.3`, not
 * `opencode-go/glm-5.3`) and carries no endpoint metadata, so the bundled entries supply the
 * curated `endpointStyle` / `modality` hints used before a sync and as the offline fallback
 * afterwards. A synced catalog lives in `settings.opencode.catalog.models` and takes
 * precedence at read time via {@link activeCatalog}; it never replaces this list.
 */

/** How a model has to be called (route + wire protocol). */
export type EndpointStyle = "openai-completions" | "anthropic-messages" | "google";

/**
 * Whether the model accepts images.
 *
 * A curated hint for badges and for suggesting a sane vision model — the endpoint does not
 * publish capabilities, so this is advisory, never enforced.
 */
export type ModelModality = "text" | "vision";

/** One catalog entry. `id` is always the bare opencode-go model id. */
export interface ModelInfo {
  readonly id: string;
  readonly modality: ModelModality;
  readonly endpointStyle: EndpointStyle;
}

/** Endpoint the "Sync model catalog" action reads. */
export const MODELS_ENDPOINT = "https://opencode.ai/inference/go/v1/models";

/**
 * GR-002's request headers; mirrors `USER_AGENT` / `SESSION_HEADER` in
 * `core/allice_core/llm/opencode.py:62-63`.
 */
export const OPENCODE_USER_AGENT = "allice/1.0";
export const OPENCODE_SESSION_HEADER = "x-opencode-session";

let pageSession: string | null = null;

/**
 * One `x-opencode-session` id per page lifetime.
 *
 * The settings window is created once per app run and only hidden, so memoising here matches the
 * sidecar's process-lifetime `session_id()` for a one-shot catalog GET. `crypto.randomUUID()` is a
 * global in WebView2 and in the Node used by vitest, so no dependency is needed.
 */
export function opencodeSessionId(): string {
  pageSession ??= crypto.randomUUID();
  return pageSession;
}

/**
 * Offline seed: the 24 approved opencode-go models.
 *
 * Frozen and never written to. Sync results are stored in the settings document only, so an
 * empty or stale sync can never destroy the offline fallback.
 */
export const DEFAULT_CATALOG: readonly ModelInfo[] = Object.freeze([
  // Anthropic-style models are routed through `.../go/anthropic/v1/messages`, Google-style
  // through their native endpoint; everything else speaks OpenAI chat completions.
  { id: "gpt-6-luna", modality: "vision", endpointStyle: "openai-completions" },
  { id: "claude-haiku-5-5", modality: "vision", endpointStyle: "anthropic-messages" },
  { id: "gemini-4-argon-contributor", modality: "vision", endpointStyle: "google" },
  { id: "kimi-k3.1-pro", modality: "text", endpointStyle: "openai-completions" },
  { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
  { id: "glm-5.3-flash", modality: "text", endpointStyle: "openai-completions" },
  { id: "qwen3.8-max", modality: "text", endpointStyle: "openai-completions" },
  { id: "qwen3.8-flash", modality: "text", endpointStyle: "openai-completions" },
  { id: "minimax-m3.1-flash", modality: "text", endpointStyle: "openai-completions" },
  { id: "deepseek-v4-pro", modality: "text", endpointStyle: "openai-completions" },
  { id: "deepseek-v4.1-flash", modality: "text", endpointStyle: "openai-completions" },
  { id: "grok-4.7", modality: "vision", endpointStyle: "openai-completions" },
  { id: "mimo-v2.6-pro", modality: "text", endpointStyle: "openai-completions" },
  // Tagged `text`, not `vision`: the endpoint publishes no capabilities and no recorded request
  // has sent an image to this id. `modality` only drives a picker badge and a caption — nothing
  // routes or filters on it — so `vision` here would assert a capability we cannot verify.
  { id: "mimo-v2.6-flash", modality: "text", endpointStyle: "openai-completions" },
  { id: "mimo-v2.5", modality: "text", endpointStyle: "openai-completions" },
  { id: "mimo-v2.5-pro", modality: "text", endpointStyle: "openai-completions" },
  { id: "step-5-preview", modality: "text", endpointStyle: "openai-completions" },
  { id: "kimi-k2.7-code", modality: "text", endpointStyle: "openai-completions" },
  { id: "longcat-2.0", modality: "text", endpointStyle: "openai-completions" },
  { id: "muse-spark-1.3-contributor", modality: "text", endpointStyle: "openai-completions" },
  { id: "hy4-preview", modality: "text", endpointStyle: "openai-completions" },
  { id: "beam-free", modality: "text", endpointStyle: "openai-completions" },
  { id: "qwen3.7-plus", modality: "text", endpointStyle: "openai-completions" },
  { id: "minimax-m3", modality: "text", endpointStyle: "openai-completions" },
]);

const BUNDLED_BY_ID = new Map(DEFAULT_CATALOG.map((model) => [model.id, model]));

/** Looks a model up in the bundled list (used to enrich synced entries). */
export function bundledModelById(id: string): ModelInfo | undefined {
  return BUNDLED_BY_ID.get(id);
}

/**
 * The list the pickers must show.
 *
 * A non-empty synced cache wins; otherwise the bundled default is the answer. This is the
 * only place that precedence is decided, so every consumer agrees.
 */
export function activeCatalog(settings: {
  readonly opencode: { readonly catalog: { readonly models: readonly ModelInfo[] } };
}): readonly ModelInfo[] {
  const synced = settings.opencode.catalog.models;
  return synced.length > 0 ? synced : DEFAULT_CATALOG;
}

/** True when the pickers are showing a synced catalog rather than the offline seed. */
export function hasSyncedCatalog(settings: {
  readonly opencode: { readonly catalog: { readonly models: readonly ModelInfo[] } };
}): boolean {
  return settings.opencode.catalog.models.length > 0;
}
