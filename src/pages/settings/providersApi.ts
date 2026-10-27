/**
 * Sidecar client for the Providers tab and the header key pill (GR-007).
 *
 * Same transport and contract as `voiceApi.ts`: browser `fetch` against the loopback sidecar,
 * the port asked for on every call (it changes on each restart), and failures reported as data —
 * `{ available: false, detail }` — never thrown, so Settings keeps working with the core down.
 *
 * A key only ever travels *to* the core, in the body of `PUT /providers/{id}/key`. No response
 * carries one back, nothing here logs a request body, and an error detail is built from the
 * status code or the core's own (already redacted) message — never from what was sent.
 */

import type { EndpointStyle, ModelInfo, ModelModality } from "../../shared/catalog";
import { isProviderId, type ProviderId } from "../../shared/providers";
import { messageOf } from "./dom";
import { discoverSidecarPort } from "./voiceApi";

/** Where a configured key comes from, as `GET /providers` reports it. */
export type KeySource = "env" | "keychain";

/** One provider as the core reports it (mirrors `ProviderStatusModel`). Never carries a key. */
export interface ProviderStatus {
  readonly id: ProviderId;
  readonly label: string;
  readonly kind: "cloud" | "local";
  readonly enabled: boolean;
  readonly needsKey: boolean;
  /** A key is available (or none is needed). */
  readonly configured: boolean;
  readonly keySource: KeySource | null;
  readonly baseUrl: string;
}

/** `GET /providers/{id}/models`, already shaped as catalog entries. */
export interface ProviderModels {
  readonly models: ModelInfo[];
  readonly fetchedAt: string;
}

/** `POST /providers/{id}/test`. */
export interface ProviderTest {
  readonly ok: boolean;
  readonly detail: string;
}

export type ApiResult<T> =
  | { readonly available: true; readonly value: T }
  | { readonly available: false; readonly detail: string };

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface ProvidersFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

export interface ProvidersFetchInit {
  readonly method?: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly body?: string;
  readonly cache?: RequestCache;
}

export type ProvidersFetchLike = (
  input: string,
  init?: ProvidersFetchInit,
) => Promise<ProvidersFetchResponse>;

export interface ProvidersApiDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: ProvidersFetchLike;
}

export const CORE_NOT_RUNNING = "Allice core is not running yet";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Validates one `GET /providers` entry; `null` when it is unusable. */
export function parseProviderStatus(value: unknown): ProviderStatus | null {
  if (!isRecord(value) || !isProviderId(value.id)) {
    return null;
  }
  const keySource =
    value.keySource === "env" || value.keySource === "keychain" ? value.keySource : null;
  return {
    id: value.id,
    label: typeof value.label === "string" ? value.label : value.id,
    kind: value.kind === "local" ? "local" : "cloud",
    enabled: value.enabled === true,
    needsKey: value.needsKey !== false,
    configured: value.configured === true,
    keySource,
    baseUrl: typeof value.baseUrl === "string" ? value.baseUrl : "",
  };
}

/** Validates `GET /providers`; malformed entries are dropped. */
export function parseProviderList(value: unknown): ProviderStatus[] {
  if (!isRecord(value) || !Array.isArray(value.providers)) {
    return [];
  }
  return value.providers
    .map(parseProviderStatus)
    .filter((status): status is ProviderStatus => status !== null);
}

/** The route a provider's models are called through; advisory in the UI, routed by the core. */
export function endpointStyleOf(provider: ProviderId): EndpointStyle {
  switch (provider) {
    case "anthropic":
      return "anthropic-messages";
    case "gemini":
      return "google";
    default:
      return "openai-completions";
  }
}

/** Validates `GET /providers/{id}/models`; blank and duplicate ids are dropped. */
export function parseProviderModels(provider: ProviderId, value: unknown): ProviderModels | null {
  if (!isRecord(value) || !Array.isArray(value.models)) {
    return null;
  }
  const style = endpointStyleOf(provider);
  const seen = new Set<string>();
  const models: ModelInfo[] = [];
  for (const entry of value.models) {
    if (!isRecord(entry) || typeof entry.id !== "string" || entry.id.trim().length === 0) {
      continue;
    }
    if (seen.has(entry.id)) {
      continue;
    }
    seen.add(entry.id);
    const modality: ModelModality = entry.modality === "vision" ? "vision" : "text";
    models.push({ id: entry.id, modality, endpointStyle: style });
  }
  const fetchedAt =
    typeof value.fetchedAt === "string" && !Number.isNaN(Date.parse(value.fetchedAt))
      ? value.fetchedAt
      : new Date().toISOString();
  return { models, fetchedAt };
}

async function defaultFetch(
  input: string,
  init?: ProvidersFetchInit,
): Promise<ProvidersFetchResponse> {
  return await globalThis.fetch(input, init);
}

/** The core's own error text (`{"detail": "..."}`), or the status code when there is none. */
async function errorDetail(response: ProvidersFetchResponse): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (isRecord(body) && typeof body.detail === "string" && body.detail.length > 0) {
      return body.detail;
    }
  } catch {
    // Not JSON: fall through to the status code.
  }
  return `the core answered HTTP ${response.status}`;
}

async function call(
  method: string,
  path: string,
  deps: ProvidersApiDeps,
  body?: unknown,
): Promise<ApiResult<unknown>> {
  const discover = deps.discoverPort ?? discoverSidecarPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { available: false, detail: CORE_NOT_RUNNING };
  }
  const headers: Record<string, string> = { accept: "application/json" };
  if (body !== undefined) {
    headers["content-type"] = "application/json";
  }
  let response: ProvidersFetchResponse;
  try {
    response = await fetchImpl(`http://127.0.0.1:${port}${path}`, {
      method,
      headers,
      cache: "no-store",
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch (error) {
    // A network error message describes the connection, never the request body.
    return { available: false, detail: `the core did not answer (${messageOf(error)})` };
  }
  if (!response.ok) {
    return { available: false, detail: await errorDetail(response) };
  }
  try {
    return { available: true, value: await response.json() };
  } catch {
    return { available: false, detail: "the core's answer was not understood" };
  }
}

function invalid(what: string): ApiResult<never> {
  return { available: false, detail: `the ${what} answer was not understood` };
}

/** `GET /providers`; never rejects. */
export async function listProviders(
  deps: ProvidersApiDeps = {},
): Promise<ApiResult<ProviderStatus[]>> {
  const result = await call("GET", "/providers", deps);
  return result.available ? { available: true, value: parseProviderList(result.value) } : result;
}

/** `PUT /providers/{id}/key`: stores `key` in the system keychain; never rejects. */
export async function setProviderKey(
  id: ProviderId,
  key: string,
  deps: ProvidersApiDeps = {},
): Promise<ApiResult<ProviderStatus>> {
  const result = await call("PUT", `/providers/${id}/key`, deps, { key });
  if (!result.available) {
    return result;
  }
  const status = parseProviderStatus(result.value);
  return status === null ? invalid("key") : { available: true, value: status };
}

/** `DELETE /providers/{id}/key`: removes the keychain entry (an env key stays); never rejects. */
export async function deleteProviderKey(
  id: ProviderId,
  deps: ProvidersApiDeps = {},
): Promise<ApiResult<ProviderStatus>> {
  const result = await call("DELETE", `/providers/${id}/key`, deps);
  if (!result.available) {
    return result;
  }
  const status = parseProviderStatus(result.value);
  return status === null ? invalid("key") : { available: true, value: status };
}

/** `POST /providers/{id}/test`; never rejects. */
export async function testProvider(
  id: ProviderId,
  deps: ProvidersApiDeps = {},
): Promise<ApiResult<ProviderTest>> {
  const result = await call("POST", `/providers/${id}/test`, deps);
  if (!result.available) {
    return result;
  }
  const value = result.value;
  if (!isRecord(value) || typeof value.ok !== "boolean") {
    return invalid("connection test");
  }
  return {
    available: true,
    value: { ok: value.ok, detail: typeof value.detail === "string" ? value.detail : "" },
  };
}

/** `GET /providers/{id}/models`; never rejects. */
export async function fetchProviderModels(
  id: ProviderId,
  deps: ProvidersApiDeps = {},
): Promise<ApiResult<ProviderModels>> {
  const result = await call("GET", `/providers/${id}/models`, deps);
  if (!result.available) {
    return result;
  }
  const models = parseProviderModels(id, result.value);
  return models === null ? invalid("model list") : { available: true, value: models };
}
