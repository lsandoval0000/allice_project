// @vitest-environment happy-dom
/**
 * The chat window's task panel (SP-6 node 2.4 c–f).
 *
 * The panel is the *read-only* half of the confirmation channel: it mirrors a control task and the
 * question that is waiting, and it points at the confirm window. These tests pin three things a
 * reviewer cannot see from a screenshot:
 *
 * * the slot is reserved by `mountChat` (empty and hidden) and `mountChat` still returns the list;
 * * every render path is text-only and keyed to the task the panel saw start;
 * * the only thing the panel can do to the decision channel is *raise the window* — it holds no
 *   client that could answer, which is why `FakeBackend.postChat` throws if anything ever posts.
 *
 * `renderTaskEvent` is driven directly for the rendering cases and through `attachBackend` for the
 * wiring ones, so a name that is subscribed but never rendered (or the reverse) fails here.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  BackendStatus,
  ChatEventName,
  ChatEventPayloads,
  SupervisorStatus,
} from "../../shared/api";
import { attachBackend, type ChatBackend, MESSAGE_LIST_ID, mountChat } from "./chat";
import {
  attachTaskPanel,
  INTERRUPTED_DETAIL,
  markInterrupted,
  PENDING_PERMISSION_TEXT,
  renderTaskEvent,
  TASK_PANEL_ID,
  type TaskBackend,
} from "./taskPanel";

/** Minimal in-memory backend: it records subscriptions and lets a test push any event. */
class FakeBackend implements ChatBackend {
  readonly subscribed: ChatEventName[] = [];
  current: BackendStatus = { state: "connected", port: 4321, detail: null };

  private readonly listeners = new Map<
    ChatEventName,
    Set<(payload: ChatEventPayloads[ChatEventName]) => void>
  >();

  private readonly statusListeners = new Set<(status: BackendStatus) => void>();

  private readonly supervisorListeners = new Set<(status: SupervisorStatus) => void>();

  connect(): Promise<void> {
    return Promise.resolve();
  }

  status(): BackendStatus {
    return this.current;
  }

  on<E extends ChatEventName>(
    event: E,
    handler: (payload: ChatEventPayloads[E]) => void,
  ): () => void {
    this.subscribed.push(event);
    const listeners =
      this.listeners.get(event) ?? new Set<(payload: ChatEventPayloads[ChatEventName]) => void>();
    const stored = handler as (payload: ChatEventPayloads[ChatEventName]) => void;
    listeners.add(stored);
    this.listeners.set(event, listeners);
    return () => {
      listeners.delete(stored);
    };
  }

  onStatus(handler: (status: BackendStatus) => void): () => void {
    this.statusListeners.add(handler);
    return () => {
      this.statusListeners.delete(handler);
    };
  }

  onSupervisor(handler: (status: SupervisorStatus) => void): () => void {
    this.supervisorListeners.add(handler);
    return () => {
      this.supervisorListeners.delete(handler);
    };
  }

  /** The panel is not allowed to answer a request; this throws if anyone tries. */
  postChat(): Promise<{ turnId: string }> {
    throw new Error("the chat task panel must never post a decision");
  }

  emit<E extends ChatEventName>(event: E, payload: ChatEventPayloads[E]): void {
    for (const listener of [...(this.listeners.get(event) ?? [])]) {
      listener(payload);
    }
  }

  /** One raw `allice://sidecar-state` frame, as the Rust supervisor publishes it. */
  emitSupervisor(status: SupervisorStatus): void {
    for (const handler of [...this.supervisorListeners]) {
      handler(status);
    }
  }

  /** One transport state change; `port` is the one the client is talking to afterwards. */
  setTransport(state: BackendStatus["state"], port: number | null): void {
    this.current = { state, port, detail: null };
    for (const handler of [...this.statusListeners]) {
      handler(this.current);
    }
  }
}

/** The panel only ever receives `Pick<BackendClient, "on" | "status">`; this proves it. */
const panelBackend: TaskBackend = new FakeBackend();

/**
 * `TaskBackend` is a `Pick`, so the panel cannot even *name* `postChat`. This alias is `true` today
 * and becomes `false` the moment somebody widens the seam to a write path — at which point the
 * assignment in the test below stops compiling.
 */
type PanelSeamCannotWrite = Extract<keyof TaskBackend, "postChat"> extends never ? true : false;

const flush = (): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, 0);
  });

async function until(predicate: () => boolean, label: string): Promise<void> {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (predicate()) {
      return;
    }
    await flush();
  }
  throw new Error(`timed out waiting for ${label}`);
}

interface Invocation {
  readonly cmd: string;
  readonly args: Record<string, unknown> | undefined;
}

/** Stubs the Tauri IPC boundary the way the webview presents it. */
function installTauriStub(options: { fail?: boolean } = {}): Invocation[] {
  const invocations: Invocation[] = [];
  const internals = {
    invoke: async (cmd: string, args?: Record<string, unknown>) => {
      if (options.fail === true) {
        throw new Error(`command ${cmd} is not allowed`);
      }
      invocations.push({ cmd, args });
      return null;
    },
  };
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = internals;
  return invocations;
}

function rootOrThrow(): HTMLElement {
  const root = document.getElementById("app");
  if (root === null) {
    throw new Error("test setup lost #app");
  }
  return root;
}

function panelOf(root: ParentNode): HTMLElement {
  const panel = root.querySelector<HTMLElement>(`#${TASK_PANEL_ID}`);
  if (panel === null) {
    throw new Error("the task panel is not mounted");
  }
  return panel;
}

function steps(panel: HTMLElement): HTMLElement[] {
  return [...panel.querySelectorAll<HTMLElement>(".task-panel__step")];
}

function detailsOf(panel: HTMLElement): HTMLDetailsElement {
  const details = panel.querySelector<HTMLDetailsElement>("details.task-panel__details");
  if (details === null) {
    throw new Error("the panel has no details element");
  }
  return details;
}

const STARTED = { taskId: "task-1", text: "open notepad and type hola" } as const;

const REQUEST = {
  requestId: "req-1",
  taskId: "task-1",
  tool: "run_shell",
  summary: "run_shell cmdlet=Get-Process",
  capabilities: ["uia", "process-control"],
  expiresAt: 1_793_000_000,
} as const;

beforeEach(() => {
  document.body.innerHTML = '<div id="app"></div>';
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("mountChat slot (2.4 c)", () => {
  it("reserves an empty, hidden panel between the header and the message list", () => {
    const root = rootOrThrow();
    const list = mountChat(root);
    const panel = panelOf(root);

    expect(panel.tagName).toBe("SECTION");
    expect(panel.className).toBe("task-panel");
    expect(panel.hidden).toBe(true);
    // Nothing is rendered until a task starts: the panel is a slot, not a placeholder.
    expect(panel.children).toHaveLength(0);
    expect(root.querySelector(".chat__header")?.nextElementSibling).toBe(panel);
    // SP-7 node 4.2 reserves the proposal-card slot directly after the panel, so the panel is still
    // immediately below the header and the message list is still the only scrollable region.
    expect(panel.nextElementSibling?.id).toBe("proposal-cards");
    expect(panel.nextElementSibling?.nextElementSibling).toBe(list);

    // The mount contract is unchanged, and the first button in the window is still Send (the
    // shell tests read it that way; a collapsed header must not smuggle a button in).
    expect(list.id).toBe(MESSAGE_LIST_ID);
    expect(root.querySelector("button")?.textContent).toBe("Send");
  });

  it("keeps rendering into the list it returned when the panel appears", () => {
    const root = rootOrThrow();
    const list = mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    expect(panelOf(root).hidden).toBe(false);
    expect(list.querySelectorAll(".message")).toHaveLength(0);
    expect(list.querySelector("[data-chat-empty]")).not.toBeNull();
  });
});

describe("task rendering (2.4 d)", () => {
  it("starts collapsed with the task text and a zero step count", () => {
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    const panel = panelOf(root);
    expect(panel.dataset.taskId).toBe("task-1");
    expect(panel.dataset.state).toBe("running");
    expect(panel.querySelector(".task-panel__text")?.textContent).toBe(STARTED.text);
    expect(panel.querySelector(".task-panel__count")?.textContent).toBe("0 steps");
    expect(detailsOf(panel).open).toBe(false);
  });

  it("appends one row per step as `index · tool · target · status`", () => {
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    renderTaskEvent(root, "task.step", {
      taskId: "task-1",
      index: 1,
      tool: "uia_focus",
      target: "Notepad",
      status: "ok",
    });
    renderTaskEvent(root, "task.step", {
      taskId: "task-1",
      index: 2,
      tool: "uia_set_text",
      target: "hola.txt",
      status: "ok",
    });
    renderTaskEvent(root, "task.step", {
      taskId: "task-1",
      index: 3,
      tool: "uia_click",
      target: "Save",
      status: "denied",
      detail: "the person refused this step",
    });

    const panel = panelOf(root);
    const rows = steps(panel);
    expect(rows).toHaveLength(3);
    expect(rows.map((row) => row.querySelector(".task-panel__line")?.textContent)).toEqual([
      "1 · uia_focus · Notepad · ok",
      "2 · uia_set_text · hola.txt · ok",
      "3 · uia_click · Save · denied",
    ]);
    expect(rows[2]?.dataset.status).toBe("denied");
    // The reason is shown below the row, not folded into the line the row's shape promises.
    expect(rows[2]?.querySelector(".task-panel__detail")?.textContent).toBe(
      "the person refused this step",
    );
    expect(panel.querySelector(".task-panel__count")?.textContent).toBe("3 steps");
  });

  it("ignores anything for a task it did not see start", () => {
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    renderTaskEvent(root, "task.step", {
      taskId: "task-2",
      index: 1,
      tool: "uia_focus",
      target: "Notepad",
      status: "ok",
    });
    renderTaskEvent(root, "task.done", { taskId: "task-2", ok: true, steps: 1 });

    const panel = panelOf(root);
    expect(steps(panel)).toHaveLength(0);
    expect(panel.dataset.state).toBe("running");
    expect(panel.querySelector(".task-panel__footer")).toBeNull();
  });

  it("closes the task with a terminal line on done, stopped short and error", () => {
    const root = rootOrThrow();
    mountChat(root);

    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "task.step", {
      taskId: "task-1",
      index: 1,
      tool: "uia_set_text",
      target: "hola.txt",
      status: "ok",
    });
    renderTaskEvent(root, "task.done", { taskId: "task-1", ok: true, steps: 1 });

    let panel = panelOf(root);
    expect(panel.dataset.state).toBe("done");
    expect(panel.querySelector(".task-panel__count")?.textContent).toBe("1 step");
    expect(panel.querySelector(".task-panel__footer")?.textContent).toBe("Done — 1 step");

    renderTaskEvent(root, "task.started", { taskId: "task-3", text: "close the window" });
    renderTaskEvent(root, "task.done", { taskId: "task-3", ok: false, steps: 2 });

    panel = panelOf(root);
    expect(panel.dataset.state).toBe("stopped");
    expect(panel.querySelector(".task-panel__footer")?.textContent).toBe("Stopped short — 2 steps");

    renderTaskEvent(root, "task.started", { taskId: "task-4", text: "type in the editor" });
    renderTaskEvent(root, "task.error", { taskId: "task-4", detail: "no window matched" });

    panel = panelOf(root);
    expect(panel.dataset.state).toBe("error");
    expect(panel.querySelector(".task-panel__footer")?.textContent).toBe(
      "Failed — no window matched",
    );
    // A new task starts clean: the previous terminal line does not leak into it.
    expect(panel.querySelector(".task-panel__count")?.textContent).toBe("0 steps");
  });

  it("stops accepting steps once the task is over, and keeps the first ending", () => {
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "task.error", { taskId: "task-1", detail: "the sidecar stopped" });

    renderTaskEvent(root, "task.step", {
      taskId: "task-1",
      index: 1,
      tool: "uia_focus",
      target: "Notepad",
      status: "ok",
    });
    renderTaskEvent(root, "task.done", { taskId: "task-1", ok: true, steps: 3 });

    const panel = panelOf(root);
    expect(steps(panel)).toHaveLength(0);
    expect(panel.dataset.state).toBe("error");
    expect(panel.querySelector(".task-panel__footer")?.textContent).toBe(
      "Failed — the sidecar stopped",
    );
  });
});

describe("read-only permission row (2.4 d, f)", () => {
  it("draws the waiting row, expands it, and raises the confirmation window", async () => {
    const invocations = installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    renderTaskEvent(root, "permission.request", REQUEST);
    await until(() => invocations.length === 1, "show_confirm");

    const panel = panelOf(root);
    const row = panel.querySelector<HTMLElement>(".task-panel__permission");
    expect(row).not.toBeNull();
    expect(row?.dataset.requestId).toBe("req-1");
    expect(detailsOf(panel).open).toBe(true);
    expect(invocations.map((call) => call.cmd)).toEqual(["show_confirm"]);
    // No Approve / Deny here: the confirm window is the one decision surface (R-009).
    expect(row?.textContent).not.toMatch(/approve|deny/i);
    expect(row?.querySelectorAll("button")).toHaveLength(1);
    expect(row?.querySelector("button")?.textContent).toBe("Review");
  });

  it("shows the panel-safe summary and nothing else from the payload", () => {
    installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "permission.request", REQUEST);

    const row = panelOf(root).querySelector<HTMLElement>(".task-panel__permission");
    // Exactly: the summary, the pinned waiting copy, the button label. Capabilities, expiry and
    // ids are not rendered — the panel mirrors the redacted line, never the raw request.
    expect(row?.textContent).toBe(`${REQUEST.summary}${PENDING_PERMISSION_TEXT}Review`);
    expect(row?.textContent).not.toContain("uia");
    expect(row?.textContent).not.toContain("process-control");
    expect(row?.textContent).not.toContain("1793000000");
  });

  it("does not draw the row twice for a replayed announcement", async () => {
    const invocations = installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "permission.request", REQUEST);
    renderTaskEvent(root, "permission.request", REQUEST);

    await until(() => invocations.length === 2, "both announcements");
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(1);
  });

  it("removes the row when the request is resolved", () => {
    installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "permission.request", REQUEST);

    renderTaskEvent(root, "permission.resolved", {
      requestId: "req-1",
      taskId: "task-1",
      decision: "approved",
    });

    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(0);
  });

  it("raises the window even when the request belongs to another task", async () => {
    const invocations = installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    // A confirmation nobody is shown is a silent drop, so the window is raised regardless of
    // which task the panel happens to be drawing.
    renderTaskEvent(root, "permission.request", { ...REQUEST, taskId: "task-9" });

    await until(() => invocations.length === 1, "show_confirm");
    expect(invocations.map((call) => call.cmd)).toEqual(["show_confirm"]);
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(0);
  });

  it("re-opens the window from Review and posts nothing", async () => {
    const invocations = installTauriStub();
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);
    renderTaskEvent(root, "permission.request", REQUEST);
    await until(() => invocations.length === 1, "the first show_confirm");

    const button = panelOf(root).querySelector<HTMLButtonElement>(".task-panel__review");
    button?.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));

    await until(() => invocations.length === 2, "the second show_confirm");
    // Only the window: `FakeBackend.postChat` throws, and nothing here holds a sidecar client.
    expect(invocations.map((call) => call.cmd)).toEqual(["show_confirm", "show_confirm"]);
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(1);
  });

  it("logs a refused show_confirm instead of throwing", async () => {
    installTauriStub({ fail: true });
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const root = rootOrThrow();
    mountChat(root);
    renderTaskEvent(root, "task.started", STARTED);

    expect(() => {
      renderTaskEvent(root, "permission.request", REQUEST);
    }).not.toThrow();
    await until(() => errors.mock.calls.length > 0, "the logged failure");

    expect(errors.mock.calls[0]?.[0]).toBe("[allice] the confirmation window could not be opened");
    // The row is still drawn: the request is visible, and Review can try again.
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(1);
  });
});

describe("wiring (2.4 e)", () => {
  const CONTROL_NAMES: readonly ChatEventName[] = [
    "task.started",
    "task.step",
    "task.done",
    "task.error",
    "permission.request",
    "permission.resolved",
  ];

  it("binds all six names through attachBackend and releases them on detach", async () => {
    const invocations = installTauriStub();
    const backend = new FakeBackend();
    const root = rootOrThrow();
    mountChat(root, { backend });

    const detach = attachBackend(root, backend);
    const subscribed = backend.subscribed.filter((name) =>
      CONTROL_NAMES.some((control) => control === name),
    );
    expect(subscribed).toEqual(CONTROL_NAMES);

    backend.emit("task.started", STARTED);
    backend.emit("task.step", {
      taskId: "task-1",
      index: 1,
      tool: "uia_focus",
      target: "Notepad",
      status: "ok",
    });
    backend.emit("permission.request", REQUEST);
    await until(() => invocations.length === 1, "show_confirm through attachBackend");

    expect(panelOf(root).querySelectorAll(".task-panel__step")).toHaveLength(1);
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(1);

    detach();
    backend.emit("task.done", { taskId: "task-1", ok: true, steps: 1 });
    backend.emit("permission.request", { ...REQUEST, requestId: "req-2" });

    expect(panelOf(root).dataset.state).toBe("running");
    expect(panelOf(root).querySelectorAll(".task-panel__permission")).toHaveLength(1);
    expect(invocations).toHaveLength(1);
  });

  it("renders the same six names when a surface binds only the panel", async () => {
    const invocations = installTauriStub();
    const backend = new FakeBackend();
    const root = rootOrThrow();
    mountChat(root);

    const offs = attachTaskPanel(root, backend);
    expect(offs).toHaveLength(6);

    const panel = panelOf(root);
    const request = { ...REQUEST, requestId: "req-5", taskId: "task-5" };

    backend.emit("task.started", STARTED);
    backend.emit("task.step", {
      taskId: "task-1",
      index: 1,
      tool: "uia_focus",
      target: "Notepad",
      status: "ok",
    });
    backend.emit("task.done", { taskId: "task-1", ok: true, steps: 1 });
    expect(steps(panel)).toHaveLength(1);
    expect(panel.dataset.state).toBe("done");

    backend.emit("task.started", { taskId: "task-5", text: "close the window" });
    backend.emit("permission.request", request);
    await until(() => invocations.length === 1, "show_confirm");
    expect(panel.querySelectorAll(".task-panel__permission")).toHaveLength(1);

    backend.emit("permission.resolved", {
      requestId: "req-5",
      taskId: "task-5",
      decision: "denied",
    });
    expect(panel.querySelectorAll(".task-panel__permission")).toHaveLength(0);

    backend.emit("task.error", { taskId: "task-5", detail: "no window matched" });
    expect(panel.dataset.state).toBe("error");

    for (const off of offs) {
      off();
    }
  });

  it("receives a read-only seam, so it cannot answer a request", () => {
    // The type is the proof; the runtime line keeps the seam object honest too.
    const readOnly: PanelSeamCannotWrite = true;
    expect(readOnly).toBe(true);
    expect(typeof panelBackend.on).toBe("function");
    expect(typeof panelBackend.status).toBe("function");
  });
});

/**
 * A replaced sidecar ends the task as *interrupted* (SP-8 node 1.2).
 *
 * The measured defect (GR-032): the sidecar's interpreter was killed mid-task, the supervisor
 * restarted it on a new port, and the panel kept drawing the task as running — because no
 * `task.done` and no `task.error` can arrive from a process that no longer exists. These tests drive
 * the app's real wiring (`mountChat` + `attachBackend`) with a fake backend, so the subscription and
 * the rule are proven together, and they pin the four states apart: interrupted, not interrupted, a
 * task that started afterwards, and — the false positive node 1.5 measured — a live task that must
 * survive a transport blip on its own port.
 */
describe("a replaced sidecar interrupts the task (SP-8 1.2)", () => {
  const STEP = {
    taskId: "task-1",
    index: 1,
    tool: "uia.set_text",
    target: "hola.txt",
    status: "ok",
  } as const;

  interface MountedPanel {
    readonly root: HTMLElement;
    readonly backend: FakeBackend;
    readonly panel: HTMLElement;
  }

  function mounted(): MountedPanel {
    const root = rootOrThrow();
    const backend = new FakeBackend();
    mountChat(root, { backend });
    attachBackend(root, backend);
    return { root, backend, panel: panelOf(root) };
  }

  function footerOf(panel: HTMLElement): HTMLElement | null {
    return panel.querySelector<HTMLElement>(".task-panel__footer");
  }

  it("interrupted-on-new-port: a connected status on another port ends the task as unknown", () => {
    const { backend, panel } = mounted();
    backend.emit("task.started", STARTED);
    backend.emit("task.step", STEP);
    expect(steps(panel)).toHaveLength(1);
    // The port the task started under is recorded from the transport, not guessed.
    expect(panel.dataset.taskPort).toBe("4321");

    // GR-032's shape: the supervisor restarts on a new port. No terminal event ever follows.
    backend.emitSupervisor({
      state: "connected",
      port: 54751,
      restarts: 0,
      detail: "allice-core ready on 127.0.0.1:54751",
    });

    expect(panel.dataset.state).toBe("error");
    expect(footerOf(panel)?.textContent).toBe(`Interrupted — ${INTERRUPTED_DETAIL}`);
    expect(footerOf(panel)?.dataset.tone).toBe("stopped");
    // The copy rule: the outcome is unknown, never "failed".
    expect(footerOf(panel)?.textContent).not.toMatch(/failed/i);

    // A frame that was already in flight may not resurrect the dead task.
    backend.emit("task.step", { ...STEP, index: 2, target: "second.txt" });
    backend.emit("task.done", { taskId: "task-1", ok: true, steps: 2 });
    expect(steps(panel)).toHaveLength(1);
    expect(panel.dataset.state).toBe("error");
    expect(footerOf(panel)?.textContent).toBe(`Interrupted — ${INTERRUPTED_DETAIL}`);
  });

  it("reconnecting-same-port-is-not-interrupted: a reconnect on the task's own port changes nothing", () => {
    const { backend, panel } = mounted();
    backend.emit("task.started", STARTED);
    backend.emit("task.step", STEP);

    // Every status that does not prove a replacement: a retry in flight (no port at all), a
    // transient reconnect carrying the same port, and a fresh "starting".
    backend.emitSupervisor({
      state: "reconnecting",
      port: 4321,
      restarts: 1,
      detail: "restarting (1/3)",
    });
    backend.emitSupervisor({
      state: "starting",
      port: null,
      restarts: 1,
      detail: "starting allice-core",
    });
    backend.emitSupervisor({ state: "connected", port: 4321, restarts: 0, detail: "ready" });

    expect(panel.dataset.state).toBe("running");
    expect(footerOf(panel)).toBeNull();
    // The live task keeps accepting steps.
    backend.emit("task.step", { ...STEP, index: 2 });
    expect(steps(panel)).toHaveLength(2);
  });

  it("task-after-reconnect-paints: a task started on the new sidecar draws normally", () => {
    const { backend, panel } = mounted();
    backend.emit("task.started", STARTED);
    // The real sequence: the supervisor announces the restart with no port, then names the new one.
    backend.emitSupervisor({
      state: "reconnecting",
      port: null,
      restarts: 1,
      detail: "restarting (1/3)",
    });
    backend.emitSupervisor({ state: "connected", port: 54751, restarts: 0, detail: "ready" });
    expect(panel.dataset.state).toBe("error");

    // The transport re-handshakes on the replacement's port; the next task belongs to *it*, and the
    // restart evidence that ended the previous one must not carry over.
    backend.setTransport("connected", 54751);
    backend.emit("task.started", { taskId: "task-2", text: "save the file" });
    expect(panel.dataset.taskRestart).toBeUndefined();
    backend.emit("task.step", {
      taskId: "task-2",
      index: 1,
      tool: "uia.click",
      target: "Save",
      status: "ok",
    });
    backend.emit("task.done", { taskId: "task-2", ok: true, steps: 1 });

    expect(panel.dataset.taskId).toBe("task-2");
    expect(panel.dataset.state).toBe("done");
    expect(panel.dataset.taskPort).toBe("54751");
    expect(steps(panel)).toHaveLength(1);
    expect(footerOf(panel)?.textContent).toBe("Done — 1 step");
    expect(footerOf(panel)?.dataset.tone).toBe("done");
  });

  it("same-port-stream-blip-is-not-interrupted: a transport reconnect on the task's own port keeps it alive", () => {
    const { backend, panel } = mounted();
    backend.emit("task.started", STARTED);
    backend.emit("task.step", STEP);

    // Node 1.5's measured false positive: `api.ts` marks `reconnecting` on any stream or `/health`
    // error and re-handshakes on the same port with the process alive. A re-established stream is
    // not evidence of a replacement, so nothing may end — no footer, no `data-state="error"`.
    backend.setTransport("reconnecting", null);
    expect(panel.dataset.taskLink).toBe("down");
    expect(panel.dataset.state).toBe("running");

    backend.setTransport("connected", 4321);

    expect(panel.dataset.state).toBe("running");
    expect(panel.dataset.taskLink).toBe("up");
    expect(footerOf(panel)).toBeNull();
    // The live task is still live: the next step paints and the count keeps up.
    backend.emit("task.step", { ...STEP, index: 2 });
    expect(steps(panel)).toHaveLength(2);
    expect(panel.querySelector(".task-panel__count")?.textContent).toBe("2 steps");
  });

  it("interrupts on a re-established stream after an announced restart, even when the port was reused", () => {
    const { backend, panel } = mounted();
    backend.emit("task.started", STARTED);
    backend.emit("task.step", STEP);

    // The supervisor saw the process exit and said so with no port: the evidence a reused ephemeral
    // port cannot hide. The task is not ended yet — the replacement has to be seen first.
    backend.emitSupervisor({
      state: "reconnecting",
      port: null,
      restarts: 1,
      detail: "restarting (1/3)",
    });
    expect(panel.dataset.taskRestart).toBe("in-flight");
    expect(panel.dataset.state).toBe("running");

    backend.setTransport("reconnecting", null);
    backend.setTransport("connected", 4321);

    expect(panel.dataset.state).toBe("error");
    expect(footerOf(panel)?.textContent).toBe(`Interrupted — ${INTERRUPTED_DETAIL}`);
    expect(footerOf(panel)?.dataset.tone).toBe("stopped");
  });

  it("ends only a running task, and clears the questions it can no longer answer", () => {
    installTauriStub();
    const { root, backend, panel } = mounted();

    // Nothing running: there is nothing to interrupt, and no footer may appear.
    markInterrupted(root, INTERRUPTED_DETAIL);
    expect(panel.dataset.state).toBeUndefined();
    expect(footerOf(panel)).toBeNull();

    backend.emit("task.started", STARTED);
    backend.emit("permission.request", REQUEST);
    expect(panel.querySelectorAll(".task-panel__permission")).toHaveLength(1);

    markInterrupted(root, INTERRUPTED_DETAIL);
    // The sidecar that held the request is gone: the waiting row would send the person to a
    // question that no longer exists.
    expect(panel.querySelectorAll(".task-panel__permission")).toHaveLength(0);
    expect(panel.dataset.state).toBe("error");

    // The first ending wins; a second interruption cannot rewrite it.
    markInterrupted(root, "something else");
    expect(footerOf(panel)?.textContent).toBe(`Interrupted — ${INTERRUPTED_DETAIL}`);
  });
});
