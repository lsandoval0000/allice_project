/**
 * Sidecar client for the confirmation window: the pending queue and the two decisions.
 *
 * Transport is the browser `fetch` against the loopback sidecar, exactly like the Memory tab
 * (`../settings/memoryApi.ts`) and the chat window (`src/shared/api.ts`): the origin allow-list in
 * `allice_core/app.py` admits the app's own documents, so no Tauri HTTP-plugin capability is
 * needed for `127.0.0.1`. Both routes are `GET`/`POST`, the only methods CORS admits.
 *
 * Nothing here throws. The window exists to answer one question and has to stay usable when the
 * answer cannot be delivered: control can be switched off, the sidecar can be shutting down, and a
 * click can race the timeout. Every failure is reported as data — `{ ok: false, detail: "…" }` —
 * never as a rejected promise. Port discovery and `fetch` are injectable so the tests never touch
 * a socket.
 *
 * One status code is *not* a failure: **409 means someone already answered this request** (the
 * second click of a double click, the other surface, or the timeout that concluded it). The page
 * re-polls on 409 instead of drawing an error, because the outcome it wanted — "this request is no
 * longer waiting for me" — is exactly what happened.
 */

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** Prefix every control route shares. */
export const CONTROL_PREFIX = "/control";

/** The verbs this page posts. Mirrors `ControlDecisionRequest` in `app.py`. */
export type DecisionVerb = "approve" | "deny";

/**
 * The state the sidecar records, as its reply reports it.
 *
 * Same vocabulary as the audit row and `permission.resolved`: the response never echoes the posted
 * verb, so the page can print what was actually recorded.
 */
export type RecordedDecision = "approved" | "denied";

/** One unanswered confirmation, as `GET /control/pending` reports it (and `permission.request`). */
export interface PendingRequest {
  readonly requestId: string;
  readonly taskId: string;
  readonly tool: string;
  readonly summary: string;
  /** The capabilities the gate evaluated for this action: what approval would grant. */
  readonly capabilities: readonly string[];
  /** Unix seconds at which the gate stops waiting and records `timeout`. */
  readonly expiresAt: number;
}

/** The queue, oldest first. `ok:false` carries the reason the sidecar could not answer. */
export interface PendingQueue {
  readonly ok: boolean;
  readonly available: boolean;
  readonly detail: string | null;
  readonly requests: readonly PendingRequest[];
}

/** The result of an answer. */
export interface DecisionOutcome {
  readonly ok: boolean;
  /** The sidecar answered 409: the request was already decided (or timed out) before this click. */
  readonly alreadyAnswered: boolean;
  /** What is recorded now; `null` when the sidecar did not tell us (409 has no decision body). */
  readonly decision: RecordedDecision | null;
  readonly detail: string | null;
}

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface ConfirmFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

/** The subset of `RequestInit` the client needs. */
export interface ConfirmFetchInit {
  readonly method?: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly cache?: RequestCache;
  readonly body?: string;
}

export type ConfirmFetchLike = (
  input: string,
  init?: ConfirmFetchInit,
) => Promise<ConfirmFetchResponse>;

export interface ConfirmApiDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: ConfirmFetchLike;
}

/** What the client says when the sidecar cannot be reached at all. */
const OFFLINE_DETAIL = "the Allice sidecar is not answering yet";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textOf(value: unknown, fallback: string): string {
  return typeof value === "string" ? value : fallback;
}

function numberOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

/** One pending request; `null` when the payload could not be drawn. */
export function parsePendingRequest(value: unknown): PendingRequest | null {
  if (!isRecord(value)) {
    return null;
  }
  const requestId = value.requestId;
  if (typeof requestId !== "string" || requestId.length === 0) {
    return null;
  }
  const capabilities = Array.isArray(value.capabilities)
    ? value.capabilities.filter((entry): entry is string => typeof entry === "string")
    : [];
  return {
    requestId,
    taskId: textOf(value.taskId, ""),
    tool: textOf(value.tool, ""),
    summary: textOf(value.summary, ""),
    capabilities,
    expiresAt: numberOr(value.expiresAt, 0),
  };
}

/** Validates `GET /control/pending`; never throws. */
export function parsePendingQueue(value: unknown): PendingQueue {
  if (!isRecord(value)) {
    return {
      ok: false,
      available: false,
      detail: "the pending-requests response was not an object",
      requests: [],
    };
  }
  const requests: PendingRequest[] = [];
  if (Array.isArray(value.requests)) {
    for (const entry of value.requests) {
      const request = parsePendingRequest(entry);
      if (request !== null) {
        requests.push(request);
      }
    }
  }
  return {
    ok: true,
    available: value.available === true,
    detail: typeof value.detail === "string" ? value.detail : null,
    requests,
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

async function defaultFetch(input: string, init?: ConfirmFetchInit): Promise<ConfirmFetchResponse> {
  return await globalThis.fetch(input, init);
}

function url(path: string, port: number): string {
  return `http://127.0.0.1:${port}${path}`;
}

type Reply =
  | { readonly ok: true; readonly value: unknown }
  | {
      readonly ok: false;
      readonly detail: string;
      /** `null` when no HTTP answer arrived at all (no port, refused socket, timeout). */
      readonly status: number | null;
      readonly available: boolean;
    };

/** Read FastAPI's `{detail: …}` body, so a refused answer says why. */
async function failureDetail(response: ConfirmFetchResponse, path: string): Promise<string> {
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

async function request(path: string, init: ConfirmFetchInit, deps: ConfirmApiDeps): Promise<Reply> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: OFFLINE_DETAIL, status: null, available: false };
  }
  try {
    const response = await fetchImpl(url(path, port), init);
    if (!response.ok) {
      return {
        ok: false,
        detail: await failureDetail(response, path),
        status: response.status,
        available: true,
      };
    }
    return { ok: true, value: await response.json() };
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return {
      ok: false,
      detail: `the Allice sidecar did not answer (${detail})`,
      status: null,
      available: false,
    };
  }
}

async function getJson(path: string, deps: ConfirmApiDeps): Promise<Reply> {
  return await request(path, { headers: { accept: "application/json" }, cache: "no-store" }, deps);
}

async function postJson(path: string, body: unknown, deps: ConfirmApiDeps): Promise<Reply> {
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

/** Loads the queue; never rejects. */
export async function loadPending(deps: ConfirmApiDeps = {}): Promise<PendingQueue> {
  const reply = await getJson(`${CONTROL_PREFIX}/pending`, deps);
  if (!reply.ok) {
    return { ok: false, available: false, detail: reply.detail, requests: [] };
  }
  return parsePendingQueue(reply.value);
}

/** Answers one request; never rejects. A 409 is reported as an accepted, already-answered reply. */
export async function decideRequest(
  requestId: string,
  decision: DecisionVerb,
  deps: ConfirmApiDeps = {},
): Promise<DecisionOutcome> {
  const reply = await postJson(
    `${CONTROL_PREFIX}/requests/${encodeURIComponent(requestId)}`,
    { decision },
    deps,
  );
  if (!reply.ok) {
    if (reply.status === 409) {
      return { ok: true, alreadyAnswered: true, decision: null, detail: reply.detail };
    }
    return { ok: false, alreadyAnswered: false, decision: null, detail: reply.detail };
  }
  const recorded = isRecord(reply.value) ? reply.value.decision : null;
  return {
    ok: true,
    alreadyAnswered: false,
    decision: recorded === "approved" || recorded === "denied" ? recorded : null,
    detail: null,
  };
}
