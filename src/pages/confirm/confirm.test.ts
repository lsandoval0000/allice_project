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
    await settleUntil(() => clock.intervalCount() > 0, "start polling after an approval");

    expect(sidecar.calls.at(-1)).toEqual({
      url: "http://127.0.0.1:41234/control/requests/req-1",
      method: "POST",
      body: JSON.stringify({ decision: "approve" }),
    });
    expect(clock.intervalPeriods()).toEqual([POLL_INTERVAL_MS]);
    expect(POLL_INTERVAL_MS).toBe(1000);
    expect(textOf(CONFIRM_STATUS_ID)).toContain("Approved");
    expect(textOf(CONFIRM_STATUS_ID)).toContain("waiting for the request to leave the queue");
    // The request is still in the queue, so nothing closes yet.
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
    await settleUntil(() => clock.intervalCount() > 0, "start polling after a refusal");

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
    await settleUntil(() => clock.intervalCount() > 0, "start polling after an approval");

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

  it("treats a 409 as already answered instead of an error, then closes when the id is gone", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionStatus = 409;
    sidecar.state.decisionBody = { detail: "request req-1 was already decided or has expired" };
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(() => clock.intervalCount() > 0, "start polling after a 409");

    expect(textOf(CONFIRM_STATUS_ID)).toContain("already answered");
    expect(textOf(CONFIRM_STATUS_ID)).not.toContain("already decided or has expired");

    sidecar.state.requests = [];
    await clock.tick();

    expect(closed(invocations)).toBe(true);
  });

  it("keeps both buttons usable and never closes when the POST fails", async () => {
    const sidecar = createSidecar();
    const clock = createClock();
    const invocations = installTauriStub();
    sidecar.state.decisionStatus = 404;
    sidecar.state.decisionBody = { detail: "request req-1 is not pending" };
    await mount(sidecar.deps, clock);

    click(CONFIRM_APPROVE_ID);
    await settleUntil(
      () => textOf(CONFIRM_STATUS_ID).includes("not pending"),
      "draw the sidecar's detail",
    );

    expect(textOf(CONFIRM_STATUS_ID)).toBe("request req-1 is not pending");
    expect(buttonOf(CONFIRM_APPROVE_ID).disabled).toBe(false);
    expect(buttonOf(CONFIRM_DENY_ID).disabled).toBe(false);
    expect(clock.intervalCount()).toBe(0);
    expect(clock.delayCount()).toBe(0);
    expect(closed(invocations)).toBe(false);

    // Usable means usable: the second attempt goes through and starts the watch.
    sidecar.state.decisionStatus = 200;
    sidecar.state.decisionBody = {
      requestId: REQUEST.requestId,
      decision: "approved",
      resolved: true,
    };
    click(CONFIRM_DENY_ID);
    await settleUntil(() => clock.intervalCount() > 0, "accept a retry after a failed answer");
    expect(sidecar.calls.at(-1)?.body).toBe(JSON.stringify({ decision: "deny" }));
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
