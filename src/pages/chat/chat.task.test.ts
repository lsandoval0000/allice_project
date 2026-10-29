// @vitest-environment happy-dom
/**
 * The composer's task affordance (SP-6 node 5.4).
 *
 * A chat message and a computer task are two different requests, and the person chooses between
 * them explicitly: Enter (or Send) posts to `/chat`, Ctrl+Enter (or "Run as task") posts to
 * `/control/tasks`. These tests pin the four things a screenshot cannot:
 *
 * * the action is enabled only by a `/control/status` answer that says control is available, and
 *   the reason it is not is the sidecar's own wording (`5.4 c`);
 * * a refused start shows that wording verbatim in the *existing* panel, which is 2.4's, not a
 *   second one (`5.4 a`);
 * * the two keyboard paths produce two different requests and two differently labelled rows
 *   (`5.4 d`) — this is the test `5.4 (d)` asks for by name;
 * * the task's progress arrives on the six names 2.4 already binds, so this node adds no SSE
 *   event name and the panel needs no change to draw it (`5.4 b`).
 *
 * Both collaborators are fakes (`ChatBackend`, `ControlClient`), so no socket, model or timer is
 * real — `ControlClient` is exactly the seam the composer talks to. The affordance is driven the
 * way a person reaches it (`.click()` on the element, `keydown` on the textarea), never through
 * synthetic coordinates: WebView2 reports off-screen rects for layout elements, so a coordinate
 * based test would prove nothing about a reachable button.
 */

import { beforeEach, describe, expect, it } from "vitest";

import type {
  BackendStatus,
  ChatEventName,
  ChatEventPayloads,
  ChatHistoryEntry,
  ControlClient,
  ControlStatusSnapshot,
  ControlTaskStart,
} from "../../shared/api";
import { CHAT_EVENT_NAMES, CONTROL_OFFLINE_DETAIL } from "../../shared/api";
import {
  attachBackend,
  CHAT_ROW_LABEL,
  type ChatBackend,
  COMPOSER_ID,
  mountChat,
  startChat,
  TASK_ACTION_ID,
  TASK_ACTION_TEXT,
  TASK_NO_CLIENT_TEXT,
  TASK_ROW_LABEL,
  TASK_ROW_REFUSED_LABEL,
  TASK_STATE_ID,
} from "./chat";
import { TASK_PANEL_ID, TASK_REFUSED_HEADING } from "./taskPanel";

/** Minimal in-memory chat transport: records sends, records subscriptions, pushes events. */
class FakeBackend implements ChatBackend {
  readonly sent: Array<{ message: string; history: readonly ChatHistoryEntry[] }> = [];
  readonly subscribed: ChatEventName[] = [];
  current: BackendStatus = { state: "connected", port: 4321, detail: null };

  private readonly listeners = new Map<
    ChatEventName,
    Set<(payload: ChatEventPayloads[ChatEventName]) => void>
  >();

  private readonly statusListeners = new Set<(status: BackendStatus) => void>();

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

  setStatus(state: BackendStatus["state"]): void {
    this.current = { state, port: state === "connected" ? 4321 : null, detail: null };
    for (const handler of [...this.statusListeners]) {
      handler(this.current);
    }
  }

  postChat(message: string, history: readonly ChatHistoryEntry[]): Promise<{ turnId: string }> {
    this.sent.push({ message, history });
    return Promise.resolve({ turnId: `turn-${this.sent.length}` });
  }

  emit<E extends ChatEventName>(event: E, payload: ChatEventPayloads[E]): void {
    for (const listener of [...(this.listeners.get(event) ?? [])]) {
      listener(payload);
    }
  }
}

/** In-memory control channel: answers a scripted status and records every start. */
class FakeControl implements ControlClient {
  statusCalls = 0;
  readonly starts: string[] = [];
  statusReply: ControlStatusSnapshot = { available: true, enabled: true, detail: null };
  startReply: ControlTaskStart = { ok: true, available: true, taskId: "task-1", detail: null };
  startThrows: Error | null = null;

  async status(): Promise<ControlStatusSnapshot> {
    this.statusCalls += 1;
    return this.statusReply;
  }

  async startTask(text: string): Promise<ControlTaskStart> {
    this.starts.push(text);
    if (this.startThrows !== null) {
      throw this.startThrows;
    }
    return this.startReply;
  }
}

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

function rootOrThrow(): HTMLElement {
  const root = document.getElementById("app");
  if (root === null) {
    throw new Error("test setup lost #app");
  }
  return root;
}

interface Mounted {
  readonly root: HTMLElement;
  readonly backend: FakeBackend;
  readonly control: FakeControl;
}

/** Mounts the real shell with both fakes, exactly as `startChat` does for the app. */
function mount(): Mounted {
  const root = rootOrThrow();
  const backend = new FakeBackend();
  const control = new FakeControl();
  mountChat(root, { backend, control });
  attachBackend(root, backend);
  return { root, backend, control };
}

/** Shell-only mount: no control channel at all, the mode the DOM tests use. */
function mountWithoutControl(): HTMLElement {
  const root = rootOrThrow();
  mountChat(root, { backend: new FakeBackend() });
  return root;
}

function composerOf(root: HTMLElement): HTMLTextAreaElement {
  const composer = root.querySelector<HTMLTextAreaElement>(`#${COMPOSER_ID}`);
  if (composer === null) {
    throw new Error("composer not rendered");
  }
  return composer;
}

function taskActionOf(root: HTMLElement): HTMLButtonElement {
  const button = root.querySelector<HTMLButtonElement>(`#${TASK_ACTION_ID}`);
  if (button === null) {
    throw new Error("the task action is not rendered");
  }
  return button;
}

function taskStateOf(root: HTMLElement): HTMLElement {
  const state = root.querySelector<HTMLElement>(`#${TASK_STATE_ID}`);
  if (state === null) {
    throw new Error("the task availability line is not rendered");
  }
  return state;
}

function panelOf(root: HTMLElement): HTMLElement {
  const panel = root.querySelector<HTMLElement>(`#${TASK_PANEL_ID}`);
  if (panel === null) {
    throw new Error("the task panel is not mounted");
  }
  return panel;
}

/** One keydown on the composer, the way a real keystroke reaches it. */
function press(
  root: HTMLElement,
  init: { readonly ctrlKey?: boolean; readonly shiftKey?: boolean },
): void {
  composerOf(root).dispatchEvent(
    new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
      ...init,
    }),
  );
}

/** The composer takes the keyboard — a click, a tab, or the window coming back. */
function openComposer(root: HTMLElement): void {
  composerOf(root).dispatchEvent(new Event("focusin", { bubbles: true }));
}

function userRowsOf(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(".message[data-role='user']")];
}

beforeEach(() => {
  document.body.innerHTML = '<div id="app"></div>';
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("task action availability (5.4 c)", () => {
  it("disables the action and draws the sidecar's own reason while control is unavailable", async () => {
    const detail = "computer control is switched off in Settings";
    const root = rootOrThrow();
    const backend = new FakeBackend();
    const control = new FakeControl();
    control.statusReply = { available: false, enabled: false, detail };
    mountChat(root, { backend, control });
    attachBackend(root, backend);

    const button = taskActionOf(root);
    const state = taskStateOf(root);
    expect(button.textContent).toBe(TASK_ACTION_TEXT);
    expect(button.disabled).toBe(true);

    await until(() => state.textContent === detail, "the status detail");
    // Verbatim: not "task unavailable — …", because the sidecar already said what to change.
    expect(state.textContent).toBe(detail);
    expect(state.hidden).toBe(false);
    expect(state.dataset.state).toBe("unavailable");
    expect(root.querySelector("form")?.dataset.control).toBe("unavailable");
  });

  it("re-reads the status when the composer is opened, so a switch change needs no reload", async () => {
    const root = rootOrThrow();
    const backend = new FakeBackend();
    const control = new FakeControl();
    control.statusReply = {
      available: false,
      enabled: false,
      detail: "computer control is switched off in Settings",
    };
    mountChat(root, { backend, control });
    attachBackend(root, backend);

    const button = taskActionOf(root);
    const state = taskStateOf(root);
    await until(() => state.textContent.length > 0, "the first status read");
    expect(control.statusCalls).toBe(1);
    expect(button.disabled).toBe(true);

    // The person flips the switch in Settings and comes back; nothing reloads the window.
    control.statusReply = { available: true, enabled: true, detail: null };
    openComposer(root);

    await until(() => !button.disabled, "the second status read");
    expect(control.statusCalls).toBe(2);
    expect(state.hidden).toBe(true);
    expect(state.textContent).toBe("");
    expect(root.querySelector("form")?.dataset.control).toBe("available");
  });

  it("re-reads the status when the transport connects, so a boot race does not leave it off", async () => {
    const root = rootOrThrow();
    const backend = new FakeBackend();
    const control = new FakeControl();
    // The window mounted before the sidecar answered: the read that ran at mount said so.
    control.statusReply = { available: false, enabled: false, detail: CONTROL_OFFLINE_DETAIL };
    mountChat(root, { backend, control });
    attachBackend(root, backend);

    const button = taskActionOf(root);
    await until(() => taskStateOf(root).textContent === CONTROL_OFFLINE_DETAIL, "the first read");
    expect(button.disabled).toBe(true);

    control.statusReply = { available: true, enabled: true, detail: null };
    backend.setStatus("connected");

    await until(() => !button.disabled, "the status read on connect");
    expect(control.statusCalls).toBe(2);
  });

  it("starts nothing when Ctrl+Enter is pressed while control is unavailable", async () => {
    const root = rootOrThrow();
    const backend = new FakeBackend();
    const control = new FakeControl();
    control.statusReply = {
      available: false,
      enabled: false,
      detail: "computer control is switched off in Settings",
    };
    mountChat(root, { backend, control });
    attachBackend(root, backend);

    await until(() => taskStateOf(root).textContent.length > 0, "the status read");
    composerOf(root).value = "abre el bloc de notas";
    press(root, { ctrlKey: true });

    expect(control.starts).toEqual([]);
    expect(backend.sent).toEqual([]);
    expect(composerOf(root).value).toBe("abre el bloc de notas");
    expect(userRowsOf(root)).toHaveLength(0);
  });

  it("says why it cannot offer a task when the window has no control channel", () => {
    const root = mountWithoutControl();

    expect(taskActionOf(root).disabled).toBe(true);
    expect(taskStateOf(root).textContent).toBe(TASK_NO_CLIENT_TEXT);
    expect(root.querySelector("form")?.dataset.control).toBe("unavailable");
  });

  it("offers the action on the app's own entry point", async () => {
    const root = rootOrThrow();
    const backend = new FakeBackend();
    const control = new FakeControl();
    startChat(root, backend, control);

    await until(() => !taskActionOf(root).disabled, "the affordance to become available");
    composerOf(root).value = "abre el bloc de notas";
    press(root, { ctrlKey: true });
    expect(control.starts).toEqual(["abre el bloc de notas"]);
  });
});

describe("starting a task (5.4 a)", () => {
  it("posts the typed text and shows a refusal's detail verbatim in the existing panel", async () => {
    const { root, backend, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    const detail = "the planner has no model: no model provider is wired into this process";
    control.startReply = { ok: true, available: false, taskId: null, detail };
    const text = "abre el bloc de notas, escribe 'hola' y guárdalo como hola.txt";
    composerOf(root).value = text;
    taskActionOf(root).click();

    const refusal = () => panelOf(root).querySelector<HTMLElement>(".task-panel__refusal-detail");
    await until(() => refusal()?.textContent === detail, "the refusal detail");

    expect(control.starts).toEqual([text]);
    // A task is not a chat turn: nothing went to /chat.
    expect(backend.sent).toEqual([]);
    const panel = panelOf(root);
    expect(panel.hidden).toBe(false);
    expect(panel.dataset.state).toBe("refused");
    expect(panel.querySelector<HTMLElement>(".task-panel__refusal-heading")?.textContent).toBe(
      `${TASK_REFUSED_HEADING} — `,
    );
    // The row says it did not start; it may not claim to be running.
    const row = userRowsOf(root)[0];
    expect(row?.dataset.kind).toBe("task");
    expect(row?.querySelector(".message__kind")?.textContent).toBe(TASK_ROW_REFUSED_LABEL);
    expect(row?.querySelector(".message__kind--warn")).not.toBeNull();
    // The reason lives in the panel, not in a second, generic error bubble.
    expect(root.querySelector(".message--error")).toBeNull();
  });

  it("shows a transport failure's detail the same way", async () => {
    const { root, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    control.startReply = {
      ok: false,
      available: false,
      taskId: null,
      detail: "/control/tasks answered HTTP 500",
    };
    composerOf(root).value = "abre el bloc de notas";
    taskActionOf(root).click();

    const refusal = () => panelOf(root).querySelector<HTMLElement>(".task-panel__refusal-detail");
    await until(() => refusal()?.textContent === "/control/tasks answered HTTP 500", "the detail");
    expect(refusal()?.textContent).toBe("/control/tasks answered HTTP 500");
  });

  it("turns a rejected start into the panel's reason instead of an unhandled rejection", async () => {
    const { root, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    control.startThrows = new Error("the Allice sidecar is not answering yet");
    composerOf(root).value = "abre el bloc de notas";
    taskActionOf(root).click();

    const refusal = () => panelOf(root).querySelector<HTMLElement>(".task-panel__refusal-detail");
    await until(
      () => refusal()?.textContent === "the Allice sidecar is not answering yet",
      "the thrown detail",
    );
    expect(userRowsOf(root)[0]?.querySelector(".message__kind")?.textContent).toBe(
      TASK_ROW_REFUSED_LABEL,
    );
  });
});

describe("Enter vs Ctrl+Enter (5.4 d)", () => {
  it("sends chat on Enter and a task on Ctrl+Enter — two different requests", async () => {
    const { root, backend, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    // Before sending: the two actions are visible and named, not an invisible mode.
    expect(root.querySelector("button")?.textContent).toBe("Send");
    expect(taskActionOf(root).textContent).toBe(TASK_ACTION_TEXT);
    expect(
      root.querySelector(".composer__hint")?.textContent?.includes("Ctrl+Enter runs it as a task"),
    ).toBe(true);

    const composer = composerOf(root);
    composer.value = "hola";
    press(root, {});
    expect(backend.sent).toEqual([{ message: "hola", history: [] }]);
    expect(control.starts).toEqual([]);

    const taskText = "abre el bloc de notas y escribe hola";
    composer.value = taskText;
    press(root, { ctrlKey: true });
    // Two requests on two routes: the task did not go to /chat and vice versa.
    expect(control.starts).toEqual([taskText]);
    expect(backend.sent).toHaveLength(1);
    expect(composer.value).toBe("");

    // After sending: each row carries the tag of the request it made.
    const rows = userRowsOf(root);
    expect(rows.map((row) => row.dataset.kind)).toEqual(["chat", "task"]);
    expect(rows[0]?.querySelector(".message__kind")?.textContent).toBe(CHAT_ROW_LABEL);
    expect(rows[1]?.querySelector(".message__kind")?.textContent).toBe(TASK_ROW_LABEL);
  });

  it("keeps Shift+Enter and the Send button on the chat path", async () => {
    const { root, backend, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    const composer = composerOf(root);
    composer.value = "line";
    press(root, { shiftKey: true });
    expect(backend.sent).toEqual([]);
    expect(control.starts).toEqual([]);

    root
      .querySelector("form")
      ?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(backend.sent).toHaveLength(1);
    expect(control.starts).toEqual([]);
  });
});

describe("the task renders in 2.4's panel (5.4 b)", () => {
  it("draws the started task's steps on the names the panel already binds", async () => {
    const { root, backend, control } = mount();
    await until(() => !taskActionOf(root).disabled, "the action to become available");

    const text = "abre el bloc de notas y escribe hola";
    composerOf(root).value = text;
    press(root, { ctrlKey: true });
    await until(() => control.starts.length === 1, "the task start");
    // Everything below keys on the id the affordance's own POST returned: the panel is drawing
    // the task this composer started, not an unrelated one.
    const taskId = control.startReply.taskId ?? "";
    expect(taskId.length).toBeGreaterThan(0);

    // The sidecar announces and steps on the same six names 2.4 decodes; nothing new is needed.
    backend.emit("task.started", { taskId, text });
    backend.emit("task.step", {
      taskId,
      index: 1,
      tool: "app.launch",
      target: "notepad",
      status: "ok",
    });
    backend.emit("task.step", {
      taskId,
      index: 2,
      tool: "uia.set_text",
      target: "Document",
      status: "ok",
    });
    backend.emit("task.done", { taskId, ok: true, steps: 2 });

    const panel = panelOf(root);
    expect(panel.hidden).toBe(false);
    expect(panel.dataset.taskId).toBe(taskId);
    expect(panel.dataset.state).toBe("done");
    expect(panel.querySelector(".task-panel__text")?.textContent).toBe(text);
    expect(panel.querySelectorAll(".task-panel__step")).toHaveLength(2);
    expect(panel.querySelector(".task-panel__footer")?.textContent).toBe("Done — 2 steps");
    // The refusal row is gone: starting a task replaced the panel's content.
    expect(panel.querySelector(".task-panel__refusal")).toBeNull();

    expect(
      backend.subscribed.filter(
        (name) => name.startsWith("task.") || name.startsWith("permission."),
      ),
    ).toEqual([
      "task.started",
      "task.step",
      "task.done",
      "task.error",
      "permission.request",
      "permission.resolved",
    ]);
  });

  it("adds no SSE name of its own: the allow-list still has exactly one proposal entry", () => {
    // 2.4 shipped fourteen names; SP-7 node 4.2 appends exactly one (`skill.proposal`), and it is
    // not a task/permission name — the panel's six are unchanged.
    expect(CHAT_EVENT_NAMES).toHaveLength(15);
    expect(CHAT_EVENT_NAMES.filter((name) => name === "skill.proposal")).toHaveLength(1);
    expect(
      CHAT_EVENT_NAMES.filter((name) => name.startsWith("task.") || name.startsWith("permission.")),
    ).toEqual([
      "task.started",
      "task.step",
      "task.done",
      "task.error",
      "permission.request",
      "permission.resolved",
    ]);
  });
});
