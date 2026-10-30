// @vitest-environment happy-dom
/**
 * The confirmation window, driven through its real DOM.
 *
 * This is the proof 2.3(c)-(f) rests on: the queue is read through the page's own client (with an
 * injected `fetch` and port), the buttons are real clicks, and the close is the real
 * `getCurrentWindow().close()` — the Tauri IPC boundary is the only thing stubbed, through
 * `window.__TAURI_INTERNALS__`, so the test fails if the page stops closing itself that way.
 *
 * No real timers anywhere: the page takes its four timer calls from `ConfirmTimers`, the clock
 * below records them, and `tick()`/`fireDelays()` run a handler and await it. That is also why the
 * poll period can be asserted (1000 ms) without waiting 1000 ms.
 */

import { beforeEach, describe, expect, it } from "vitest";

import {
  CONFIRM_APPROVE_ID,
  CONFIRM_CAPABILITIES_ID,
  CONFIRM_DENY_ID,
  CONFIRM_ROOT_ID,
  CONFIRM_STATUS_ID,
  CONFIRM_SUMMARY_ID,
  CONFIRM_TASK_ID,
  CONFIRM_TOOL_ID,
  type ConfirmTimers,
  EMPTY_CLOSE_DELAY_MS,
  mountConfirmPage,
  NOTHING_TO_CONFIRM,
  POLL_INTERVAL_MS,
} from "./confirm";
import type { ConfirmApiDeps, ConfirmFetchLike, PendingRequest } from "./confirmApi";

const REQUEST: PendingRequest = {
  requestId: "req-1",
  taskId: "task-7",
  tool: "input.send",
  summary: "Type the invoice total into Notepad",
  capabilities: ["input.send", "uia.act"],
  expiresAt: 1761748800,
};

/** A second, newer request: the page must draw the oldest one only. */
const NEWER: PendingRequest = {
  requestId: "req-2",
  taskId: "task-7",
  tool: "uia.act",
  summary: "Click Save",
  capabilities: ["uia.act"],
  expiresAt: 1761748810,
};

interface TimedHandler {
  readonly handler: () => void | Promise<void>;
  readonly ms: number;
}

interface Clock {
  readonly timers: ConfirmTimers;
  /** Runs every live interval once and awaits the handler. */
  tick(): Promise<void>;
  /** Runs every pending timeout once and awaits the handler. */
  fireDelays(): Promise<void>;
  intervalCount(): number;
  delayCount(): number;
  intervalPeriods(): number[];
  delayPeriods(): number[];
}

/** A deterministic clock: the page's timer calls land in two maps instead of on `window`. */
function createClock(): Clock {
  let nextHandle = 1;
  const intervals = new Map<number, TimedHandler>();
  const delays = new Map<number, TimedHandler>();
  return {
    timers: {
      setInterval(handler, ms) {
        const handle = nextHandle;
        nextHandle += 1;
        intervals.set(handle, { handler, ms });
        return handle;
      },
      clearInterval(handle) {
        intervals.delete(handle);
      },
      setTimeout(handler, ms) {
        const handle = nextHandle;
        nextHandle += 1;
        delays.set(handle, { handler, ms });
        return handle;
      },
      clearTimeout(handle) {
        delays.delete(handle);
      },
    },
    async tick() {
      for (const entry of [...intervals.values()]) {
        await entry.handler();
      }
    },
    async fireDelays() {
      const pending = [...delays.values()];
      delays.clear();
      for (const entry of pending) {
        await entry.handler();
      }
    },
    intervalCount: () => intervals.size,
    delayCount: () => delays.size,
    intervalPeriods: () => [...intervals.values()].map((entry) => entry.ms),
    delayPeriods: () => [...delays.values()].map((entry) => entry.ms),
  };
}

interface Invocation {
  readonly cmd: string;
  readonly args: Record<string, unknown> | undefined;
}

/**
 * Stubs the Tauri IPC boundary the way the real webview presents it.
 *
 * `metadata.currentWindow.label` is what `getCurrentWindow()` reads, so a page that closed itself
 * any other way would fail the close assertions below.
 */
function installTauriStub(): Invocation[] {
  const invocations: Invocation[] = [];
  const internals = {
    invoke: async (cmd: string, args?: Record<string, unknown>) => {
      invocations.push({ cmd, args });
      return null;
    },
    metadata: {
      currentWindow: { label: "confirm" },
      currentWebview: { label: "confirm", windowLabel: "confirm" },
    },
  };
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = internals;
  return invocations;
}

interface Call {
  readonly url: string;
  readonly method: string;
  readonly body: string | undefined;
}

interface Sidecar {
  readonly calls: Call[];
  readonly state: {
    requests: PendingRequest[];
    available: boolean;
    detail: string | null;
    /** `false` makes `GET /control/pending` fail the way a refused socket does. */
    online: boolean;
    decisionStatus: number;
    decisionBody: unknown;
    /** `true` makes the decision POST reject the way a lost reply does. */
    decisionThrows: boolean;
  };
  readonly deps: ConfirmApiDeps;
}

/** A loopback sidecar that answers from mutable state, so a test can move the queue. */
function createSidecar(): Sidecar {
  const calls: Call[] = [];
  const state: Sidecar["state"] = {
    requests: [REQUEST, NEWER],
    available: true,
    detail: null,
    online: true,
    decisionStatus: 200,
    decisionBody: { requestId: REQUEST.requestId, decision: "approved", resolved: true },
    decisionThrows: false,
  };
  const fetch: ConfirmFetchLike = async (input, init) => {
    calls.push({ url: input, method: init?.method ?? "GET", body: init?.body });
    if (input.endsWith("/control/pending")) {
      if (!state.online) {
        throw new Error("connection refused");
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          available: state.available,
          detail: state.detail,
          requests: state.requests,
        }),
      };
    }
    if (state.decisionThrows) {
      throw new Error("reset by peer");
    }
    return {
      ok: state.decisionStatus >= 200 && state.decisionStatus < 300,
      status: state.decisionStatus,
      json: async () => state.decisionBody,
    };
  };
  return { calls, state, deps: { discoverPort: async () => 41234, fetch } };
}

function must<T extends Element>(value: T | null, what: string): T {
  if (value === null) {
    throw new Error(`${what} was not rendered`);
  }
  return value;
}

function textOf(id: string): string {
  return must(document.getElementById(id), `#${id}`).textContent ?? "";
}

function chips(): string[] {
  const list = must(document.getElementById(CONFIRM_CAPABILITIES_ID), "the capability chips");
  return Array.from(list.querySelectorAll("li")).map((item) => item.textContent ?? "");
}

function buttonOf(id: string): HTMLButtonElement {
  return must(document.getElementById(id) as HTMLButtonElement | null, `#${id}`);
}

function click(id: string): void {
  buttonOf(id).dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
}

/**
 * Drains microtasks until `predicate` holds.
 *
 * Every stub here resolves without a macrotask, so the page's awaits settle in microtasks; a real
 * timer would make this fail loudly instead of hanging, which is the point of not using one.
 */
async function settleUntil(predicate: () => boolean, description: string): Promise<void> {
  for (let turn = 0; turn < 200; turn += 1) {
    if (predicate()) {
      return;
    }
    await Promise.resolve();
  }
  throw new Error(`the page never ${description}`);
}

function closed(invocations: Invocation[]): boolean {
  return invocations.some((invocation) => invocation.cmd === "plugin:window|close");
}

async function mount(deps: ConfirmApiDeps, clock: Clock): Promise<HTMLElement> {
  const root = must(document.getElementById(CONFIRM_ROOT_ID), `#${CONFIRM_ROOT_ID}`) as HTMLElement;
  await mountConfirmPage(root, { api: deps, timers: clock.timers });
  return root;
}

/**
 * True once the page has latched an outcome and is waiting for the queue to drop the id.
 *
 * The poll starts at mount (SP-8 1.4), so "an interval exists" no longer says a click was
 * processed — the status line is what proves the POST's answer landed.
 */
function settled(): boolean {
  return textOf(CONFIRM_STATUS_ID).includes("leave the queue");
}

beforeEach(() => {
  document.body.innerHTML = `<div id="${CONFIRM_ROOT_ID}"></div>`;
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("the decision page", () => {
  it("renders the oldest request: its tool, summary, capability chips and task id", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    installTauriStub();

    const root = await mount(sidecar.deps, clock);

    expect(textOf(CONFIRM_TOOL_ID)).toBe("input.send");
    expect(textOf(CONFIRM_SUMMARY_ID)).toBe("Type the invoice total into Notepad");
    expect(chips()).toEqual(["input.send", "uia.act"]);
    expect(textOf(CONFIRM_TASK_ID)).toBe("task-7");
    // The second request is queued, not drawn: one window asks one question.
    expect(root.textContent).not.toContain("Click Save");
    expect(root.textContent).toContain("Allice is asking to use your computer");
  });

  it("gives Deny the keyboard focus, so the safe answer is the one Enter reaches", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    installTauriStub();

    await mount(sidecar.deps, clock);

    expect(buttonOf(CONFIRM_APPROVE_ID).textContent).toBe("Approve");
    expect(buttonOf(CONFIRM_DENY_ID).textContent).toBe("Deny");
    expect(document.activeElement).toBe(buttonOf(CONFIRM_DENY_ID));
  });

  it("approves: posts the verb once, then polls the queue every second", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(settled, "latch the recorded approval");

    expect(sidecar.calls.at(-1)).toEqual({
      url: "http://127.0.0.1:41234/control/requests/req-1",
      method: "POST",
      body: JSON.stringify({ decision: "approve" }),
    });
    expect(clock.intervalPeriods()).toEqual([POLL_INTERVAL_MS]);
    expect(POLL_INTERVAL_MS).toBe(1000);
    expect(textOf(CONFIRM_STATUS_ID)).toContain("Approved");
    expect(textOf(CONFIRM_STATUS_ID)).toContain("waiting for the request to leave the queue");
    // A recorded answer is terminal: both buttons are dead from here on.
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);
    // The request is still in the queue, so nothing closes yet.
    expect(closed(invocations)).toBe(false);
  });

  it("latches a recorded answer: a second click and a later poll cannot re-enable the buttons", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(settled, "latch the recorded approval");
    const posts = sidecar.calls.filter((call) => call.method === "POST").length;

    // A second click while the request is still (briefly) listed is a no-op: no second POST.
    click(CONFIRM_DENY_ID);
    await Promise.resolve();
    expect(sidecar.calls.filter((call) => call.method === "POST")).toHaveLength(posts);
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);

    // A poll that still sees the request must not revive the surface either.
    await clock.tick();
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);
    expect(closed(invocations)).toBe(false);
  });

  it("denies with the same lifecycle", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    installTauriStub();
    sidecar.state.decisionBody = {
      requestId: REQUEST.requestId,
      decision: "denied",
      resolved: true,
    };
    await mount(sidecar.deps, clock);

    click(CONFIRM_DENY_ID);
    await settleUntil(settled, "latch the recorded refusal");

    expect(sidecar.calls.at(-1)).toEqual({
      url: "http://127.0.0.1:41234/control/requests/req-1",
      method: "POST",
      body: JSON.stringify({ decision: "deny" }),
    });
    expect(textOf(CONFIRM_STATUS_ID)).toContain("Denied");
  });

  it("closes itself when its requestId leaves the queue", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(settled, "latch the recorded approval");

    // The gate concluded: the request is gone, and a newer one is already waiting. This window's
    // question is over — closing is the only correct outcome.
    sidecar.state.requests = [NEWER];
    await clock.tick();

    expect(closed(invocations)).toBe(true);
    expect(invocations.at(-1)).toEqual({
      cmd: "plugin:window|close",
      args: { label: "confirm" },
    });
    expect(clock.intervalCount()).toBe(0);
  });

  it("watches the queue from mount: a request that expires unanswered closes the window", async () => {
    // The SP-8 gate's live measurement: a request was raised, nobody answered, the gate's 90 s
    // expired it — and the window stayed on screen with both answers live, having never re-read
    // `GET /control/pending`. A request that leaves the queue unanswered is as terminal as an
    // answered one, so the page must already be watching before the first click.
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.requests = [REQUEST];

    await mount(sidecar.deps, clock);

    expect(clock.intervalPeriods()).toEqual([POLL_INTERVAL_MS]);

    // The gate concluded the request without an answer: it is gone from the queue.
    sidecar.state.requests = [];
    await clock.tick();

    expect(closed(invocations)).toBe(true);
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);
    // Nothing was ever posted: the person made no choice, and a click must not be invented here.
    expect(sidecar.calls.every((call) => call.method === "GET")).toBe(true);
    expect(clock.intervalCount()).toBe(0);
  });

  it("adopts a request raised while its own question disappeared, so the new id is the one answered", async () => {
    // The risk the gate named: a window opened for request A, A expires, request B is raised and
    // `show_confirm` only focuses the window that is already open. The page therefore has to move
    // itself onto B — answering A's dead id would leave B unanswered forever.
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.requests = [REQUEST];

    await mount(sidecar.deps, clock);
    expect(textOf(CONFIRM_TOOL_ID)).toBe("input.send");

    // A expired unanswered; B is now the only live request.
    sidecar.state.requests = [NEWER];
    await clock.tick();

    expect(closed(invocations)).toBe(false);
    expect(textOf(CONFIRM_TOOL_ID)).toBe("uia.act");
    expect(textOf(CONFIRM_SUMMARY_ID)).toBe("Click Save");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(false);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(false);
    expect(document.activeElement).toBe(buttonOf(CONFIRM_DENY_ID));

    click(CONFIRM_APPROVE_ID);
    await settleUntil(
      () => sidecar.calls.some((call) => call.method === "POST"),
      "post the answer",
    );

    // The answer is for the request that is actually waiting, not the one this window opened with.
    expect(sidecar.calls.at(-1)).toEqual({
      url: "http://127.0.0.1:41234/control/requests/req-2",
      method: "POST",
      body: JSON.stringify({ decision: "approve" }),
    });
  });

  it("keeps an unanswered, still-live request answerable across polls", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.requests = [REQUEST];

    await mount(sidecar.deps, clock);
    await clock.tick();
    await clock.tick();

    expect(closed(invocations)).toBe(false);
    expect(textOf(CONFIRM_TOOL_ID)).toBe("input.send");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(false);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(false);
  });

  it("does not close an unanswered question over a queue it could not read", async () => {
    // A poll that fails proves nothing about the request: closing then would silently drop a
    // question that may still be waiting for exactly this answer.
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.requests = [REQUEST];

    await mount(sidecar.deps, clock);
    sidecar.state.online = false;
    await clock.tick();

    expect(closed(invocations)).toBe(false);
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(false);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(false);
  });

  it("treats a 409 as already answered instead of an error, then closes when the id is gone", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionStatus = 409;
    sidecar.state.decisionBody = { detail: "request req-1 was already decided or has expired" };
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(settled, "latch a 409 as already answered");

    expect(textOf(CONFIRM_STATUS_ID)).toContain("already answered");
    expect(textOf(CONFIRM_STATUS_ID)).not.toContain("already decided or has expired");
    // 409 is terminal too: the request is over, so both buttons are dead.
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);

    sidecar.state.requests = [];
    await clock.tick();

    expect(closed(invocations)).toBe(true);
  });

  it("treats a 404 as terminal: the request is gone, so both buttons die for good", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionStatus = 404;
    sidecar.state.decisionBody = { detail: "request req-1 is not pending" };
    await mount(sidecar.deps, clock);
    // A 404 means *this* id is not pending; a newer request may still be queued and must not
    // make the page think its own question is still open.
    sidecar.state.requests = [NEWER];

    click(CONFIRM_APPROVE_ID);
    await settleUntil(
      () => textOf(CONFIRM_STATUS_ID).includes("no longer pending"),
      "latch a 404 as terminal",
    );

    expect(textOf(CONFIRM_STATUS_ID)).toContain("no longer pending");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);

    // A second click cannot revive it or send another answer.
    const posts = sidecar.calls.filter((call) => call.method === "POST").length;
    click(CONFIRM_DENY_ID);
    await Promise.resolve();
    expect(sidecar.calls.filter((call) => call.method === "POST")).toHaveLength(posts);

    await clock.tick();
    expect(closed(invocations)).toBe(true);
  });

  it("treats a lost reply as terminal when the queue proves the answer was recorded", async () => {
    // The GR-030 shape: the sidecar recorded the decision but the reply never reached the page.
    // The request is gone from the queue, so the page must latch instead of offering a second
    // answer that can only be a 409.
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionThrows = true;
    await mount(sidecar.deps, clock);
    sidecar.state.requests = [NEWER];

    click(CONFIRM_DENY_ID);
    await settleUntil(
      () => textOf(CONFIRM_STATUS_ID).includes("no longer pending"),
      "latch a lost reply as terminal",
    );

    expect(textOf(CONFIRM_STATUS_ID)).toContain("no longer pending");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(true);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);

    const posts = sidecar.calls.filter((call) => call.method === "POST").length;
    click(CONFIRM_APPROVE_ID);
    await Promise.resolve();
    expect(sidecar.calls.filter((call) => call.method === "POST")).toHaveLength(posts);

    await clock.tick();
    expect(closed(invocations)).toBe(true);
  });

  it("keeps a real transport failure retryable while the request is still queued", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionThrows = true;
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(
      () => textOf(CONFIRM_STATUS_ID).includes("reset by peer"),
      "draw the transport failure",
    );

    expect(textOf(CONFIRM_STATUS_ID)).toContain("reset by peer");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(false);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(false);
    // Nothing is proven, so the window stays and the queue is watched for a late answer.
    expect(clock.delayCount()).toBe(0);
    expect(closed(invocations)).toBe(false);

    // Usable means usable: the second attempt goes through and latches.
    sidecar.state.decisionThrows = false;
    sidecar.state.decisionStatus = 200;
    sidecar.state.decisionBody = {
      requestId: REQUEST.requestId,
      decision: "denied",
      resolved: true,
    };
    click(CONFIRM_DENY_ID);
    await settleUntil(() => textOf(CONFIRM_STATUS_ID).includes("Denied"), "accept a retry");
    expect(sidecar.calls.at(-1)?.body).toBe(JSON.stringify({ decision: "deny" }));
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(true);
  });

  it("shows 'Nothing to confirm' and closes itself after 1.5 s", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.requests = [];

    const root = await mount(sidecar.deps, clock);

    expect(must(root.querySelector("h1"), "the empty heading").textContent).toBe(
      NOTHING_TO_CONFIRM,
    );
    expect(NOTHING_TO_CONFIRM).toBe("Nothing to confirm");
    expect(document.getElementById(CONFIRM_APPROVE_ID)).toBeNull();
    expect(clock.delayPeriods()).toEqual([1500]);
    expect(EMPTY_CLOSE_DELAY_MS).toBe(1500);
    expect(closed(invocations)).toBe(false);

    await clock.fireDelays();

    expect(closed(invocations)).toBe(true);
    expect(invocations.at(-1)?.args).toEqual({ label: "confirm" });
    expect(clock.delayCount()).toBe(0);
  });

  it("says the confirmation service is unreachable instead of pretending the queue is empty", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.online = false;

    const root = await mount(sidecar.deps, clock);

    expect(root.textContent).not.toContain(NOTHING_TO_CONFIRM);
    expect(must(root.querySelector("h1"), "the unavailable heading").textContent).toBe(
      "Confirmations are unavailable",
    );
    expect(root.textContent).toContain("connection refused");
    // No self-close: the action may still be waiting, and the reason has to stay readable.
    expect(clock.delayCount()).toBe(0);
    expect(closed(invocations)).toBe(false);
  });
});
