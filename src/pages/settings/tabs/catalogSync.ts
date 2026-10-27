/**
 * "Sync model catalog" — fills `settings.opencode.catalog` from the live opencode-go endpoint.
 *
 * Transport: `tauri-plugin-http`, never the browser `fetch`. A WebView request to
 * `https://opencode.ai/...` is subject to CORS and fails; the plugin performs the request in
 * Rust, so the capability file scopes exactly that origin instead.
 *
 * Failure is non-destructive. The response is mapped and validated in memory first, then the
 * whole `opencode` section is written in a single save. A failed fetch, a malformed payload or
 * a failed save therefore leaves both the previous catalog and the bundled default untouched.
 */

import {
  bundledModelById,
  type EndpointStyle,
  type ModelInfo,
  type ModelModality,
  OPENCODE_SESSION_HEADER,
  OPENCODE_USER_AGENT,
  opencodeSessionId,
} from "../../../shared/catalog";
import type { CatalogCache, Settings } from "../../../shared/settings";
import { messageOf } from "../dom";
import type { SettingsSession } from "../session";

/** Source of truth for the catalog sync (GR-002). */
export const MODELS_ENDPOINT = "https://opencode.ai/inference/go/v1/models";

/** Connect timeout for the sync request, in milliseconds. */
const SYNC_CONNECT_TIMEOUT_MS = 15_000;

/** The subset of `Response` the sync needs, so tests can supply a stub. */
export interface FetchResponse {
  readonly ok: boolean;
  readonly status: number;
  text(): Promise<string>;
}

/** The subset of `RequestInit` (plus the plugin's client options) the sync needs. */
export interface FetchInit {
  readonly headers?: Readonly<Record<string, string>>;
  readonly connectTimeout?: number;
}

export type FetchLike = (input: string, init?: FetchInit) => Promise<FetchResponse>;

/**
 * The headers the sync request carries.
 *
 * GR-002 conformance, mirroring `_headers` in `core/allice_core/llm/opencode.py:107-108` — it is
 * not a fix: the endpoint answered 200 without them on 2026-10-23/24, so nothing about the catalog
 * result depends on this. `tauri-plugin-http` only injects its own `User-Agent` when the caller
 * did not set one, so ours survives the Rust-side request.
 */
export function syncHeaders(session: string = opencodeSessionId()): Record<string, string> {
  return {
    accept: "application/json",
    "User-Agent": OPENCODE_USER_AGENT,
    [OPENCODE_SESSION_HEADER]: session,
  };
}

/** Anything the user can act on: surfaced verbatim in the error toast. */
export class CatalogSyncError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CatalogSyncError";
  }
}

export interface CatalogMapping {
  readonly models: ModelInfo[];
  /** Non-fatal problems (skipped entries, defaults applied) worth logging. */
  readonly warnings: string[];
}

const ENDPOINT_STYLE_KEYS = [
  "endpointStyle",
  "endpoint_style",
  "endpoint",
  "apiStyle",
  "api_style",
  "protocol",
  "route",
] as const;

const MODALITY_KEYS = [
  "modality",
  "modalities",
  "inputModalities",
  "input_modalities",
  "capabilities",
] as const;

/** Strips a vendor prefix if a future payload ever ships one (`opencode-go/glm-5.3`). */
export function bareModelId(id: string): string {
  return id.trim().replace(/^(?:opencode-go|opencode)\//i, "");
}

/** Maps free-form endpoint metadata onto the three styles Allice knows how to call. */
export function endpointStyleFrom(value: unknown): EndpointStyle | null {
  if (Array.isArray(value)) {
    for (const candidate of value) {
      const style = endpointStyleFrom(candidate);
      if (style !== null) {
        return style;
      }
    }
    return null;
  }
  if (typeof value !== "string") {
    return null;
  }
  const text = value.toLowerCase();
  if (text.includes("anthropic") || text.includes("messages")) {
    return "anthropic-messages";
  }
  if (text.includes("google") || text.includes("gemini") || text.includes("generative")) {
    return "google";
  }
  if (text.includes("openai") || text.includes("completion") || text.includes("chat")) {
    return "openai-completions";
  }
  return null;
}

function modalityFrom(value: unknown): ModelModality | null {
  if (typeof value !== "string" && !Array.isArray(value)) {
    return null;
  }
  const text = (Array.isArray(value) ? value.join(" ") : value).toLowerCase();
  if (text.includes("vision") || text.includes("image")) {
    return "vision";
  }
  return null;
}

function entryModality(entry: Record<string, unknown>, id: string): ModelModality {
  for (const key of MODALITY_KEYS) {
    if (key in entry) {
      const modality = modalityFrom(entry[key]);
      if (modality !== null) {
        return modality;
      }
    }
  }
  // The endpoint publishes no capabilities; keep the curated hint when the id is bundled.
  return bundledModelById(id)?.modality ?? "text";
}

function entryEndpointStyle(entry: Record<string, unknown>, id: string): EndpointStyle | null {
  for (const key of ENDPOINT_STYLE_KEYS) {
    if (key in entry) {
      const style = endpointStyleFrom(entry[key]);
      if (style !== null) {
        return style;
      }
    }
  }
  return bundledModelById(id)?.endpointStyle ?? null;
}

function entriesOf(payload: unknown): unknown[] {
  if (Array.isArray(payload)) {
    return payload;
  }
  if (typeof payload === "object" && payload !== null) {
    const record = payload as Record<string, unknown>;
    if (Array.isArray(record.data)) {
      return record.data;
    }
    if (Array.isArray(record.models)) {
      return record.models;
    }
  }
  throw new CatalogSyncError("the model endpoint returned an unexpected payload (no model list)");
}

/**
 * Maps `{object:"list", data:[...]}` onto {@link ModelInfo}s.
 *
 * Ids are kept bare, duplicates are dropped (first wins) and entries without a usable id are
 * skipped. A model without endpoint metadata defaults to `openai-completions` and is reported
 * through `warnings` rather than failing the sync.
 */
export function mapModelsPayload(payload: unknown): CatalogMapping {
  const entries = entriesOf(payload);
  const warnings: string[] = [];
  const models: ModelInfo[] = [];
  const seen = new Set<string>();
  let skipped = 0;
  let styleFallbacks = 0;

  for (const entry of entries) {
    const record: Record<string, unknown> =
      typeof entry === "string"
        ? { id: entry }
        : typeof entry === "object" && entry !== null
          ? (entry as Record<string, unknown>)
          : {};
    const rawId = typeof record.id === "string" ? record.id : record.name;
    if (typeof rawId !== "string" || rawId.trim().length === 0) {
      skipped += 1;
      continue;
    }
    const id = bareModelId(rawId);
    if (id.length === 0) {
      skipped += 1;
      continue;
    }
    if (seen.has(id)) {
      skipped += 1;
      continue;
    }
    seen.add(id);

    let endpointStyle = entryEndpointStyle(record, id);
    if (endpointStyle === null) {
      endpointStyle = "openai-completions";
      styleFallbacks += 1;
    }
    models.push({ id, modality: entryModality(record, id), endpointStyle });
  }

  if (skipped > 0) {
    warnings.push(
      `${skipped} of ${entries.length} endpoint entries were skipped (missing or duplicate id).`,
    );
  }
  if (styleFallbacks > 0) {
    warnings.push(
      `${styleFallbacks} of ${entries.length} models had no endpoint-style metadata; defaulted to openai-completions.`,
    );
  }
  if (models.length === 0) {
    throw new CatalogSyncError("the model endpoint returned no usable models");
  }
  for (const warning of warnings) {
    console.warn(`[allice] catalog sync: ${warning}`);
  }
  return { models, warnings };
}

/** Fetches and maps the live catalog. Throws {@link CatalogSyncError} with a readable reason. */
export async function fetchLiveCatalog(fetchImpl?: FetchLike): Promise<CatalogMapping> {
  const fetchModels: FetchLike =
    fetchImpl ?? ((await import("@tauri-apps/plugin-http")).fetch as unknown as FetchLike);

  let response: FetchResponse;
  try {
    response = await fetchModels(MODELS_ENDPOINT, {
      headers: syncHeaders(),
      connectTimeout: SYNC_CONNECT_TIMEOUT_MS,
    });
  } catch (error) {
    throw new CatalogSyncError(`Could not reach the model endpoint (${messageOf(error)}).`);
  }

  if (!response.ok) {
    throw new CatalogSyncError(`The model endpoint responded with HTTP ${response.status}.`);
  }

  let payload: unknown;
  try {
    payload = JSON.parse(await response.text());
  } catch (error) {
    throw new CatalogSyncError(`The model endpoint returned malformed JSON (${messageOf(error)}).`);
  }
  return mapModelsPayload(payload);
}

export type SyncOutcome =
  | { readonly status: "synced"; readonly modelCount: number; readonly syncedAt: string }
  | { readonly status: "failed"; readonly message: string };

export interface SyncDeps {
  readonly fetch?: FetchLike;
  /** Injected clock, so the auto-sync window is testable. */
  readonly now?: () => Date;
}

/**
 * Syncs and persists.
 *
 * The new cache object is complete before anything is written, and the session only publishes
 * it after the save resolves — that is the atomicity the pickers rely on.
 */
export async function syncCatalog(
  session: SettingsSession,
  deps: SyncDeps = {},
): Promise<SyncOutcome> {
  if (!session.writable) {
    return { status: "failed", message: "Settings are read-only; the catalog was not saved." };
  }

  let mapping: CatalogMapping;
  try {
    mapping = await fetchLiveCatalog(deps.fetch);
  } catch (error) {
    return { status: "failed", message: messageOf(error) };
  }

  const now = (deps.now ?? (() => new Date()))();
  const previous = session.settings.opencode;
  const catalog: CatalogCache = {
    ...previous.catalog,
    models: mapping.models,
    syncedAt: now.toISOString(),
  };
  const next: Settings = { ...session.settings, opencode: { ...previous, catalog } };

  try {
    await session.persist(next);
  } catch (error) {
    return { status: "failed", message: `The catalog could not be saved (${messageOf(error)}).` };
  }

  return { status: "synced", modelCount: mapping.models.length, syncedAt: catalog.syncedAt ?? "" };
}

/**
 * Whether a sync is due: enabled, and either never synced or older than the configured
 * interval.
 */
export function shouldAutoSync(catalog: CatalogCache, now: Date): boolean {
  if (!catalog.autoSync) {
    return false;
  }
  if (catalog.models.length === 0 || catalog.syncedAt === null) {
    return true;
  }
  const syncedAt = Date.parse(catalog.syncedAt);
  if (Number.isNaN(syncedAt)) {
    return true;
  }
  const intervalMs = Math.max(1, catalog.autoSyncIntervalHours) * 3_600_000;
  return now.getTime() - syncedAt >= intervalMs;
}

/** Runs a sync when {@link shouldAutoSync} says it is due; `null` when nothing happened. */
export async function autoSyncIfDue(
  session: SettingsSession,
  deps: SyncDeps = {},
): Promise<SyncOutcome | null> {
  const now = (deps.now ?? (() => new Date()))();
  if (!shouldAutoSync(session.settings.opencode.catalog, now)) {
    return null;
  }
  return await syncCatalog(session, { ...deps, now: () => now });
}
