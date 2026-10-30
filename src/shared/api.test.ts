/**
 * Transport proof for the sidecar client.
 *
 * Every dependency that touches the outside world (port discovery, fetch, timers, entropy,
 * the supervisor event) is injected, so these tests never open a socket and never wait on a
 * real clock — the reconnect loop is driven by releasing one queued sleep at a time.
 */

import { describe, expect, it, vi } from "vitest";

import {
  BACKOFF_BASE_MS,
  BACKOFF_CAP_MS,
  type BackendClient,
  backoffDelay,
  CHAT_EVENT_NAMES,
  type ChatEventPayloads,
  CONTROL_OFFLINE_DETAIL,
  createBackendClient,
  createControlClient,
  createSseParser,
  type SseFrame,
  type SupervisorStatus,
} from "./api";

const flush = (): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, 0);
  });

/** Waits (without real delay) until `predicate` holds; fails instead of hanging. */
async function until(predicate: () => boolean, label: string): Promise<void> {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (predicate()) {
      return;
    }
    await flush();
  }
  throw new Error(`timed out waiting for ${label}`);
}

/** A sleep whose completions the test controls, so no retry loop can spin on its own. */
function sleepQueue(): {
  sleep: (delayMs: number) => Promise<void>;
  delays: number[];
  pending: number;
  release: () => number;
} {
  const queue: Array<{ delay: number; resolve: () => void }> = [];
  const delays: number[] = [];
  return {
    sleep(delayMs: number): Promise<void> {
      delays.push(delayMs);
      return new Promise<void>((resolve) => {
        queue.push({ delay: delayMs, resolve });
      });
    },
    delays,
    get pending(): number {
      return queue.length;
    },
    release(): number {
      const entry = queue.shift();
      entry?.resolve();
      return entry?.delay ?? 0;
    },
  };
}

/** A byte stream the test feeds frame by frame. */
function sseStream(): {
  body: ReadableStream<Uint8Array>;
  push: (chunk: string) => void;
  close: () => void;
} {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const body = new ReadableStream<Uint8Array>({
    start(streamController) {
      controller = streamController;
    },
  });
  return {
    body,
    push(chunk: string): void {
      controller?.enqueue(encoder.encode(chunk));
    },
    close(): void {
      controller?.close();
    },
  };
}

function eventFrame(name: string, payload: unknown): string {
  return `event: ${name}\ndata: ${JSON.stringify(payload)}\n\n`;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface Harness {
  readonly client: BackendClient;
  readonly calls: string[];
  readonly sleeps: ReturnType<typeof sleepQueue>;
  readonly statuses: string[];
  port: number | null;
  supervisor: ((status: SupervisorStatus) => void) | null;
}

interface HarnessOptions {
  /** Responses per call, in order; the last one repeats. */
  readonly respond: (url: string, call: number) => Response | Promise<Response>;
}

function harness(options: HarnessOptions): Harness {
  const state: {
    port: number | null;
    supervisor: ((status: SupervisorStatus) => void) | null;
  } = { port: 7, supervisor: null };
  const calls: string[] = [];
  const sleeps = sleepQueue();
  const statuses: string[] = [];

  const client = createBackendClient({
    discoverPort: async () => state.port,
    fetch: async (url) => {
      calls.push(url);
      return await options.respond(url, calls.length - 1);
    },
    sleep: sleeps.sleep,
    random: () => 0.5,
    watchSupervisor: async (handler) => {
      state.supervisor = handler;
      return () => {
        state.supervisor = null;
      };
    },
  });

  client.onStatus((status) => {
    statuses.push(status.state);
  });

  return {
    client,
    calls,
    sleeps,
    statuses,
    get port() {
      return state.port;
    },
    set port(value: number | null) {
      state.port = value;
    },
    get supervisor() {
      return state.supervisor;
    },
  };
}

describe("backoffDelay", () => {
  it("starts at the base ceiling and uses the upper half of it", () => {
    expect(backoffDelay(0, () => 0)).toBe(Math.round(BACKOFF_BASE_MS / 2));
    expect(backoffDelay(0, () => 1)).toBe(BACKOFF_BASE_MS);
  });

  it("doubles the ceiling per attempt", () => {
    expect(backoffDelay(1, () => 1)).toBe(BACKOFF_BASE_MS * 2);
    expect(backoffDelay(2, () => 1)).toBe(BACKOFF_BASE_MS * 4);
    expect(backoffDelay(3, () => 1)).toBe(BACKOFF_BASE_MS * 8);
  });

  it("never exceeds the cap, however many attempts fail", () => {
    for (const attempt of [8, 16, 64, 1_000_000]) {
      const delay = backoffDelay(attempt, () => 1);
      expect(delay).toBeLessThanOrEqual(BACKOFF_CAP_MS);
      expect(delay).toBeGreaterThanOrEqual(BACKOFF_CAP_MS / 2);
    }
  });

  it("tolerates a negative or non-finite attempt and a broken random source", () => {
    expect(backoffDelay(-3, () => 1)).toBe(BACKOFF_BASE_MS);
    expect(backoffDelay(Number.NaN, () => 0)).toBe(Math.round(BACKOFF_BASE_MS / 2));
    expect(backoffDelay(2, () => 5)).toBe(BACKOFF_BASE_MS * 4);
    expect(backoffDelay(2, () => Number.NaN)).toBe(Math.round((BACKOFF_BASE_MS * 4) / 2));
  });
});

describe("createSseParser", () => {
  function framesOf(chunks: string[]): SseFrame[] {
    const frames: SseFrame[] = [];
    const feed = createSseParser((frame) => frames.push(frame));
    for (const chunk of chunks) {
      feed(chunk);
    }
    return frames;
  }

  it("extracts the event name and JSON payload", () => {
    const frames = framesOf(['event: reply.delta\ndata: {"turnId":"t1","text":"hi"}\n\n']);
    expect(frames).toEqual([{ event: "reply.delta", data: '{"turnId":"t1","text":"hi"}' }]);
  });

  it("reassembles frames split across arbitrary chunks", () => {
    const payload = 'event: reply.delta\ndata: {"turnId":"t1","text":"hola"}\n\n';
    for (let split = 1; split < payload.length; split += 1) {
      const frames = framesOf([payload.slice(0, split), payload.slice(split)]);
      expect(frames).toHaveLength(1);
      expect(frames[0]?.event).toBe("reply.delta");
    }
  });

  it("copes with CRLF split between two chunks", () => {
    const frames = framesOf(["event: reply.done\r", '\ndata: {"turnId":"t1"}\r', "\n\r", "\n"]);
    expect(frames).toEqual([{ event: "reply.done", data: '{"turnId":"t1"}' }]);
  });

  it("ignores keep-alive comments and frames without data", () => {
    expect(framesOf([": keep-alive\n\n", "event: reply.done\n\n"])).toEqual([]);
  });

  it("joins multi-line data and ignores unknown fields", () => {
    const frames = framesOf(["id: 7\nretry: 10\nevent: x\ndata: one\ndata: two\n\n"]);
    expect(frames).toEqual([{ event: "x", data: "one\ntwo" }]);
  });

  it("emits every frame of a batched chunk in order", () => {
    const frames = framesOf([
      `${eventFrame("reply.start", { turnId: "a" })}${eventFrame("reply.done", { turnId: "a" })}`,
    ]);
    expect(frames.map((frame) => frame.event)).toEqual(["reply.start", "reply.done"]);
  });
});

describe("BackendClient", () => {
  it("runs the port -> health -> events handshake and reports connected", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) => {
        if (url.endsWith("/health")) {
          return json({ ok: true, version: "0.1.0", models: {} });
        }
        return new Response(stream.body, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      },
    });

    await test.client.connect();
    expect(test.client.status()).toEqual({ state: "connected", port: 7, detail: null });
    expect(test.calls).toEqual(["http://127.0.0.1:7/health", "http://127.0.0.1:7/events"]);
    expect(test.statuses).toEqual(["connecting", "connected"]);
    test.client.disconnect();
  });

  it("delivers every documented event to its handler and ignores junk", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const deltas: ChatEventPayloads["reply.delta"][] = [];
    const moods: ChatEventPayloads["reply.mood"][] = [];
    test.client.on("reply.delta", (payload) => deltas.push(payload));
    test.client.on("reply.mood", (payload) => moods.push(payload));

    await test.client.connect();
    stream.push(eventFrame("reply.delta", { turnId: "t1", text: "Hel" }));
    stream.push(eventFrame("reply.delta", { turnId: "t1", text: "lo" }));
    // Malformed / unknown frames must be swallowed, not thrown at the UI.
    stream.push(eventFrame("reply.delta", { text: "missing turn id" }));
    stream.push(eventFrame("transcript.partial", { text: "reserved" }));
    stream.push("data: not json\n\n");
    stream.push(eventFrame("reply.mood", { turnId: "t1", mood: "happy", intensity: 0.7 }));

    await until(() => moods.length === 1, "moods");
    expect(deltas).toEqual([
      { turnId: "t1", text: "Hel" },
      { turnId: "t1", text: "lo" },
    ]);
    expect(moods).toEqual([{ turnId: "t1", mood: "happy", intensity: 0.7 }]);
    test.client.disconnect();
  });

  it("delivers the voice loop's rms frames and drops the ones a mouth cannot use", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const frames: ChatEventPayloads["tts.rms"][] = [];
    test.client.on("tts.rms", (payload) => frames.push(payload));

    await test.client.connect();
    stream.push(eventFrame("tts.rms", { turnId: "t1", value: 0.21, t: 0.4 }));
    // An amplitude that is not a finite number cannot drive a mouth; `t` is the audio clock.
    stream.push(eventFrame("tts.rms", { turnId: "t1", value: "loud", t: 0.45 }));
    stream.push(eventFrame("tts.rms", { turnId: "t1", value: 0.3 }));

    await until(() => frames.length >= 1, "rms frames");
    await flush();
    expect(frames).toEqual([{ turnId: "t1", value: 0.21, t: 0.4 }]);
    test.client.disconnect();
  });

  it("closes the mouth on tts.end with or without a detail", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const ends: ChatEventPayloads["tts.end"][] = [];
    test.client.on("tts.end", (payload) => ends.push(payload));

    await test.client.connect();
    stream.push(eventFrame("tts.end", { turnId: "t1" }));
    stream.push(eventFrame("tts.end", { turnId: "t1", detail: "barge-in" }));

    await until(() => ends.length === 2, "tts.end frames");
    // `detail` is deliberately not carried: the overlay closes on the event name alone.
    expect(ends).toEqual([{ turnId: "t1" }, { turnId: "t1" }]);
    test.client.disconnect();
  });

  it("accepts the voice pipeline's loading status without dropping it", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const states: string[] = [];
    test.client.on("backend.status", (payload) => states.push(payload.state));

    await test.client.connect();
    stream.push(
      eventFrame("backend.status", {
        state: "loading",
        detail: "voice: loading the speech-detection model",
      }),
    );
    stream.push(
      eventFrame("backend.status", { state: "ready", detail: "chat model glm-5.3-flash" }),
    );

    await until(() => states.length === 2, "status events");
    expect(states).toEqual(["loading", "ready"]);
    test.client.disconnect();
  });

  it("stops delivering events after the handler is unsubscribed", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const seen: string[] = [];
    const off = test.client.on("reply.delta", (payload) => seen.push(payload.text));

    await test.client.connect();
    stream.push(eventFrame("reply.delta", { turnId: "t1", text: "a" }));
    await until(() => seen.length === 1, "first delta");
    off();
    stream.push(eventFrame("reply.delta", { turnId: "t1", text: "b" }));
    await flush();
    expect(seen).toEqual(["a"]);
    test.client.disconnect();
  });

  it("retries the whole handshake with growing backoff when health fails", async () => {
    const stream = sseStream();
    let healthCalls = 0;
    const test = harness({
      respond: (url) => {
        if (url.endsWith("/health")) {
          healthCalls += 1;
          return healthCalls === 1 ? json({ ok: false }, 503) : json({ ok: true });
        }
        return new Response(stream.body, { status: 200 });
      },
    });

    await test.client.connect();
    // The first attempt settles as a failure; the caller is never left waiting.
    expect(test.client.status().state).toBe("connecting");
    expect(test.client.status().detail).toContain("503");

    await until(() => test.sleeps.pending === 1, "backoff sleep");
    expect(test.sleeps.delays[0]).toBeGreaterThanOrEqual(BACKOFF_BASE_MS / 2);

    test.sleeps.release();
    await until(() => test.client.status().state === "connected", "reconnected");
    expect(test.client.status().port).toBe(7);
    expect(healthCalls).toBe(2);
    test.client.disconnect();
  });

  it("re-discovers the port after the stream drops, because a restart changes it", async () => {
    const first = sseStream();
    const second = sseStream();
    let events = 0;
    const test = harness({
      respond: (url) => {
        if (url.endsWith("/health")) {
          return json({ ok: true });
        }
        events += 1;
        return new Response(events === 1 ? first.body : second.body, { status: 200 });
      },
    });

    await test.client.connect();
    expect(test.client.status().port).toBe(7);

    test.port = 9;
    first.close();
    await until(() => test.client.status().state === "reconnecting", "drop detected");
    await until(() => test.sleeps.pending === 1, "backoff sleep");

    test.sleeps.release();
    await until(() => test.client.status().state === "connected", "second connection");
    expect(test.client.status().port).toBe(9);
    expect(test.calls).toContain("http://127.0.0.1:9/health");
    expect(test.calls).toContain("http://127.0.0.1:9/events");
    test.client.disconnect();
  });

  it("keeps retrying while the supervisor has no port to offer", async () => {
    const stream = sseStream();
    const sleeps = sleepQueue();
    let discovered = 0;
    const client = createBackendClient({
      discoverPort: async () => {
        discovered += 1;
        return discovered === 1 ? null : 7;
      },
      fetch: async (url) => {
        if (url.endsWith("/health")) {
          return json({ ok: true });
        }
        return new Response(stream.body, { status: 200 });
      },
      sleep: sleeps.sleep,
      random: () => 0.5,
      watchSupervisor: async () => () => undefined,
    });

    await client.connect();
    expect(client.status().state).toBe("connecting");
    expect(client.status().detail).toContain("port");
    await until(() => sleeps.pending === 1, "retry sleep");
    sleeps.release();
    await until(() => client.status().state === "connected", "connected after port appears");
    expect(discovered).toBe(2);
    client.disconnect();
  });

  it("turns a supervisor give-up into the error state and stops retrying", async () => {
    const test = harness({
      respond: () => json({ ok: false }, 503),
    });
    await test.client.connect();
    await until(() => test.sleeps.pending === 1, "backoff sleep");

    const supervisor = test.supervisor;
    if (supervisor === null) {
      throw new Error("the supervisor watcher was never registered");
    }
    supervisor({
      state: "error",
      port: null,
      restarts: 3,
      detail: "allice-core kept stopping",
    });
    expect(test.client.status().state).toBe("error");
    expect(test.client.status().detail).toBe("allice-core kept stopping");

    test.sleeps.release();
    await flush();
    expect(test.client.status().state).toBe("error");
    test.client.disconnect();
  });

  it("sends the message with its history and returns the turn id", async () => {
    const stream = sseStream();
    const sleeps = sleepQueue();
    const calls: string[] = [];
    const posted: Array<{ url: string; init?: RequestInit }> = [];

    const client = createBackendClient({
      discoverPort: async () => 7,
      fetch: async (url, init) => {
        calls.push(url);
        if (url.endsWith("/health")) {
          return json({ ok: true });
        }
        if (url.endsWith("/chat")) {
          posted.push({ url, init });
          return json({ turnId: "turn-42" });
        }
        return new Response(stream.body, { status: 200 });
      },
      sleep: sleeps.sleep,
    });

    await client.connect();
    const accepted = await client.postChat("hola", [
      { role: "user", content: "hi" },
      { role: "assistant", content: "hello" },
    ]);

    expect(accepted).toEqual({ turnId: "turn-42" });
    expect(calls).toContain("http://127.0.0.1:7/chat");
    expect(posted).toHaveLength(1);
    expect(posted[0]?.url).toBe("http://127.0.0.1:7/chat");
    expect(posted[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(posted[0]?.init?.body))).toEqual({
      message: "hola",
      history: [
        { role: "user", content: "hi" },
        { role: "assistant", content: "hello" },
      ],
    });
    expect(new Headers(posted[0]?.init?.headers).get("content-type")).toBe("application/json");
    client.disconnect();
  });

  it("refuses to send before the handshake completed", async () => {
    const client = createBackendClient({
      discoverPort: async () => null,
      fetch: async () => json({ ok: true }),
      sleep: async () => undefined,
    });
    await expect(client.postChat("hola", [])).rejects.toThrow(/not connected/);
  });

  it("surfaces a rejected turn instead of inventing an id", async () => {
    const stream = sseStream();
    const client = createBackendClient({
      discoverPort: async () => 7,
      fetch: async (url) => {
        if (url.endsWith("/health")) {
          return json({ ok: true });
        }
        if (url.endsWith("/chat")) {
          return json({ detail: "nope" }, 500);
        }
        return new Response(stream.body, { status: 200 });
      },
      sleep: async () => undefined,
    });
    await client.connect();
    await expect(client.postChat("hola", [])).rejects.toThrow(/500/);
    client.disconnect();
  });

  it("stops retrying once disconnected", async () => {
    const test = harness({ respond: () => json({ ok: false }, 500) });
    await test.client.connect();
    await until(() => test.sleeps.pending === 1, "backoff sleep");

    const callsBefore = test.calls.length;
    test.client.disconnect();
    test.sleeps.release();
    await flush();
    await flush();

    expect(test.calls).toHaveLength(callsBefore);
    expect(test.client.status().state).toBe("idle");
  });

  it("retries immediately when the supervisor reports the sidecar is up", async () => {
    const stream = sseStream();
    const sleeps = sleepQueue();
    const supervisors: Array<(status: SupervisorStatus) => void> = [];
    let healthCalls = 0;
    const client = createBackendClient({
      discoverPort: async () => 7,
      fetch: async (url) => {
        if (url.endsWith("/health")) {
          healthCalls += 1;
          return healthCalls === 1 ? json({ ok: false }, 503) : json({ ok: true });
        }
        return new Response(stream.body, { status: 200 });
      },
      sleep: sleeps.sleep,
      random: () => 0.5,
      watchSupervisor: async (handler) => {
        supervisors.push(handler);
        return () => undefined;
      },
    });

    await client.connect();
    expect(client.status().state).toBe("connecting");
    await until(() => sleeps.pending === 1, "backoff sleep");

    const handler = supervisors[0];
    if (handler === undefined) {
      throw new Error("the supervisor watcher was never registered");
    }
    handler({ state: "connected", port: 7, restarts: 0, detail: "ready" });

    await until(() => client.status().state === "connected", "woken retry");
    // The queued sleep was never released: the supervisor event cut the wait short.
    expect(sleeps.pending).toBe(1);
    client.disconnect();
  });
});

/**
 * The computer-control channel (SP-6 node 2.4(b)).
 *
 * One real frame per new name, pushed through the whole transport — allow-list, decoder, handler —
 * with an injected `fetch`, so all three places in `api.ts` are proven together. Every frame is
 * shaped the way `ipc/events.py` publishes it and every one is **keyed by `taskId`/`requestId`,
 * with no `turnId` at all**: a name that is listed in `CHAT_EVENT_NAMES` but not decoded, or
 * decoded *below* the chat wire's `turnId` guard, cannot reach its handler here and the `until`
 * below fails with "timed out waiting for all six control frames".
 */
describe("control-channel events", () => {
  const FRAMES = {
    "task.started": { taskId: "task-1", text: "open notepad and type hola" },
    "task.step": {
      taskId: "task-1",
      index: 1,
      tool: "uia_set_text",
      target: "hola.txt",
      status: "ok",
    },
    "task.done": { taskId: "task-1", ok: true, steps: 1 },
    "task.error": { taskId: "task-2", detail: "no window matched" },
    "permission.request": {
      requestId: "req-1",
      taskId: "task-1",
      tool: "run_shell",
      summary: "run_shell cmdlet=Get-Process",
      capabilities: ["shell"],
      expiresAt: 1_793_000_000.5,
    },
    "permission.resolved": { requestId: "req-1", taskId: "task-1", decision: "approved" },
  } as const;

  /** The allow-list half of (a): a name missing here is dropped before the decoder runs. */
  it("lists all six control names in the allow-list", () => {
    expect(CHAT_EVENT_NAMES).toEqual(
      expect.arrayContaining([
        "task.started",
        "task.step",
        "task.done",
        "task.error",
        "permission.request",
        "permission.resolved",
      ]),
    );
  });

  it("decodes one real frame per control name, before the turn guard", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    // Typed `Partial<ChatEventPayloads>`, so a payload the interface does not declare would fail
    // `tsc`: the two compile-time halves of (a) are checked here, not just the runtime ones.
    const seen: Partial<ChatEventPayloads> = {};
    test.client.on("task.started", (payload) => {
      seen["task.started"] = payload;
    });
    test.client.on("task.step", (payload) => {
      seen["task.step"] = payload;
    });
    test.client.on("task.done", (payload) => {
      seen["task.done"] = payload;
    });
    test.client.on("task.error", (payload) => {
      seen["task.error"] = payload;
    });
    test.client.on("permission.request", (payload) => {
      seen["permission.request"] = payload;
    });
    test.client.on("permission.resolved", (payload) => {
      seen["permission.resolved"] = payload;
    });

    await test.client.connect();
    for (const [name, payload] of Object.entries(FRAMES)) {
      stream.push(eventFrame(name, payload));
    }

    await until(() => Object.keys(seen).length === 6, "all six control frames");
    expect(seen).toEqual(FRAMES);
    test.client.disconnect();
  });

  it("drops a malformed control payload instead of handing it to a handler", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    const seen: string[] = [];
    test.client.on("task.step", (payload) => {
      seen.push(`step:${payload.index}`);
    });
    test.client.on("task.done", (payload) => {
      seen.push(`done:${payload.steps}`);
    });
    test.client.on("permission.request", (payload) => {
      seen.push(`request:${payload.requestId}`);
    });
    test.client.on("permission.resolved", (payload) => {
      seen.push(`resolved:${payload.decision}`);
    });

    await test.client.connect();
    // One broken field each. Note the `turnId` on the first: the control branches validate their
    // own fields, so a chat-shaped frame cannot smuggle itself through, and a valid one below
    // proves the handlers were listening all along.
    stream.push(
      eventFrame("task.step", {
        taskId: "t",
        index: 1,
        tool: "x",
        target: "y",
        status: "exploded",
        turnId: "turn-1",
      }),
    );
    // `index` is 1-based: zero is not a step position.
    stream.push(
      eventFrame("task.step", { taskId: "t", index: 0, tool: "x", target: "y", status: "ok" }),
    );
    stream.push(eventFrame("task.done", { taskId: "t", ok: true, steps: -1 }));
    stream.push(
      eventFrame("permission.request", {
        requestId: "r",
        taskId: "t",
        tool: "x",
        summary: "x",
        capabilities: ["ok", 3],
        expiresAt: 1,
      }),
    );
    // No `expiresAt` at all: a request that never expires cannot be waited on.
    stream.push(
      eventFrame("permission.request", {
        requestId: "r",
        taskId: "t",
        tool: "x",
        summary: "x",
        capabilities: [],
      }),
    );
    stream.push(
      eventFrame("permission.resolved", { requestId: "r", taskId: "t", decision: "maybe" }),
    );

    await flush();
    await flush();
    expect(seen).toEqual([]);

    stream.push(eventFrame("task.done", { taskId: "t", ok: false, steps: 2 }));
    await until(() => seen.length === 1, "the valid frame");
    expect(seen).toEqual(["done:2"]);
    test.client.disconnect();
  });
});

/**
 * The skill-proposal channel (SP-7 node 4.2).
 *
 * The frame is pushed through the whole transport — allow-list, decoder, handler — with an injected
 * `fetch`. It has **no `turnId` at all**, which is the point: a name that is listed but not decoded,
 * or decoded *below* the chat wire's guard, cannot reach its handler here.
 */
describe("skill.proposal frames", () => {
  const FRAME = {
    proposalId: "3027e194c7ecc1924ecede6af20912df",
    name: "note-writer",
    description: "Write the clipboard into a Notepad window and save it.",
    capabilities: ["uia.act"],
    diff: "--- /dev/null\n+++ b/note-writer/SKILL.md\n@@ -0,0 +1,3 @@\n+---\n",
    lint: ["secret: a credential-looking literal (scripts/main.py:3)"],
  } as const;

  it("is in the chat allow-list exactly once", () => {
    expect(CHAT_EVENT_NAMES.filter((name) => name === "skill.proposal")).toHaveLength(1);
    expect(CHAT_EVENT_NAMES).toHaveLength(15);
  });

  it("decodes a frame with no turnId, above the chat guard, into its handler", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    // Typed, so a payload the interface does not declare fails `tsc` as well as the runtime test.
    const seen: Partial<ChatEventPayloads> = {};
    test.client.on("skill.proposal", (payload) => {
      seen["skill.proposal"] = payload;
    });

    await test.client.connect();
    stream.push(eventFrame("skill.proposal", FRAME));

    await until(() => seen["skill.proposal"] !== undefined, "the proposal frame");
    expect(seen["skill.proposal"]).toEqual(FRAME);
    test.client.disconnect();
  });

  it("drops a malformed frame instead of drawing half a card", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    const seen: string[] = [];
    test.client.on("skill.proposal", (payload) => {
      seen.push(payload.proposalId);
    });

    await test.client.connect();
    // No id: every decision names it, so the card could not be answered.
    stream.push(eventFrame("skill.proposal", { ...FRAME, proposalId: "" }));
    // A lint entry that is not a string would be inserted as text the card cannot show.
    stream.push(eventFrame("skill.proposal", { ...FRAME, lint: ["ok", 3] }));
    // `diff` missing entirely.
    stream.push(eventFrame("skill.proposal", { ...FRAME, diff: undefined }));
    // A chat-shaped frame with a turnId does not become a proposal either.
    stream.push(eventFrame("skill.proposal", { ...FRAME, turnId: "turn-1", proposalId: "" }));

    await flush();
    await flush();
    expect(seen).toEqual([]);

    stream.push(eventFrame("skill.proposal", FRAME));
    await until(() => seen.length === 1, "the valid proposal frame");
    expect(seen).toEqual([FRAME.proposalId]);
    test.client.disconnect();
  });
});

/**
 * The supervisor channel (SP-8 node 1.2).
 *
 * The transport already receives `allice://sidecar-state` and acts on it; `onSupervisor` exposes
 * the very same frames, unfiltered, so a consumer can tell a replaced sidecar from a reconnect on
 * the same port. No event name is involved: this is the Rust event, forwarded.
 */
describe("supervisor forwarding", () => {
  it("hands every raw supervisor status to its subscribers, unfiltered", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    const seen: SupervisorStatus[] = [];
    test.client.onSupervisor((status) => {
      seen.push(status);
    });

    await test.client.connect();
    const supervisor = test.supervisor;
    if (supervisor === null) {
      throw new Error("the supervisor watcher was never registered");
    }

    // Every state reaches the handler, including the ones the transport only refines the message
    // for ("reconnecting"/"starting") and the one it ignores ("stopped"). The port and the restart
    // count are the fields a consumer reasons about, so they must survive verbatim.
    const statuses: SupervisorStatus[] = [
      { state: "starting", port: null, restarts: 0, detail: "starting allice-core" },
      { state: "connected", port: 52310, restarts: 0, detail: "ready" },
      { state: "reconnecting", port: null, restarts: 1, detail: "exited; restarting (1/3)" },
      { state: "connected", port: 54751, restarts: 0, detail: "ready" },
      { state: "stopped", port: null, restarts: 0, detail: "allice-core stopped" },
    ];
    for (const status of statuses) {
      supervisor(status);
    }

    expect(seen).toEqual(statuses);
    // The transport still owns its own reaction: the last "connected" did not change its port here,
    // because only a real handshake does that.
    expect(test.client.status().port).toBe(7);
    test.client.disconnect();
  });

  it("stops forwarding once the subscription is released", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });

    const seen: string[] = [];
    const off = test.client.onSupervisor((status) => {
      seen.push(status.state);
    });

    await test.client.connect();
    const supervisor = test.supervisor;
    if (supervisor === null) {
      throw new Error("the supervisor watcher was never registered");
    }
    supervisor({ state: "connected", port: 7, restarts: 0, detail: "ready" });
    off();
    supervisor({ state: "reconnecting", port: null, restarts: 1, detail: "exited" });

    expect(seen).toEqual(["connected"]);
    test.client.disconnect();
  });

  it("never lets a broken consumer stop the reconnect loop", async () => {
    const stream = sseStream();
    const test = harness({
      respond: (url) =>
        url.endsWith("/health") ? json({ ok: true }) : new Response(stream.body, { status: 200 }),
    });
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);

    test.client.onSupervisor(() => {
      throw new Error("the panel is broken");
    });
    const seen: string[] = [];
    test.client.onSupervisor((status) => {
      seen.push(status.state);
    });

    await test.client.connect();
    const supervisor = test.supervisor;
    if (supervisor === null) {
      throw new Error("the supervisor watcher was never registered");
    }
    supervisor({ state: "connected", port: 7, restarts: 0, detail: "ready" });

    expect(seen).toEqual(["connected"]);
    expect(errors).toHaveBeenCalledWith("[allice] supervisor listener failed", expect.anything());
    errors.mockRestore();
    test.client.disconnect();
  });
});

describe("createControlClient", () => {
  interface ControlCall {
    readonly url: string;
    readonly init: RequestInit | undefined;
  }

  function controlHarness(respond: (url: string) => Response | Promise<Response>): {
    readonly client: ReturnType<typeof createControlClient>;
    readonly calls: ControlCall[];
  } {
    const calls: ControlCall[] = [];
    const client = createControlClient({
      discoverPort: async () => 4321,
      fetch: async (url, init) => {
        calls.push({ url, init });
        return await respond(url);
      },
    });
    return { client, calls };
  }

  it("starts a task with POST /control/tasks carrying the typed text", async () => {
    const test = controlHarness(() => json({ taskId: "task-1", available: true, detail: null }));

    const started = await test.client.startTask("abre el bloc de notas y escribe hola");

    expect(started).toEqual({ ok: true, available: true, taskId: "task-1", detail: null });
    expect(test.calls.map((call) => call.url)).toEqual(["http://127.0.0.1:4321/control/tasks"]);
    expect(test.calls[0]?.init?.method).toBe("POST");
    expect(JSON.parse(String(test.calls[0]?.init?.body))).toEqual({
      text: "abre el bloc de notas y escribe hola",
    });
  });

  it("reports a refused start as data: 200 with available:false and the sidecar's detail", async () => {
    const test = controlHarness(() =>
      json({
        taskId: null,
        available: false,
        detail: "computer control is switched off in Settings",
      }),
    );

    // A refusal is not a transport failure: the request succeeded and the answer is the detail.
    expect(await test.client.startTask("open notepad")).toEqual({
      ok: true,
      available: false,
      taskId: null,
      detail: "computer control is switched off in Settings",
    });
  });

  it("reads the availability snapshot the composer draws", async () => {
    const test = controlHarness(() =>
      json({
        available: false,
        enabled: true,
        detail: "the planner has no model: no model provider is wired into this process",
        pending: 0,
        uia: true,
        grounding: { enabled: false, available: false, detail: null, calls: 0 },
        planner: { slot: "chat", model: "glm-5.3-flash" },
        stepsInFlight: 0,
      }),
    );

    expect(await test.client.status()).toEqual({
      available: false,
      enabled: true,
      detail: "the planner has no model: no model provider is wired into this process",
    });
    expect(test.calls[0]?.url).toBe("http://127.0.0.1:4321/control/status");
    expect(test.calls[0]?.init?.method).toBe("GET");
  });

  it("keeps FastAPI's validation message for a 422 body", async () => {
    const test = controlHarness(() =>
      json(
        {
          detail: [
            {
              loc: ["body", "text"],
              msg: "String should have at most 2000 characters",
              type: "string_too_long",
            },
          ],
        },
        422,
      ),
    );

    expect(await test.client.startTask("x".repeat(2001))).toEqual({
      ok: false,
      available: false,
      taskId: null,
      detail: "String should have at most 2000 characters",
    });
  });

  it("treats an unreachable sidecar as data, never as a rejected promise", async () => {
    const client = createControlClient({
      discoverPort: async () => null,
      fetch: async () => {
        throw new Error("should not be called without a port");
      },
    });

    expect(await client.status()).toEqual({
      available: false,
      enabled: false,
      detail: CONTROL_OFFLINE_DETAIL,
    });
    expect(await client.startTask("open notepad")).toEqual({
      ok: false,
      available: false,
      taskId: null,
      detail: CONTROL_OFFLINE_DETAIL,
    });

    // No IPC bridge at all (a browser dev build): still data, not a rejection.
    const bridgeless = createControlClient({
      discoverPort: async () => {
        throw new Error("window.__TAURI_INTERNALS__ is undefined");
      },
      fetch: async () => {
        throw new Error("should not be called without a port");
      },
    });
    expect(await bridgeless.status()).toEqual({
      available: false,
      enabled: false,
      detail: CONTROL_OFFLINE_DETAIL,
    });
  });
});
