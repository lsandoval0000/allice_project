/**
 * Sidecar client for the Memory tab: availability and counts, the fact and episode lists, search,
 * and the four mutations (edit, forget, reset, rebuild).
 *
 * Transport is the browser `fetch` against the loopback sidecar, exactly like the Voice tab
 * (`voiceApi.ts`) and the chat window (`src/shared/api.ts`): the origin allow-list in
 * `allice_core/app.py` admits the app's own documents, so no Tauri HTTP-plugin capability is
 * needed for `127.0.0.1`. Every mutation is a `POST` — the CORS method list admits only
 * `GET`/`POST`/`OPTIONS`, so a `DELETE` would be refused by the WebView before it left the app.
 *
 * Nothing here throws. Memory can be off, cold (the embedding model still loading), or
 * unopenable, and the tab still has to draw that state: a failure is reported as data —
 * `{ ok: false, available: false, detail: "…" }` — never as a rejected promise. Port discovery
 * and `fetch` are injectable so the unit tests never touch a socket.
 */

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** Prefix every memory route shares. */
export const MEMORY_PREFIX = "/memory";

/** One remembered fact, as `GET /memory/facts` reports it. */
export interface MemoryFact {
  readonly id: number;
  readonly text: string;
  /** Unix seconds (`time.time()`), as the database stores them. */
  readonly createdAt: number;
  readonly updatedAt: number;
  readonly lastUsedAt: number | null;
  readonly scope: string;
  readonly confidence: number;
  /** The `messages.id` rows the fact was learned from. */
  readonly sourceMsgIds: readonly number[];
}

/** One recorded session (an episode). */
export interface MemoryEpisode {
  readonly id: number;
  readonly startedAt: number;
  readonly endedAt: number | null;
  readonly summary: string | null;
  readonly messages: number;
}

/** `GET /memory/status`: availability, counts and the extraction scheduler's state. */
export interface MemoryStatus {
  readonly available: boolean;
  readonly enabled: boolean;
  readonly detail: string | null;
  readonly facts: number;
  readonly episodes: number;
  readonly messages: number;
  /** `true` once the embedding model is loaded (before that, retrieval returns nothing). */
  readonly embedded: boolean;
  readonly model: string;
  /** `false` when no utility model is configured, so nothing is extracted. */
  readonly extractor: boolean;
  readonly pendingExtractions: number;
  readonly droppedExtractions: number;
  readonly failedExtractions: number;
}

/** `GET /memory/search`: what matched, in either table. */
export interface MemorySearchResult {
  readonly available: boolean;
  readonly detail: string | null;
  readonly query: string;
  readonly facts: readonly MemoryFact[];
  readonly episodes: readonly MemoryEpisode[];
}

/** `GET /memory/facts`. */
export interface MemoryFactList {
  readonly available: boolean;
  readonly detail: string | null;
  readonly facts: readonly MemoryFact[];
}

/** `GET /memory/episodes`. */
export interface MemoryEpisodeList {
  readonly available: boolean;
  readonly detail: string | null;
  readonly episodes: readonly MemoryEpisode[];
}

/**
 * The result of a mutation.
 *
 * `available` distinguishes "memory is not running" (nothing to retry) from "the request was
 * refused" (the fact id is gone, the typed confirmation was missing) — the tab's copy differs.
 */
export interface MemoryActionResult {
  readonly ok: boolean;
  readonly available: boolean;
  readonly detail: string | null;
}

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface MemoryFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

/** The subset of `RequestInit` the client needs. */
export interface MemoryFetchInit {
  readonly method?: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly cache?: RequestCache;
  readonly body?: string;
}

export type MemoryFetchLike = (
  input: string,
  init?: MemoryFetchInit,
) => Promise<MemoryFetchResponse>;

export interface MemoryApiDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: MemoryFetchLike;
}

/** What the sidecar says when it cannot be reached at all. */
const OFFLINE_DETAIL = "the memory engine is not running yet";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textOf(value: unknown, fallback: string): string {
  return typeof value === "string" ? value : fallback;
}

function numberOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function optionalText(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

/** One fact; `null` when the payload could not be drawn. */
export function parseFact(value: unknown): MemoryFact | null {
  if (!isRecord(value)) {
    return null;
  }
  const id = value.id;
  const text = value.text;
  if (typeof id !== "number" || typeof text !== "string") {
    return null;
  }
  const sources = Array.isArray(value.sourceMsgIds)
    ? value.sourceMsgIds.filter((entry): entry is number => typeof entry === "number")
    : [];
  return {
    id,
    text,
    createdAt: numberOr(value.createdAt, 0),
    updatedAt: numberOr(value.updatedAt, 0),
    lastUsedAt: typeof value.lastUsedAt === "number" ? value.lastUsedAt : null,
    scope: textOf(value.scope, "user"),
    confidence: numberOr(value.confidence, 1),
    sourceMsgIds: sources,
  };
}

function parseFacts(value: unknown): MemoryFact[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const facts: MemoryFact[] = [];
  for (const entry of value) {
    const fact = parseFact(entry);
    if (fact !== null) {
      facts.push(fact);
    }
  }
  return facts;
}

/** One episode; `null` when the payload could not be drawn. */
export function parseEpisode(value: unknown): MemoryEpisode | null {
  if (!isRecord(value)) {
    return null;
  }
  const id = value.id;
  if (typeof id !== "number") {
    return null;
  }
  return {
    id,
    startedAt: numberOr(value.startedAt, 0),
    endedAt: typeof value.endedAt === "number" ? value.endedAt : null,
    summary: optionalText(value.summary),
    messages: numberOr(value.messages, 0),
  };
}

function parseEpisodes(value: unknown): MemoryEpisode[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const episodes: MemoryEpisode[] = [];
  for (const entry of value) {
    const episode = parseEpisode(entry);
    if (episode !== null) {
      episodes.push(episode);
    }
  }
  return episodes;
}

/** An empty status, used whenever the sidecar cannot answer. */
export function unavailableStatus(detail: string): MemoryStatus {
  return {
    available: false,
    enabled: false,
    detail,
    facts: 0,
    episodes: 0,
    messages: 0,
    embedded: false,
    model: "",
    extractor: false,
    pendingExtractions: 0,
    droppedExtractions: 0,
    failedExtractions: 0,
  };
}

/** Validates `GET /memory/status`; never throws. */
export function parseMemoryStatus(value: unknown): MemoryStatus {
  if (!isRecord(value)) {
    return unavailableStatus("the memory status response was not an object");
  }
  return {
    available: value.available === true,
    enabled: value.enabled === true,
    detail: optionalText(value.detail),
    facts: numberOr(value.facts, 0),
    episodes: numberOr(value.episodes, 0),
    messages: numberOr(value.messages, 0),
    embedded: value.embedded === true,
    model: textOf(value.model, ""),
    extractor: value.extractor === true,
    pendingExtractions: numberOr(value.pendingExtractions, 0),
    droppedExtractions: numberOr(value.droppedExtractions, 0),
    failedExtractions: numberOr(value.failedExtractions, 0),
  };
}

/** Validates `GET /memory/search`; never throws. */
export function parseMemorySearch(value: unknown): MemorySearchResult {
  if (!isRecord(value)) {
    return {
      available: false,
      detail: "the memory search response was not an object",
      query: "",
      facts: [],
      episodes: [],
    };
  }
  return {
    available: value.available === true,
    detail: optionalText(value.detail),
    query: textOf(value.query, ""),
    facts: parseFacts(value.facts),
    episodes: parseEpisodes(value.episodes),
  };
}

async function defaultDiscoverPort(): Promise<number | null> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const port = await invoke<number | null>(SIDECAR_PORT_COMMAND);
    return typeof port === "number" && Number.isInteger(port) && port > 0 ? port : null;
  } catch {
    return null;
  }
}

async function defaultFetch(input: string, init?: MemoryFetchInit): Promise<MemoryFetchResponse> {
  return await globalThis.fetch(input, init);
}

function url(path: string, port: number): string {
  return `http://127.0.0.1:${port}${path}`;
}

type Reply =
  | { readonly ok: true; readonly value: unknown }
  | { readonly ok: false; readonly detail: string; readonly available: boolean };

/** Read FastAPI's `{detail: …}` body, so a refused action says why. */
async function failureDetail(response: MemoryFetchResponse, path: string): Promise<string> {
  try {
    const payload: unknown = await response.json();
    if (isRecord(payload) && typeof payload.detail === "string" && payload.detail.length > 0) {
      return payload.detail;
    }
  } catch {
    // A body that is not JSON tells us nothing; fall through to the status line.
  }
  return `${path} answered HTTP ${response.status}`;
}

async function request(path: string, init: MemoryFetchInit, deps: MemoryApiDeps): Promise<Reply> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: OFFLINE_DETAIL, available: false };
  }
  try {
    const response = await fetchImpl(url(path, port), init);
    if (!response.ok) {
      return { ok: false, detail: await failureDetail(response, path), available: true };
    }
    return { ok: true, value: await response.json() };
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return { ok: false, detail: `the memory engine did not answer (${detail})`, available: false };
  }
}

async function getJson(path: string, deps: MemoryApiDeps): Promise<Reply> {
  return await request(path, { headers: { accept: "application/json" }, cache: "no-store" }, deps);
}

async function postJson(path: string, body: unknown, deps: MemoryApiDeps): Promise<Reply> {
  return await request(
    path,
    {
      method: "POST",
      headers: { accept: "application/json", "content-type": "application/json" },
      cache: "no-store",
      body: JSON.stringify(body),
    },
    deps,
  );
}

/** Loads the status; never rejects. */
export async function loadMemoryStatus(deps: MemoryApiDeps = {}): Promise<MemoryStatus> {
  const reply = await getJson(`${MEMORY_PREFIX}/status`, deps);
  if (!reply.ok) {
    return unavailableStatus(reply.detail);
  }
  return parseMemoryStatus(reply.value);
}

/** Loads the newest facts; never rejects. */
export async function loadFacts(deps: MemoryApiDeps = {}, limit = 100): Promise<MemoryFactList> {
  const reply = await getJson(`${MEMORY_PREFIX}/facts?limit=${limit}`, deps);
  if (!reply.ok) {
    return { available: false, detail: reply.detail, facts: [] };
  }
  const payload = isRecord(reply.value) ? reply.value : {};
  return {
    available: payload.available === true,
    detail: optionalText(payload.detail),
    facts: parseFacts(payload.facts),
  };
}

/** Loads the newest episodes; never rejects. */
export async function loadEpisodes(
  deps: MemoryApiDeps = {},
  limit = 50,
): Promise<MemoryEpisodeList> {
  const reply = await getJson(`${MEMORY_PREFIX}/episodes?limit=${limit}`, deps);
  if (!reply.ok) {
    return { available: false, detail: reply.detail, episodes: [] };
  }
  const payload = isRecord(reply.value) ? reply.value : {};
  return {
    available: payload.available === true,
    detail: optionalText(payload.detail),
    episodes: parseEpisodes(payload.episodes),
  };
}

/** Searches facts and episodes; never rejects. */
export async function searchMemory(
  query: string,
  deps: MemoryApiDeps = {},
): Promise<MemorySearchResult> {
  const reply = await getJson(`${MEMORY_PREFIX}/search?q=${encodeURIComponent(query)}`, deps);
  if (!reply.ok) {
    return { available: false, detail: reply.detail, query, facts: [], episodes: [] };
  }
  return parseMemorySearch(reply.value);
}

/** One mutation's outcome, from a `{available, …}` payload. */
function actionOutcome(reply: Reply): MemoryActionResult {
  if (!reply.ok) {
    return { ok: false, available: reply.available, detail: reply.detail };
  }
  if (!isRecord(reply.value) || reply.value.available !== true) {
    const detail = isRecord(reply.value) ? optionalText(reply.value.detail) : null;
    return { ok: false, available: false, detail: detail ?? "memory is not available" };
  }
  return { ok: true, available: true, detail: null };
}

/** Rewrites one fact; never rejects. */
export async function editFact(
  id: number,
  text: string,
  deps: MemoryApiDeps = {},
): Promise<MemoryActionResult> {
  return actionOutcome(await postJson(`${MEMORY_PREFIX}/facts/${id}`, { text }, deps));
}

/** Forgets one fact; never rejects. */
export async function forgetFact(
  id: number,
  deps: MemoryApiDeps = {},
): Promise<MemoryActionResult> {
  return actionOutcome(await postJson(`${MEMORY_PREFIX}/facts/${id}/forget`, {}, deps));
}

/**
 * Erases everything; never rejects.
 *
 * The typed confirmation is a parameter rather than a constant on purpose: this client cannot
 * forget anything unless the caller passes what the user actually typed, and the sidecar refuses
 * anything but `FORGET` anyway. Two gates, and neither one can be bypassed by a stray call.
 */
export async function resetMemory(
  confirmation: string,
  deps: MemoryApiDeps = {},
): Promise<MemoryActionResult> {
  return actionOutcome(await postJson(`${MEMORY_PREFIX}/reset`, { confirm: confirmation }, deps));
}

/** Re-embeds every fact; never rejects. */
export async function rebuildMemoryIndex(deps: MemoryApiDeps = {}): Promise<MemoryActionResult> {
  return actionOutcome(await postJson(`${MEMORY_PREFIX}/rebuild`, {}, deps));
}
