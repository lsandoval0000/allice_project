/**
 * `confirmApi` — the wire shapes, with no socket and no Tauri runtime.
 *
 * This is the seam 2.3(b) pins: a missing port, an HTTP error and a malformed payload all come
 * back as data, never as a rejected promise — and a 409 is data that says "already answered", not a
 * failure, because that is the one status the page must not draw as an error.
 */

import { describe, expect, it } from "vitest";

import {
  type ConfirmApiDeps,
  type ConfirmFetchLike,
  type ConfirmFetchResponse,
  decideRequest,
  loadPending,
  parsePendingQueue,
} from "./confirmApi";

function response(body: unknown, status = 200): ConfirmFetchResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

interface Call {
  readonly url: string;
  readonly method: string;
  readonly body: string | undefined;
}

function depsWith(
  reply: ConfirmFetchResponse,
  calls: Call[] = [],
  port: number | null = 41234,
): ConfirmApiDeps {
  const fetch: ConfirmFetchLike = async (url, init) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    return reply;
  };
  return { discoverPort: async () => port, fetch };
}

/** A transport that fails the way a refused socket does. */
function depsThatThrow(error: Error): ConfirmApiDeps {
  const fetch: ConfirmFetchLike = async () => {
    throw error;
  };
  return { discoverPort: async () => 41234, fetch };
}

const QUEUE = {
  available: true,
  detail: null,
  requests: [
    {
      requestId: "req-1",
      taskId: "task-7",
      tool: "input.send",
      summary: "Type the invoice total into Notepad",
      capabilities: ["input.send", "uia.act"],
      expiresAt: 1761748800,
    },
    {
      requestId: "req-2",
      taskId: "task-7",
      tool: "uia.act",
      summary: "Click Save",
      capabilities: ["uia.act"],
      expiresAt: 1761748810,
    },
  ],
};

describe("loadPending", () => {
  it("reads the queue off the sidecar port, oldest request first", async () => {
    const calls: Call[] = [];
    const queue = await loadPending(depsWith(response(QUEUE), calls));

    expect(calls).toEqual([
      { url: "http://127.0.0.1:41234/control/pending", method: "GET", body: undefined },
    ]);
    expect(queue.ok).toBe(true);
    expect(queue.available).toBe(true);
    expect(queue.requests.map((request) => request.requestId)).toEqual(["req-1", "req-2"]);
    expect(queue.requests[0]).toEqual({
      requestId: "req-1",
      taskId: "task-7",
      tool: "input.send",
      summary: "Type the invoice total into Notepad",
      capabilities: ["input.send", "uia.act"],
      expiresAt: 1761748800,
    });
  });

  it("reports the master switch being off as data, not as an error", async () => {
    const detail = "computer control is off in Settings";
    const queue = await loadPending(depsWith(response({ available: false, detail, requests: [] })));

    expect(queue).toEqual({ ok: true, available: false, detail, requests: [] });
  });

  it("never rejects when the port is unknown", async () => {
    const calls: Call[] = [];
    const queue = await loadPending(depsWith(response(QUEUE), calls, null));

    expect(queue.ok).toBe(false);
    expect(queue.detail).toContain("not answering");
    expect(queue.requests).toEqual([]);
    expect(calls).toEqual([]);
  });

  it("keeps FastAPI's detail when the route refuses", async () => {
    const queue = await loadPending(
      depsWith(response({ detail: "the control service is shut down" }, 503)),
    );

    expect(queue).toEqual({
      ok: false,
      available: false,
      detail: "the control service is shut down",
      requests: [],
    });
  });

  it("never rejects when the sidecar does not answer", async () => {
    const queue = await loadPending(depsThatThrow(new Error("connection refused")));

    expect(queue.ok).toBe(false);
    expect(queue.detail).toContain("connection refused");
  });

  it("draws a malformed payload as an empty queue instead of throwing", () => {
    expect(parsePendingQueue({ requests: "nope" })).toEqual({
      ok: true,
      available: false,
      detail: null,
      requests: [],
    });
    expect(parsePendingQueue(null).ok).toBe(false);
    // A row without an id can never be answered, so it is dropped rather than half-rendered.
    expect(
      parsePendingQueue({ available: true, detail: null, requests: [{ taskId: "t" }] }).requests,
    ).toEqual([]);
  });
});

describe("decideRequest", () => {
  it("posts the verb to the request's own route and reports the recorded state", async () => {
    const calls: Call[] = [];
    const outcome = await decideRequest(
      "req-1",
      "approve",
      depsWith(response({ requestId: "req-1", decision: "approved", resolved: true }), calls),
    );

    expect(calls).toEqual([
      {
        url: "http://127.0.0.1:41234/control/requests/req-1",
        method: "POST",
        body: JSON.stringify({ decision: "approve" }),
      },
    ]);
    expect(outcome).toEqual({
      ok: true,
      alreadyAnswered: false,
      decision: "approved",
      detail: null,
    });
  });

  it("reports what was recorded, not the verb that was posted", async () => {
    const outcome = await decideRequest(
      "req-1",
      "deny",
      depsWith(response({ requestId: "req-1", decision: "denied", resolved: true })),
    );

    expect(outcome.decision).toBe("denied");
  });

  it("treats a 409 as an accepted, already-answered reply", async () => {
    const detail = "request req-1 was already decided or has expired";
    const outcome = await decideRequest("req-1", "approve", depsWith(response({ detail }, 409)));

    expect(outcome).toEqual({ ok: true, alreadyAnswered: true, decision: null, detail });
  });

  it("keeps a 404 a failure, so the page can leave the buttons usable", async () => {
    const detail = "request req-1 is not pending";
    const outcome = await decideRequest("req-1", "approve", depsWith(response({ detail }, 404)));

    expect(outcome).toEqual({ ok: false, alreadyAnswered: false, decision: null, detail });
  });

  it("never rejects when the answer cannot be delivered", async () => {
    const outcome = await decideRequest("req-1", "deny", depsThatThrow(new Error("reset by peer")));

    expect(outcome.ok).toBe(false);
    expect(outcome.detail).toContain("reset by peer");
    expect(outcome.alreadyAnswered).toBe(false);
  });

  it("still reports the answer as accepted when the body carries no decision", async () => {
    const outcome = await decideRequest("req-1", "approve", depsWith(response({ resolved: true })));

    expect(outcome.ok).toBe(true);
    expect(outcome.decision).toBeNull();
  });
});
