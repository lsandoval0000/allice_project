/**
 * Transport for the Python sidecar (`allice-core`).
 *
 * The sidecar binds an ephemeral loopback port, so "the backend" is a three-step handshake:
 * ask Rust for the port (`get_sidecar_port`), prove the process answers (`GET /health`) and
 * only then open the one long-lived event stream (`GET /events`, server-sent events).
 *
 * Reconnection is owned here rather than by `EventSource` because the port changes when the
 * supervisor restarts the sidecar: every retry repeats the whole handshake, with capped
 * exponential backoff and jitter so a dead sidecar is not hammered. Nothing about the retry
 * loop depends on wall-clock timers that tests cannot control — `sleep` and `random` are
 * injectable.
 *
 * Everything the backend produces is an event on that stream; commands are plain REST
 * (`POST /chat`, and the computer-control channel's `GET /control/status` / `POST /control/tasks`,
 * which the chat composer uses). The event shapes mirror `core/allice_core/ipc/events.py`.
 */

/** Connection state shown by the chat window's status chip. */
export type BackendState = "idle" | "connecting" | "connected" | "reconnecting" | "error";

/** Snapshot of the transport state, handed to the UI on every change. */
export interface BackendStatus {
  readonly state: BackendState;
  /** Port of the sidecar currently being talked to; `null` while disconnected. */
  readonly port: number | null;
  /** Human-readable reason for the current state (`null` when there is nothing to say). */
  readonly detail: string | null;
}

export interface ReplyStart {
  readonly turnId: string;
  /** Bare catalog id that actually answered, shown in the message footer. */
  readonly model: string;
}

export interface ReplyDelta {
  readonly turnId: string;
  readonly text: string;
}

export interface ReplyDone {
  readonly turnId: string;
}

export interface ReplyMood {
  readonly turnId: string;
  readonly mood: string;
  /** 0…1 strength reported by the backend. */
  readonly intensity: number;
}

export interface ReplyError {
  readonly turnId: string;
  readonly detail: string;
}

/**
 * Played audio amplitude, published at ~20 Hz while a reply is spoken.
 *
 * `value` is the linear RMS of the 50 ms block that just left the device (0…1) and `t` counts the
 * seconds of audio played since `tts.start`, so a lip-sync consumer needs no clock of its own.
 */
export interface TtsRms {
  readonly turnId: string;
  readonly value: number;
  readonly t: number;
}

/** Playback drained normally or ended early (barge-in, synthesis failure). */
export interface TtsEnd {
  readonly turnId: string;
  /** Present only when the turn ended abnormally; a plain "done" leaves it out. */
  readonly detail?: string;
}

/** Process-level status published by the sidecar (and replayed on connect). */
export interface BackendStatusEvent {
  /** `loading` while a background model warms up (the voice pipeline at boot). */
  readonly state: "loading" | "ready" | "error";
  readonly detail: string;
}

/** A control task began (SP-6); `text` is the request in the user's own words. */
export interface TaskStarted {
  readonly taskId: string;
  readonly text: string;
}

/** How one step of a control task ended. Mirrors `TaskStepStatus` in `ipc/events.py`. */
export type TaskStepStatus = "ok" | "denied" | "timeout" | "aborted" | "error" | "unavailable";

/**
 * One step of a control task — the row the task panel appends.
 *
 * `target` is the panel-safe line the backend produced (`redact.task_summary`), never a tool's raw
 * arguments; `detail` explains a step whose `status` is not `ok`.
 */
export interface TaskStep {
  readonly taskId: string;
  /** 1-based position of the step within its task. */
  readonly index: number;
  readonly tool: string;
  readonly target: string;
  readonly status: TaskStepStatus;
  readonly detail?: string;
}

/** The task ended. `ok` is false when it stopped short of the goal, not when it crashed. */
export interface TaskDone {
  readonly taskId: string;
  readonly ok: boolean;
  readonly steps: number;
}

/** The task ended without a result, and why. */
export interface TaskError {
  readonly taskId: string;
  readonly detail: string;
}

/** How a permission request ended; `timeout` is a deny and `cancelled` is the shutdown path. */
export type PermissionDecision = "approved" | "denied" | "timeout" | "cancelled";

/**
 * A control action is waiting for the person's answer.
 *
 * `summary` is the panel-safe line from `redact.task_summary`; the raw arguments are deliberately
 * not on the wire. The answer itself travels over HTTP (`POST /control/requests/{id}`), not over
 * this stream: the bus is fan-out with no reply channel, so a consumer that tried to answer here
 * would be talking into a room with no ears.
 */
export interface PermissionRequest {
  readonly requestId: string;
  readonly taskId: string;
  readonly tool: string;
  readonly summary: string;
  readonly capabilities: readonly string[];
  /** Wall-clock expiry of the request, in seconds since the epoch. */
  readonly expiresAt: number;
}

/** That request is over: answered, timed out, or cancelled. */
export interface PermissionResolved {
  readonly requestId: string;
  readonly taskId: string;
  readonly decision: PermissionDecision;
}

/**
 * A candidate skill is waiting for the person's review (SP-7 node 4.2).
 *
 * Keyed by `proposalId`, never by a chat turn's `turnId`: a proposal comes from a task that already
 * finished, so it is decoded above the `turnId` guard, with the control channel. The dry run's
 * verdict is deliberately **not** here — it is a sentence, and the card reads it from
 * `GET /skills/proposals` on the same id, which is also how a card drawn after a restart learns the
 * proposal's current status. The answer travels over HTTP (`POST /skills/proposals/{id}`): the bus
 * is fan-out with no reply channel.
 */
export interface SkillProposalEvent {
  readonly proposalId: string;
  readonly name: string;
  readonly description: string;
  /** The closed-nine capabilities the proposal declares, sorted by the sidecar. */
  readonly capabilities: readonly string[];
  /** Unified diff of the files an accept would create; already bounded by the sidecar. */
  readonly diff: string;
  /** One readable line per lint finding, empty when clean. */
  readonly lint: readonly string[];
}

/** Every event on `/events`, keyed by its name. */
export interface ChatEventPayloads {
  "reply.start": ReplyStart;
  "reply.delta": ReplyDelta;
  "reply.done": ReplyDone;
  "reply.mood": ReplyMood;
  "reply.error": ReplyError;
  "backend.status": BackendStatusEvent;
  "tts.rms": TtsRms;
  "tts.end": TtsEnd;
  "task.started": TaskStarted;
  "task.step": TaskStep;
  "task.done": TaskDone;
  "task.error": TaskError;
  "permission.request": PermissionRequest;
  "permission.resolved": PermissionResolved;
  "skill.proposal": SkillProposalEvent;
}

export type ChatEventName = keyof ChatEventPayloads;

/** Names in wire order; used to validate frames before they reach a handler. */
export const CHAT_EVENT_NAMES: readonly ChatEventName[] = [
  "reply.start",
  "reply.delta",
  "reply.done",
  "reply.mood",
  "reply.error",
  "backend.status",
  // Appended for the avatar overlay (SP-4 node 1.1); existing entries keep their order.
  "tts.rms",
  "tts.end",
  // Appended for the computer-control channel (SP-6 node 2.4). These carry `taskId`/`requestId`
  // and are decoded by their own branches, above the chat wire's `turnId` guard.
  "task.started",
  "task.step",
  "task.done",
  "task.error",
  "permission.request",
  "permission.resolved",
  // Appended for the skill-proposal review card (SP-7 node 4.2) — the sub-plan's only new name.
  // It carries `proposalId` and is decoded in the control branch above the `turnId` guard.
  "skill.proposal",
];

const EVENT_NAME_SET: ReadonlySet<string> = new Set<string>(CHAT_EVENT_NAMES);

/** One prior turn, as `POST /chat` expects it. */
export interface ChatHistoryEntry {
  readonly role: "user" | "assistant";
  readonly content: string;
}

/** `POST /chat` answer: the id every event of this turn carries. */
export interface ChatTurnAccepted {
  readonly turnId: string;
}

/**
 * Status pushed by the Rust supervisor (`allice://sidecar-state`).
 *
 * The transport acts on it (retry now, give up) **and** forwards it verbatim through
 * {@link BackendClient.onSupervisor}, because a surface that owns a control task needs the raw
 * port to tell a restarted sidecar from a reconnect on the same one (SP-8 1.2).
 */
export interface SupervisorStatus {
  readonly state: "starting" | "connected" | "reconnecting" | "error" | "stopped";
  readonly port: number | null;
  /** Consecutive restart attempts, reset to 0 by every successful start — not a counter. */
  readonly restarts: number;
  readonly detail: string;
}

/** Tauri event name emitted by `src-tauri/src/sidecar.rs`. */
export const SUPERVISOR_EVENT = "allice://sidecar-state";

/** First retry delay (the ceiling for attempt 0). */
export const BACKOFF_BASE_MS = 250;
/** Delays never exceed this, so a long outage still retries every few seconds. */
export const BACKOFF_CAP_MS = 5_000;

export interface BackendClient {
  /**
   * Starts connecting and resolves once the first attempt has settled — successfully or not.
   * After that, reconnection continues in the background until [`BackendClient.disconnect`].
   */
  connect(): Promise<void>;
  /** Stops the stream and any pending retry. */
  disconnect(): void;
  /** Current transport state. */
  status(): BackendStatus;
  /** Subscribes to one backend event; returns the unsubscribe function. */
  on<E extends ChatEventName>(
    event: E,
    handler: (payload: ChatEventPayloads[E]) => void,
  ): () => void;
  /** Subscribes to transport state changes; returns the unsubscribe function. */
  onStatus(handler: (status: BackendStatus) => void): () => void;
  /**
   * Subscribes to the Rust supervisor's state, **unfiltered**; returns the unsubscribe function.
   *
   * This is the raw channel the transport itself consumes: the client still decides when to retry
   * or give up, and the handler sees every status exactly as the supervisor published it. It
   * carries no event name and adds nothing to the SSE allow-list — a consumer derives "the sidecar
   * was replaced" from it (SP-8 1.2), it is not told.
   */
  onSupervisor(handler: (status: SupervisorStatus) => void): () => void;
  /** Sends one turn. Rejects when the sidecar is unreachable or refuses the turn. */
  postChat(message: string, history: readonly ChatHistoryEntry[]): Promise<ChatTurnAccepted>;
}

export interface BackendClientOptions {
  /** Rust command that reports the sidecar port (`null` while it is starting). */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: (input: string, init?: RequestInit) => Promise<Response>;
  /** Injectable timer so tests never wait on a real clock. */
  readonly sleep?: (delayMs: number) => Promise<void>;
  /** Injectable entropy for the backoff jitter. */
  readonly random?: () => number;
  /** Listens to the supervisor's state events; resolves to an unsubscribe. */
  readonly watchSupervisor?: (handler: (status: SupervisorStatus) => void) => Promise<() => void>;
}

/**
 * Equal-jitter exponential backoff.
 *
 * The ceiling doubles per attempt (capped at {@link BACKOFF_CAP_MS}) and the returned delay is
 * a random point in the upper half of `[0, ceiling]`: enough spread to desynchronise clients,
 * never a zero-delay busy loop.
 */
export function backoffDelay(attempt: number, random: () => number): number {
  const step = Number.isFinite(attempt) ? Math.max(0, Math.floor(attempt)) : 0;
  const ceiling = Math.min(BACKOFF_CAP_MS, BACKOFF_BASE_MS * 2 ** Math.min(step, 16));
  const floor = Math.round(ceiling / 2);
  return floor + Math.round(clamp01(random()) * (ceiling - floor));
}

/** One server-sent event, after the framing has been removed. */
export interface SseFrame {
  readonly event: string;
  readonly data: string;
}

/**
 * Builds an incremental SSE frame parser.
 *
 * Returns a `feed` function: TCP chunks split frames at arbitrary byte offsets, so the parser
 * owns the buffer. Comment frames (`: keep-alive`) and frames without `data:` are dropped; a
 * frame with several `data:` lines is joined with `\n`, as the SSE spec requires.
 */
export function createSseParser(onFrame: (frame: SseFrame) => void): (chunk: string) => void {
  let buffer = "";

  return (chunk: string): void => {
    buffer += chunk;
    // Normalise CRLF across chunk boundaries by rewriting the whole buffer each time.
    buffer = buffer.replace(/\r\n/g, "\n");

    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const raw = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const frame = parseFrame(raw);
      if (frame !== null) {
        onFrame(frame);
      }
      boundary = buffer.indexOf("\n\n");
    }
  };
}

function parseFrame(raw: string): SseFrame | null {
  let event = "message";
  const data: string[] = [];

  for (const line of raw.split("\n")) {
    if (line.length === 0 || line.startsWith(":")) {
      continue;
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }
    if (field === "event") {
      event = value;
    } else if (field === "data") {
      data.push(value);
    }
  }

  // No `data:` means nothing to dispatch (keep-alives, unknown fields).
  return data.length === 0 ? null : { event, data: data.join("\n") };
}

/**
 * Creates an isolated client. The app uses the module-level {@link backendClient}; tests build
 * a client with injected dependencies so no socket or timer is ever real.
 */
export function createBackendClient(options: BackendClientOptions = {}): BackendClient {
  const discoverPort = options.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const sleep =
    options.sleep ??
    ((delayMs) => new Promise<void>((resolve) => globalThis.setTimeout(resolve, delayMs)));
  const random = options.random ?? Math.random;
  const watchSupervisor = options.watchSupervisor ?? defaultWatchSupervisor;

  let state: BackendState = "idle";
  let detail: string | null = null;
  let port: number | null = null;
  let running = false;
  let attempts = 0;
  let connectedBefore = false;
  let controller: AbortController | null = null;
  let unsubscribeSupervisor: (() => void) | null = null;
  let firstAttempt: Promise<void> | null = null;
  let resolveFirst: (() => void) | null = null;
  let wakeRetry: (() => void) | null = null;

  const handlers = new Map<
    ChatEventName,
    Set<(payload: ChatEventPayloads[ChatEventName]) => void>
  >();
  const statusHandlers = new Set<(status: BackendStatus) => void>();
  const supervisorHandlers = new Set<(status: SupervisorStatus) => void>();

  function sortie(): BackendStatus {
    return { state, port, detail };
  }

  function setState(next: BackendState, nextDetail: string | null): void {
    state = next;
    detail = nextDetail;
    const snapshot = sortie();
    for (const handler of [...statusHandlers]) {
      try {
        handler(snapshot);
      } catch (error) {
        // A broken UI listener must never stop the reconnect loop.
        console.error("[allice] backend status listener failed", error);
      }
    }
  }

  function settleFirst(): void {
    const resolve = resolveFirst;
    resolveFirst = null;
    resolve?.();
  }

  function dispatchFrame(frame: SseFrame): void {
    if (!EVENT_NAME_SET.has(frame.event)) {
      return;
    }
    const name = frame.event as ChatEventName;
    const payload = decodePayload(name, parseJson(frame.data));
    if (payload === null) {
      return;
    }
    for (const handler of [...(handlers.get(name) ?? [])]) {
      try {
        handler(payload);
      } catch (error) {
        console.error(`[allice] ${name} listener failed`, error);
      }
    }
  }

  async function open(signal: AbortSignal): Promise<ReadableStream<Uint8Array>> {
    const discovered = await discoverPort();
    if (discovered === null) {
      throw new Error("the sidecar has not reported a port yet");
    }

    const base = baseUrl(discovered);
    const health = await fetchImpl(`${base}/health`, {
      signal,
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    if (!health.ok) {
      throw new Error(`/health answered HTTP ${health.status}`);
    }
    const payload: unknown = await health.json();
    if (!isRecord(payload) || payload.ok !== true) {
      throw new Error("/health did not report ok");
    }

    const events = await fetchImpl(`${base}/events`, {
      signal,
      headers: { Accept: "text/event-stream" },
      cache: "no-store",
    });
    if (!events.ok) {
      throw new Error(`/events answered HTTP ${events.status}`);
    }
    if (events.body === null) {
      throw new Error("/events returned no body to stream");
    }

    port = discovered;
    attempts = 0;
    connectedBefore = true;
    setState("connected", null);
    return events.body;
  }

  async function pump(body: ReadableStream<Uint8Array>): Promise<void> {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    const feed = createSseParser(dispatchFrame);
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          return;
        }
        if (value !== undefined) {
          feed(decoder.decode(value, { stream: true }));
        }
      }
    } finally {
      // Also runs on abort, so the socket is released promptly.
      void reader.cancel().catch(() => undefined);
    }
  }

  function markDisconnected(reason: string): void {
    port = null;
    // Before the first successful handshake the honest label is "connecting"; only a loss
    // *after* being connected is a reconnect.
    setState(connectedBefore ? "reconnecting" : "connecting", reason);
  }

  /** Sleeps before the next attempt, but lets the supervisor cut the wait short. */
  function waitForRetry(delayMs: number): Promise<void> {
    return new Promise((resolve) => {
      let settled = false;
      const finish = (): void => {
        if (settled) {
          return;
        }
        settled = true;
        wakeRetry = null;
        resolve();
      };
      wakeRetry = finish;
      void sleep(delayMs).then(finish);
    });
  }

  async function run(signal: AbortSignal): Promise<void> {
    while (running) {
      try {
        const body = await open(signal);
        settleFirst();
        await pump(body);
        if (!running) {
          return;
        }
        markDisconnected("the event stream closed");
      } catch (error) {
        settleFirst();
        if (!running || isAbort(error)) {
          return;
        }
        markDisconnected(messageOf(error));
      }

      if (!running) {
        return;
      }
      const delay = backoffDelay(attempts, random);
      attempts += 1;
      await waitForRetry(delay);
    }
  }

  /** Fans one supervisor status out to every `onSupervisor` subscriber. */
  function publishSupervisor(status: SupervisorStatus): void {
    // Forward first and unfiltered: `handleSupervisor` below decides what *this* client does, while
    // a consumer (the task panel, SP-8 1.2) needs the raw port and state to spot a replacement.
    for (const handler of [...supervisorHandlers]) {
      try {
        handler(status);
      } catch (error) {
        // A broken consumer must never stop the reconnect loop, same rule as the status chip.
        console.error("[allice] supervisor listener failed", error);
      }
    }
  }

  function handleSupervisor(status: SupervisorStatus): void {
    publishSupervisor(status);
    if (!running) {
      return;
    }
    if (status.state === "error") {
      // The supervisor exhausted its three restarts: retrying on our side would only hide it.
      running = false;
      controller?.abort();
      port = null;
      settleFirst();
      setState("error", status.detail);
      return;
    }
    if (status.state === "connected") {
      // The supervisor just proved /health answered: retry now instead of waiting out the
      // backoff, which is what makes "connected" show up within a few seconds of boot.
      wakeRetry?.();
      return;
    }
    if (status.state === "stopped") {
      return;
    }
    // "starting"/"reconnecting" only refine the message: the stream itself decides when we are
    // connected, and it drops as soon as the process does.
    if (state !== "connected") {
      setState(connectedBefore ? "reconnecting" : "connecting", status.detail);
    }
  }

  async function startSupervisorWatch(): Promise<void> {
    try {
      const unsubscribe = await watchSupervisor(handleSupervisor);
      if (running) {
        unsubscribeSupervisor = unsubscribe;
      } else {
        unsubscribe();
      }
    } catch {
      // The Tauri event API is unavailable outside the app: the retry loop still works.
    }
  }

  return {
    connect(): Promise<void> {
      if (running && firstAttempt !== null) {
        return firstAttempt;
      }
      running = true;
      attempts = 0;
      connectedBefore = false;
      port = null;
      setState("connecting", null);
      controller = new AbortController();

      firstAttempt = new Promise<void>((resolve) => {
        resolveFirst = resolve;
      });

      void startSupervisorWatch();
      const signal = controller.signal;
      void run(signal).finally(() => {
        running = false;
        controller = null;
      });
      return firstAttempt;
    },

    disconnect(): void {
      running = false;
      controller?.abort();
      controller = null;
      unsubscribeSupervisor?.();
      unsubscribeSupervisor = null;
      port = null;
      firstAttempt = null;
      connectedBefore = false;
      settleFirst();
      wakeRetry?.();
      setState("idle", null);
    },

    status: sortie,

    on(event, handler) {
      const listeners =
        handlers.get(event) ?? new Set<(payload: ChatEventPayloads[ChatEventName]) => void>();
      // Safe: `dispatchFrame` only ever delivers the payload that matches the event name.
      listeners.add(handler as (payload: ChatEventPayloads[ChatEventName]) => void);
      handlers.set(event, listeners);
      return () => {
        listeners.delete(handler as (payload: ChatEventPayloads[ChatEventName]) => void);
      };
    },

    onStatus(handler): () => void {
      statusHandlers.add(handler);
      return () => {
        statusHandlers.delete(handler);
      };
    },

    onSupervisor(handler): () => void {
      supervisorHandlers.add(handler);
      return () => {
        supervisorHandlers.delete(handler);
      };
    },

    async postChat(message, history) {
      const target = port;
      if (target === null) {
        throw new Error("the chat backend is not connected yet");
      }
      const response = await fetchImpl(`${baseUrl(target)}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ message, history }),
      });
      if (!response.ok) {
        throw new Error(`/chat answered HTTP ${response.status}`);
      }
      const payload: unknown = await response.json();
      if (!isRecord(payload) || typeof payload.turnId !== "string" || payload.turnId.length === 0) {
        throw new Error("/chat did not return a turn id");
      }
      return { turnId: payload.turnId };
    },
  };
}

/** The client the chat window uses. Creating it has no side effects. */
export const backendClient: BackendClient = createBackendClient();

/** Starts the app-wide connection (see {@link BackendClient.connect}). */
export function connect(): Promise<void> {
  return backendClient.connect();
}

/** Subscribes to a backend event on the app-wide connection. */
export function on<E extends ChatEventName>(
  event: E,
  handler: (payload: ChatEventPayloads[E]) => void,
): () => void {
  return backendClient.on(event, handler);
}

/** Sends a turn through the app-wide connection. */
export function postChat(
  message: string,
  history: readonly ChatHistoryEntry[],
): Promise<ChatTurnAccepted> {
  return backendClient.postChat(message, history);
}

// --- computer control (SP-6) -------------------------------------------------
//
// Starting a control task is a REST call, not a chat turn: `POST /control/tasks` returns a task
// id and the progress arrives on the same event stream under `task.*`. It is deliberately a
// separate client instead of two more {@link BackendClient} members — the chat wire's contract
// stays untouched, and a fake chat transport does not grow methods it never calls.

/** `GET /control/status`, reduced to what the composer draws. */
export interface ControlStatusSnapshot {
  readonly available: boolean;
  /** The raw master switch, so a surface can tell "switched off" from "shutting down". */
  readonly enabled: boolean;
  /** Why `available` is false, in the sidecar's own words; `null` while it is true. */
  readonly detail: string | null;
}

/** `POST /control/tasks`: the started task's id, or the reason it did not start. */
export interface ControlTaskStart {
  /** The sidecar answered. `false` means it was unreachable or refused the request itself. */
  readonly ok: boolean;
  /** `true` only when a task id came back: the task runs and reports on `task.*`. */
  readonly available: boolean;
  readonly taskId: string | null;
  /** Why nothing started — the sidecar's own wording, to be shown as-is. */
  readonly detail: string | null;
}

/** The control channel's two commands, as the chat composer uses them. */
export interface ControlClient {
  /** Reads `/control/status`; never rejects. An unreachable sidecar is `available: false`. */
  status(): Promise<ControlStatusSnapshot>;
  /** Starts a task; never rejects. A refusal is `ok: true, available: false` plus `detail`. */
  startTask(text: string): Promise<ControlTaskStart>;
}

export interface ControlClientOptions {
  /** Rust command that reports the sidecar port (`null` while it is starting). */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: (input: string, init?: RequestInit) => Promise<Response>;
}

/** Said when there is no sidecar port to talk to at all. */
export const CONTROL_OFFLINE_DETAIL = "the Allice sidecar is not answering yet";

type ControlReply =
  | { readonly ok: true; readonly value: unknown }
  | { readonly ok: false; readonly detail: string };

/**
 * Reads FastAPI's `{detail: …}`, so a refusal can be shown in the sidecar's own words.
 *
 * A 422 from a body model puts an array there (`[{loc, msg, type}]`); those messages are joined
 * rather than replaced with a status line, because "string too long" is the actionable half of
 * the answer. Only reached when the response is not ok.
 */
async function sidecarDetail(response: Response, path: string): Promise<string> {
  try {
    const payload: unknown = await response.json();
    if (isRecord(payload)) {
      if (typeof payload.detail === "string" && payload.detail.length > 0) {
        return payload.detail;
      }
      if (Array.isArray(payload.detail)) {
        const messages = payload.detail
          .map((entry) => (isRecord(entry) && typeof entry.msg === "string" ? entry.msg : ""))
          .filter((message) => message.length > 0);
        if (messages.length > 0) {
          return messages.join("; ");
        }
      }
    }
  } catch {
    // A body that is not JSON says nothing; the status line below is still true.
  }
  return `${path} answered HTTP ${response.status}`;
}

/**
 * Creates an isolated control client. The app uses {@link controlClient}; tests inject both the
 * port and `fetch`, so no socket is ever opened.
 */
export function createControlClient(options: ControlClientOptions = {}): ControlClient {
  const discoverPort = options.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = options.fetch ?? ((input, init) => globalThis.fetch(input, init));

  /** `body === undefined` is the read; anything else is a JSON POST. */
  async function call(path: string, body?: unknown): Promise<ControlReply> {
    let port: number | null;
    try {
      port = await discoverPort();
    } catch {
      // No IPC bridge (a browser dev build) is the same state as "the port is not up yet".
      return { ok: false, detail: CONTROL_OFFLINE_DETAIL };
    }
    if (port === null) {
      return { ok: false, detail: CONTROL_OFFLINE_DETAIL };
    }
    try {
      const response = await fetchImpl(`${baseUrl(port)}${path}`, {
        method: body === undefined ? "GET" : "POST",
        cache: "no-store",
        headers:
          body === undefined
            ? { Accept: "application/json" }
            : { Accept: "application/json", "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (!response.ok) {
        return { ok: false, detail: await sidecarDetail(response, path) };
      }
      return { ok: true, value: (await response.json()) as unknown };
    } catch (error) {
      return { ok: false, detail: `the Allice sidecar did not answer (${messageOf(error)})` };
    }
  }

  return {
    async status() {
      const reply = await call("/control/status");
      if (!reply.ok) {
        return { available: false, enabled: false, detail: reply.detail };
      }
      if (!isRecord(reply.value)) {
        return {
          available: false,
          enabled: false,
          detail: "/control/status did not answer an object",
        };
      }
      return {
        available: reply.value.available === true,
        enabled: reply.value.enabled === true,
        detail: typeof reply.value.detail === "string" ? reply.value.detail : null,
      };
    },

    async startTask(text) {
      const reply = await call("/control/tasks", { text });
      if (!reply.ok) {
        return { ok: false, available: false, taskId: null, detail: reply.detail };
      }
      if (!isRecord(reply.value)) {
        return {
          ok: false,
          available: false,
          taskId: null,
          detail: "/control/tasks did not answer an object",
        };
      }
      const taskId = isId(reply.value.taskId) ? reply.value.taskId : null;
      return {
        ok: true,
        // An id is the whole promise: `available: true` without one cannot be monitored.
        available: reply.value.available === true && taskId !== null,
        taskId,
        detail: typeof reply.value.detail === "string" ? reply.value.detail : null,
      };
    },
  };
}

/** The client behind the composer's "Run as task" action. Creating it has no side effects. */
export const controlClient: ControlClient = createControlClient();

async function defaultDiscoverPort(): Promise<number | null> {
  const { invoke } = await import("@tauri-apps/api/core");
  const port = await invoke<number | null>("get_sidecar_port");
  return typeof port === "number" && Number.isInteger(port) && port > 0 ? port : null;
}

async function defaultWatchSupervisor(
  handler: (status: SupervisorStatus) => void,
): Promise<() => void> {
  try {
    const { listen } = await import("@tauri-apps/api/event");
    return await listen<SupervisorStatus>(SUPERVISOR_EVENT, (event) => {
      handler(event.payload);
    });
  } catch {
    // Not running inside Tauri (plain browser dev): no supervisor to listen to.
    return () => undefined;
  }
}

function baseUrl(port: number): string {
  return `http://127.0.0.1:${port}`;
}

function decodePayload(
  name: ChatEventName,
  value: unknown,
): ChatEventPayloads[ChatEventName] | null {
  if (!isRecord(value)) {
    return null;
  }
  if (name === "backend.status") {
    if (
      (value.state === "loading" || value.state === "ready" || value.state === "error") &&
      typeof value.detail === "string"
    ) {
      return { state: value.state, detail: value.detail };
    }
    return null;
  }

  // The control channel is keyed by `taskId`/`requestId`, never by the chat wire's `turnId`, so it
  // is decoded *here* — above the guard below, which would reject every one of these frames.
  switch (name) {
    case "task.started":
      return decodeTaskStarted(value);
    case "task.step":
      return decodeTaskStep(value);
    case "task.done":
      return decodeTaskDone(value);
    case "task.error":
      return decodeTaskError(value);
    case "permission.request":
      return decodePermissionRequest(value);
    case "permission.resolved":
      return decodePermissionResolved(value);
    case "skill.proposal":
      // A proposal has no `turnId` at all: without this branch (and its place above the guard
      // below) the card would never be handed a frame, however well the allow-list knew the name.
      return decodeSkillProposal(value);
  }

  if (typeof value.turnId !== "string" || value.turnId.length === 0) {
    return null;
  }
  const turnId = value.turnId;
  switch (name) {
    case "reply.start":
      return typeof value.model === "string" ? { turnId, model: value.model } : null;
    case "reply.delta":
      return typeof value.text === "string" ? { turnId, text: value.text } : null;
    case "reply.done":
      return { turnId };
    case "reply.mood":
      return typeof value.mood === "string" && typeof value.intensity === "number"
        ? { turnId, mood: value.mood, intensity: value.intensity }
        : null;
    case "reply.error":
      return typeof value.detail === "string" ? { turnId, detail: value.detail } : null;
    case "tts.rms":
      // A lip-sync frame is only useful if both numbers are real: `value` drives the mouth and
      // `t` is the audio clock the consumer advances by. NaN/Infinity would poison both.
      return typeof value.value === "number" &&
        Number.isFinite(value.value) &&
        typeof value.t === "number" &&
        Number.isFinite(value.t)
        ? { turnId, value: value.value, t: value.t }
        : null;
    case "tts.end":
      // `detail` only distinguishes "drained" from "abandoned"; the avatar closes on the name.
      return { turnId };
  }
}

/**
 * The six control-channel decoders.
 *
 * Each one validates the fields its consumer actually reads and returns `null` on anything else,
 * so a malformed frame is dropped before a handler sees it — the same contract the chat events
 * above keep. Only `task_summary` strings (already bounded, path-free and secret-free) are on the
 * wire; nothing here can be asked to read raw tool arguments, because the payload does not have
 * them.
 */
function decodeTaskStarted(value: Record<string, unknown>): TaskStarted | null {
  const { taskId, text } = value;
  return isId(taskId) && typeof text === "string" ? { taskId, text } : null;
}

function decodeTaskStep(value: Record<string, unknown>): TaskStep | null {
  const { taskId, index, tool, target, status, detail } = value;
  if (!isId(taskId) || !isPositiveInteger(index) || typeof tool !== "string") {
    return null;
  }
  if (typeof target !== "string") {
    return null;
  }
  const stepStatus = decodeTaskStepStatus(status);
  if (stepStatus === null || (detail !== undefined && typeof detail !== "string")) {
    return null;
  }
  const step: TaskStep = { taskId, index, tool, target, status: stepStatus };
  return typeof detail === "string" ? { ...step, detail } : step;
}

function decodeTaskDone(value: Record<string, unknown>): TaskDone | null {
  const { taskId, ok, steps } = value;
  return isId(taskId) && typeof ok === "boolean" && isCount(steps) ? { taskId, ok, steps } : null;
}

function decodeTaskError(value: Record<string, unknown>): TaskError | null {
  const { taskId, detail } = value;
  return isId(taskId) && typeof detail === "string" ? { taskId, detail } : null;
}

function decodePermissionRequest(value: Record<string, unknown>): PermissionRequest | null {
  const { requestId, taskId, tool, summary, capabilities, expiresAt } = value;
  if (!isId(requestId) || !isId(taskId) || typeof tool !== "string") {
    return null;
  }
  if (typeof summary !== "string" || !isFiniteNumber(expiresAt)) {
    return null;
  }
  const decoded = decodeCapabilities(capabilities);
  return decoded === null
    ? null
    : { requestId, taskId, tool, summary, capabilities: decoded, expiresAt };
}

function decodePermissionResolved(value: Record<string, unknown>): PermissionResolved | null {
  const { requestId, taskId, decision } = value;
  if (!isId(requestId) || !isId(taskId)) {
    return null;
  }
  const resolved = decodeDecision(decision);
  return resolved === null ? null : { requestId, taskId, decision: resolved };
}

/**
 * The proposal card's frame: six fields, each validated for what the card reads.
 *
 * `diff` and `lint` are model output (a generated script, findings about it) and are inserted as
 * text by the card; they are checked here so a handler never has to. An empty `proposalId` is
 * malformed because it is the id every later request names — a card without one could not be
 * accepted or dismissed.
 */
function decodeSkillProposal(value: Record<string, unknown>): SkillProposalEvent | null {
  const { proposalId, name, description, diff } = value;
  if (!isId(proposalId) || typeof name !== "string" || typeof description !== "string") {
    return null;
  }
  if (typeof diff !== "string") {
    return null;
  }
  const capabilities = decodeStringList(value.capabilities);
  const lint = decodeStringList(value.lint);
  if (capabilities === null || lint === null) {
    return null;
  }
  return { proposalId, name, description, capabilities, diff, lint };
}

function decodeTaskStepStatus(value: unknown): TaskStepStatus | null {
  switch (value) {
    case "ok":
    case "denied":
    case "timeout":
    case "aborted":
    case "error":
    case "unavailable":
      return value;
    default:
      return null;
  }
}

function decodeDecision(value: unknown): PermissionDecision | null {
  switch (value) {
    case "approved":
    case "denied":
    case "timeout":
    case "cancelled":
      return value;
    default:
      return null;
  }
}

/** A capability list must be an array of strings; one bad entry invalidates the frame. */
function decodeCapabilities(value: unknown): string[] | null {
  return decodeStringList(value);
}

/** A list of strings (capabilities, lint lines); one bad entry invalidates the frame. */
function decodeStringList(value: unknown): string[] | null {
  if (!Array.isArray(value)) {
    return null;
  }
  const entries: string[] = [];
  for (const entry of value) {
    if (typeof entry !== "string") {
      return null;
    }
    entries.push(entry);
  }
  return entries;
}

/** An identifier: empty is malformed, not "some other task". */
function isId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

/** `task.step.index` is 1-based, per the contract in `ipc/events.py`. */
function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1;
}

/** `task.done.steps` counts the steps that ran; zero is legitimate (it never got going). */
function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function parseJson(data: string): unknown {
  try {
    return JSON.parse(data) as unknown;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbort(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function clamp01(value: number): number {
  return Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0;
}
