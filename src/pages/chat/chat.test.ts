// @vitest-environment happy-dom
/**
 * DOM proof for the chat window shell.
 *
 * The shell is mounted into a real document and then driven exactly the way the core-chat
 * sub-plan will drive it — through the exported `renderDelta` seam. Layout (scrolling) is not
 * observable in happy-dom; that half is covered by the runtime evidence in the worklog.
 */

import { beforeEach, describe, expect, it } from "vitest";

import {
  APP_NAME,
  COMPOSER_ID,
  MESSAGE_LIST_ID,
  mountChat,
  renderDelta,
  renderMessage,
  STATUS_ID,
  STATUS_TEXT,
} from "./chat";

/** Text of `<img onerror>` / `<script>` payloads used to prove nothing is parsed as markup. */
const HTML_PAYLOAD = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>';

function mount(): { root: HTMLElement; list: HTMLElement } {
  const root = document.getElementById("app");
  if (root === null) {
    throw new Error("test setup lost #app");
  }
  return { root, list: mountChat(root) };
}

function must<T>(value: T | null, label: string): T {
  if (value === null) {
    throw new Error(`${label} not rendered`);
  }
  return value;
}

function composerOf(root: HTMLElement): HTMLTextAreaElement {
  return must(root.querySelector<HTMLTextAreaElement>(`#${COMPOSER_ID}`), "composer");
}

function textOf(msgId: string): string {
  const message = must(document.getElementById(msgId), `message ${msgId}`);
  return message.querySelector<HTMLElement>("[data-message-text]")?.textContent ?? "";
}

beforeEach(() => {
  document.body.innerHTML = '<div id="app"></div>';
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("chat shell", () => {
  it("renders the backend status chip with the connection wording", () => {
    const { root } = mount();
    expect(root.querySelector(`#${STATUS_ID}`)?.textContent).toBe(STATUS_TEXT);
    expect(STATUS_TEXT).toBe("backend: connecting");
  });

  it("renders a scrollable message list and a multiline composer", () => {
    const { root, list } = mount();
    expect(list.id).toBe(MESSAGE_LIST_ID);
    expect(list.getAttribute("role")).toBe("log");
    expect(root.querySelector(".chat__name")?.textContent).toBe(APP_NAME);

    const composer = composerOf(root);
    expect(composer.tagName).toBe("TEXTAREA");
    expect(composer.getAttribute("aria-describedby")).toBe("composer-hint");
  });
});

describe("renderDelta", () => {
  it("appends partial text to one message in call order", () => {
    mount();
    renderDelta("srv-1", "Hel");
    renderDelta("srv-1", "");
    renderDelta("srv-1", "lo, ");
    renderDelta("srv-1", "world");

    expect(textOf("srv-1")).toBe("Hello, world");
    expect(document.querySelectorAll(".message")).toHaveLength(1);
  });

  it("creates the message element on the first delta", () => {
    const { list } = mount();
    const message = renderDelta("srv-2", "first chunk");

    expect(message.id).toBe("srv-2");
    expect(message.dataset.role).toBe("assistant");
    expect(message.parentElement).toBe(list);
    expect(message.querySelector(".message__author")?.textContent).toBe(APP_NAME);
  });

  it("keeps messages in the order their first delta arrived", () => {
    const { list } = mount();
    renderDelta("srv-a", "a1");
    renderDelta("srv-b", "b1");
    renderDelta("srv-a", "a2");

    expect([...list.querySelectorAll<HTMLElement>(".message")].map((node) => node.id)).toEqual([
      "srv-a",
      "srv-b",
    ]);
    expect(textOf("srv-a")).toBe("a1a2");
    expect(textOf("srv-b")).toBe("b1");
  });

  it("removes the empty state once a message exists", () => {
    const { list } = mount();
    expect(list.querySelector("[data-chat-empty]")).not.toBeNull();
    renderDelta("srv-3", "hi");
    expect(list.querySelector("[data-chat-empty]")).toBeNull();
  });

  it("renders a script or img payload as text, never as markup", () => {
    mount();
    renderDelta("srv-4", HTML_PAYLOAD);

    const message = must(document.getElementById("srv-4"), "message srv-4");
    expect(message.querySelector("img")).toBeNull();
    expect(message.querySelector("script")).toBeNull();
    expect(textOf("srv-4")).toBe(HTML_PAYLOAD);
    expect((window as unknown as Record<string, unknown>).__xss).toBeUndefined();
  });

  it("refuses to stream while the shell is not mounted", () => {
    document.body.innerHTML = "";
    expect(() => renderDelta("srv-5", "orphan")).toThrow(/#chat-messages/);
  });

  it("rejects a blank message id instead of creating an anonymous bubble", () => {
    mount();
    expect(() => renderDelta("   ", "text")).toThrow(/non-empty id/);
  });

  it("refuses to take over an element that is not a message", () => {
    mount();
    expect(() => renderDelta(MESSAGE_LIST_ID, "text")).toThrow(/not a message/);
  });
});

describe("renderMessage", () => {
  it("renders a complete message and replaces it on a second call", () => {
    mount();
    const message = renderMessage({ id: "local-x", role: "user", text: "line 1\nline 2" });

    expect(message.dataset.role).toBe("user");
    expect(textOf("local-x")).toBe("line 1\nline 2");

    renderMessage({ id: "local-x", role: "user", text: "replaced" });
    expect(textOf("local-x")).toBe("replaced");
    expect(document.querySelectorAll(".message")).toHaveLength(1);
  });

  it("renders message text as text", () => {
    mount();
    renderMessage({ id: "local-y", role: "user", text: HTML_PAYLOAD });
    expect(must(document.getElementById("local-y"), "local-y").querySelector("img")).toBeNull();
    expect(textOf("local-y")).toBe(HTML_PAYLOAD);
  });
});

describe("composer stub", () => {
  it("sends on Enter and clears the composer", () => {
    const { root, list } = mount();
    const composer = composerOf(root);
    composer.value = "hello";

    composer.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Enter",
        shiftKey: true,
        bubbles: true,
        cancelable: true,
      }),
    );
    expect(list.querySelectorAll(".message")).toHaveLength(0);

    composer.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    );

    const messages = [...list.querySelectorAll<HTMLElement>(".message")];
    expect(messages).toHaveLength(1);
    expect(messages[0]?.dataset.role).toBe("user");
    expect(messages[0]?.querySelector("[data-message-text]")?.textContent).toBe("hello");
    expect(composer.value).toBe("");
  });

  it("ignores an empty or whitespace-only submission", () => {
    const { root, list } = mount();
    const composer = composerOf(root);
    composer.value = "   \n  ";
    composer.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    );

    expect(list.querySelectorAll(".message")).toHaveLength(0);
    expect(composer.value).toBe("   \n  ");
  });

  it("submits through the Send button", () => {
    const { root, list } = mount();
    const form = must(root.querySelector("form"), "composer form");
    const button = must(root.querySelector("button"), "send button");
    expect(button.getAttribute("type")).toBe("submit");
    expect(button.textContent).toBe("Send");

    composerOf(root).value = "via button";
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));

    expect(list.querySelectorAll(".message")).toHaveLength(1);
  });

  it("never calls the Tauri backend when sending", () => {
    const invocations: string[] = [];
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      invoke: async (cmd: string) => {
        invocations.push(cmd);
        return null;
      },
    };
    const { root } = mount();
    composerOf(root).value = "ping";
    must(root.querySelector("form"), "composer form").dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );

    expect(invocations).toEqual([]);
    expect(root.querySelectorAll(".message")).toHaveLength(1);
  });
});
