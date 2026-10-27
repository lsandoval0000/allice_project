// @vitest-environment happy-dom
/**
 * Chat window <-> backend wiring.
 *
 * The backend is a fake implementing the transport contract, so these tests prove the event
 * routing (start/delta/done/mood/error/status) without a socket, a timer or a model call.
 * Text delivery itself already has its own proof in `chat.test.ts` (`renderDelta`).
 */

import { beforeEach, describe, expect, it } from "vitest";

import type {
  BackendStatus,
  ChatEventName,
  ChatEventPayloads,
  ChatHistoryEntry,
} from "../../shared/api";
import {
  attachBackend,
  type ChatBackend,
  COMPOSER_ID,
  MESSAGE_LIST_ID,
  mountChat,
  NOTICE_ID,
  STATUS_ID,
  STATUS_LABELS,
  startChat,
} from "./chat";

/** Minimal in-memory backend: it records sends and lets a test push any event. */
class FakeBackend implements ChatBackend {
  readonly sent: Array<{ message: string; history: readonly ChatHistoryEntry[] }> = [];
  readonly statuses: BackendStatus[] = [];
  connectCalls = 0;
  failSend: Error | null = null;
  current: BackendStatus = { state: "connecting", port: null, detail: null };

  private readonly listeners = new Map<
    ChatEventName,
    Set<(payload: ChatEventPayloads[ChatEventName]) => void>
  >();

  private readonly statusListeners = new Set<(status: BackendStatus) => void>();

  connect(): Promise<void> {
    this.connectCalls += 1;
    return Promise.resolve();
  }

  status(): BackendStatus {
    return this.current;
  }

  on<E extends ChatEventName>(
    event: E,
    handler: (payload: ChatEventPayloads[E]) => void,
  ): () => void {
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

  postChat(message: string, history: readonly ChatHistoryEntry[]): Promise<{ turnId: string }> {
    if (this.failSend !== null) {
      return Promise.reject(this.failSend);
    }
    this.sent.push({ message, history });
    return Promise.resolve({ turnId: `turn-${this.sent.length}` });
  }

  emit<E extends ChatEventName>(event: E, payload: ChatEventPayloads[E]): void {
    for (const listener of [...(this.listeners.get(event) ?? [])]) {
      listener(payload);
    }
  }

  setStatus(state: BackendStatus["state"], detail: string | null = null): void {
    this.current = { state, port: state === "connected" ? 4321 : null, detail };
    this.statuses.push(this.current);
    for (const handler of [...this.statusListeners]) {
      handler(this.current);
    }
  }
}

const flush = (): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, 0);
  });

function rootOrThrow(): HTMLElement {
  const root = document.getElementById("app");
  if (root === null) {
    throw new Error("test setup lost #app");
  }
  return root;
}

function mount(backend: FakeBackend): { root: HTMLElement; list: HTMLElement } {
  const root = rootOrThrow();
  const list = mountChat(root, { backend });
  attachBackend(root, backend);
  return { root, list };
}

function textOf(msgId: string): string {
  const message = document.getElementById(msgId);
  if (message === null) {
    throw new Error(`message ${msgId} not rendered`);
  }
  return message.querySelector<HTMLElement>("[data-message-text]")?.textContent ?? "";
}

function composerOf(root: HTMLElement): HTMLTextAreaElement {
  const composer = root.querySelector<HTMLTextAreaElement>(`#${COMPOSER_ID}`);
  if (composer === null) {
    throw new Error("composer not rendered");
  }
  return composer;
}

function chipOf(root: HTMLElement): HTMLElement {
  const chip = root.querySelector<HTMLElement>(`#${STATUS_ID}`);
  if (chip === null) {
    throw new Error("status chip not rendered");
  }
  return chip;
}

function submit(root: HTMLElement, text: string): void {
  composerOf(root).value = text;
  root
    .querySelector("form")
    ?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
}

beforeEach(() => {
  document.body.innerHTML = '<div id="app"></div>';
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("reply routing", () => {
  it("shows the model in the footer as soon as the turn starts", () => {
    const backend = new FakeBackend();
    const { root, list } = mount(backend);
    expect(root.querySelector(`#${MESSAGE_LIST_ID}`)).not.toBeNull();

    backend.emit("reply.start", { turnId: "t1", model: "glm-5.3-flash" });

    const message = document.getElementById("t1");
    expect(message).not.toBeNull();
    expect(message?.dataset.role).toBe("assistant");
    expect(message?.querySelector(".message__model")?.textContent).toBe("glm-5.3-flash");
    expect(list.querySelectorAll(".message")).toHaveLength(1);
  });

  it("streams deltas into the message through renderDelta", () => {
    const backend = new FakeBackend();
    mount(backend);

    backend.emit("reply.start", { turnId: "t1", model: "m" });
    backend.emit("reply.delta", { turnId: "t1", text: "Hel" });
    backend.emit("reply.delta", { turnId: "t1", text: "lo" });
    backend.emit("reply.delta", { turnId: "t1", text: ", world" });

    expect(textOf("t1")).toBe("Hello, world");
    // The footer is outside the text body, so it is never overwritten by a delta.
    expect(document.getElementById("t1")?.querySelector(".message__model")?.textContent).toBe("m");
  });

  it("finishes on done and strips a residual mood tag from the visible text", () => {
    const backend = new FakeBackend();
    mount(backend);

    backend.emit("reply.delta", { turnId: "t1", text: "Hola [mood:happy:0.8]" });
    backend.emit("reply.done", { turnId: "t1" });

    expect(textOf("t1")).toBe("Hola");
    expect(document.getElementById("t1")?.dataset.state).toBe("done");
  });

  it("shows the mood as a subtle chip after done", () => {
    const backend = new FakeBackend();
    mount(backend);

    backend.emit("reply.start", { turnId: "t1", model: "m" });
    backend.emit("reply.delta", { turnId: "t1", text: "Bien" });
    backend.emit("reply.done", { turnId: "t1" });
    backend.emit("reply.mood", { turnId: "t1", mood: "excited", intensity: 0.72 });

    const chip = document.getElementById("t1")?.querySelector(".message__mood");
    expect(chip?.textContent).toBe("excited");
    expect(chip?.getAttribute("title")).toBe("excited (72%)");
    // Still exactly one bubble: the chip decorates, it does not add a message.
    expect(document.querySelectorAll(".message")).toHaveLength(1);
  });

  it("renders a failed turn as an error bubble and keeps any partial text", () => {
    const backend = new FakeBackend();
    mount(backend);

    backend.emit("reply.start", { turnId: "t1", model: "m" });
    backend.emit("reply.delta", { turnId: "t1", text: "Parcial" });
    backend.emit("reply.error", {
      turnId: "t1",
      detail: "NoKeyError: ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set",
    });

    const bubble = document.getElementById("error-t1");
    expect(bubble).not.toBeNull();
    expect(bubble?.classList.contains("message--error")).toBe(true);
    expect(bubble?.getAttribute("role")).toBe("alert");
    expect(bubble?.querySelector("[data-message-text]")?.textContent).toContain(
      "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY",
    );
    expect(textOf("t1")).toBe("Parcial");
    expect(document.getElementById("t1")?.dataset.state).toBe("error");
  });

  it("turns an empty reply bubble into the error instead of leaving it blank", () => {
    const backend = new FakeBackend();
    mount(backend);

    backend.emit("reply.start", { turnId: "t1", model: "gemini:gemini-3.8-flash" });
    backend.emit("reply.error", {
      turnId: "t1",
      detail:
        "Google Gemini is overloaded or unavailable right now for gemini-3.8-flash (HTTP 503).",
    });
    backend.emit("reply.done", { turnId: "t1" });

    const bubble = document.getElementById("t1");
    expect(document.getElementById("error-t1")).toBeNull();
    expect(document.querySelectorAll(".message")).toHaveLength(1);
    expect(bubble?.classList.contains("message--error")).toBe(true);
    expect(bubble?.getAttribute("role")).toBe("alert");
    expect(textOf("t1")).toContain("Google Gemini is overloaded");
    // The model footer stays: the user sees which model failed.
    expect(bubble?.querySelector(".message__model")?.textContent).toBe("gemini:gemini-3.8-flash");
  });

  it("survives done for a turn that never produced a bubble", () => {
    const backend = new FakeBackend();
    mount(backend);
    expect(() => backend.emit("reply.done", { turnId: "ghost" })).not.toThrow();
    expect(document.getElementById("ghost")).toBeNull();
  });
});

describe("status wiring", () => {
  it("maps every transport state onto the chip", () => {
    const backend = new FakeBackend();
    const { root } = mount(backend);
    const chip = chipOf(root);

    for (const state of ["connecting", "connected", "reconnecting", "error"] as const) {
      backend.setStatus(state);
      expect(chip.textContent).toBe(STATUS_LABELS[state]);
      expect(chip.dataset.state).toBe(state);
    }

    backend.setStatus("connected", "allice-core ready on 127.0.0.1:4321");
    expect(chip.classList.contains("chip--ok")).toBe(true);
    expect(chip.title).toBe("allice-core ready on 127.0.0.1:4321");

    backend.setStatus("error", "the sidecar gave up");
    expect(chip.classList.contains("chip--ok")).toBe(false);
    expect(chip.classList.contains("chip--error")).toBe(true);
  });

  it("keeps the chip connected and surfaces backend.status errors as a notice", () => {
    const backend = new FakeBackend();
    const { root } = mount(backend);
    const notice = root.querySelector<HTMLElement>(`#${NOTICE_ID}`);
    expect(notice?.hidden).toBe(true);

    backend.setStatus("connected");
    backend.emit("backend.status", {
      state: "error",
      detail: "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set: chat is unavailable.",
    });

    expect(chipOf(root).textContent).toBe("backend: connected");
    expect(chipOf(root).dataset.backend).toBe("error");
    expect(notice?.hidden).toBe(false);
    expect(notice?.textContent).toContain("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");

    backend.emit("backend.status", { state: "ready", detail: "allice-core 0.1.0" });
    expect(notice?.hidden).toBe(true);
    expect(notice?.textContent).toBe("");
  });

  it("startChat mounts, binds and connects once", () => {
    const backend = new FakeBackend();
    startChat(rootOrThrow(), backend);

    expect(backend.connectCalls).toBe(1);
    backend.setStatus("connected");
    expect(chipOf(rootOrThrow()).textContent).toBe("backend: connected");
  });
});

describe("composer with a backend", () => {
  it("posts the typed message with the prior conversation as history", async () => {
    const backend = new FakeBackend();
    const { root } = mount(backend);

    submit(root, "hola");
    await flush();
    expect(backend.sent).toEqual([{ message: "hola", history: [] }]);
    expect(root.querySelectorAll(".message")).toHaveLength(1);
    expect(composerOf(root).value).toBe("");

    backend.emit("reply.start", { turnId: "turn-1", model: "m" });
    backend.emit("reply.delta", { turnId: "turn-1", text: "Hola, ¿qué tal?" });
    backend.emit("reply.done", { turnId: "turn-1" });

    submit(root, "otracosa");
    await flush();
    expect(backend.sent[1]).toEqual({
      message: "otracosa",
      history: [
        { role: "user", content: "hola" },
        { role: "assistant", content: "Hola, ¿qué tal?" },
      ],
    });
  });

  it("turns a failed POST into an error bubble instead of an exception", async () => {
    const backend = new FakeBackend();
    backend.failSend = new Error("the chat backend is not connected yet");
    const { root } = mount(backend);

    submit(root, "ping");
    await flush();

    const bubble = document.querySelector(".message--error");
    expect(bubble).not.toBeNull();
    expect(bubble?.querySelector("[data-message-text]")?.textContent).toContain(
      "the chat backend is not connected yet",
    );
    // The user's own message is still there, so the failure is attached to a visible turn.
    expect(document.querySelectorAll(".message")).toHaveLength(2);
  });

  it("stops routing events once detached", () => {
    const backend = new FakeBackend();
    const root = rootOrThrow();
    mountChat(root, { backend });
    const detach = attachBackend(root, backend);
    detach();

    backend.emit("reply.start", { turnId: "t1", model: "m" });
    expect(document.getElementById("t1")).toBeNull();
  });
});
