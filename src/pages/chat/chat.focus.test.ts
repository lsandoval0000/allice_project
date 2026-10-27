// @vitest-environment happy-dom
/**
 * DOM proof for the composer-focus seam (8.4).
 *
 * The bug this pins: after a tray "Show chat" the window was foreground and
 * `document.hasFocus()` was true, yet `activeElement` was still `BODY`, so keystrokes went
 * nowhere. Window focus is not element focus — this seam supplies the element half.
 *
 * The focus predicate is injected everywhere because happy-dom reports a document that always
 * has focus (`document.hasFocus() === true`), so the "visible but unfocused" case (f) — the one
 * that must not steal the caret from Settings or the overlay — cannot be exercised otherwise.
 */

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  attachComposerFocus,
  COMPOSER_ID,
  focusComposer,
  MESSAGE_LIST_ID,
  mountChat,
} from "./chat";

/** Detaches registered by a test that attached listeners; run even when an assertion throws. */
const detachers: Array<() => void> = [];

function mount(): { root: HTMLElement; composer: HTMLTextAreaElement } {
  const root = document.getElementById("app");
  if (root === null) {
    throw new Error("test setup lost #app");
  }
  mountChat(root);
  const composer = root.querySelector<HTMLTextAreaElement>(`#${COMPOSER_ID}`);
  if (composer === null) {
    throw new Error("composer not rendered");
  }
  return { root, composer };
}

function attach(hasFocus: () => boolean): void {
  detachers.push(attachComposerFocus(hasFocus));
}

function activeId(): string {
  return document.activeElement?.id ?? document.activeElement?.tagName ?? "none";
}

function messageCount(): number {
  return document.querySelectorAll(".message").length;
}

beforeEach(() => {
  document.body.innerHTML = '<div id="app"></div>';
});

afterEach(() => {
  for (const detach of detachers.splice(0)) {
    detach();
  }
});

describe("focusComposer", () => {
  it("gives the caret to an unfocused composer and reports the move", () => {
    const { composer } = mount();
    expect(document.activeElement).toBe(document.body);

    expect(focusComposer(() => true)).toBe(true);
    expect(document.activeElement).toBe(composer);
    expect(activeId()).toBe(COMPOSER_ID);
  });

  it("keeps an existing draft byte for byte, caret at its end, without sending anything", () => {
    const { composer } = mount();
    composer.value = "hola";
    const before = composer.value;
    const messagesBefore = messageCount();

    expect(focusComposer(() => true)).toBe(true);

    expect(composer.value).toBe(before);
    expect(composer.value).toBe("hola");
    expect(composer.selectionStart).toBe(4);
    expect(composer.selectionEnd).toBe(4);
    // Nothing was submitted: no bubble, and the empty-state line is still there.
    expect(messageCount()).toBe(messagesBefore);
    expect(messageCount()).toBe(0);
    expect(document.querySelector(`#${MESSAGE_LIST_ID} [data-chat-empty]`)).not.toBeNull();
  });

  it("is a no-op on a composer that already has the caret", () => {
    const { composer } = mount();
    let focusEvents = 0;
    composer.addEventListener("focus", () => {
      focusEvents += 1;
    });

    expect(focusComposer(() => true)).toBe(true);
    expect(focusComposer(() => true)).toBe(false);

    expect(document.activeElement).toBe(composer);
    expect(focusEvents).toBe(1);
  });

  it("does nothing when the page does not hold the keyboard", () => {
    mount();

    expect(focusComposer(() => false)).toBe(false);
    expect(document.activeElement).toBe(document.body);
  });
});

describe("attachComposerFocus", () => {
  it("focuses immediately when the page loaded already visible and focused", () => {
    const { composer } = mount();

    attach(() => true);

    expect(document.activeElement).toBe(composer);
  });

  it("focuses again on the window focus event a re-show produces", () => {
    const { composer } = mount();
    attach(() => true);
    composer.blur();
    expect(document.activeElement).toBe(document.body);

    window.dispatchEvent(new Event("focus"));

    expect(document.activeElement).toBe(composer);
  });

  it("focuses again when a hidden page becomes visible", () => {
    const { composer } = mount();
    attach(() => true);
    composer.blur();

    document.dispatchEvent(new Event("visibilitychange"));

    expect(document.activeElement).toBe(composer);
  });

  it("never takes the caret while the page is visible but not focused", () => {
    const { composer } = mount();
    attach(() => false);
    expect(document.activeElement).toBe(document.body);

    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));

    // The window belongs to Settings, or the overlay — its draft stays where the user left it.
    expect(document.activeElement).toBe(document.body);
    expect(composer.value).toBe("");
  });

  it("stops listening once detached", () => {
    const { composer } = mount();
    const detach = attachComposerFocus(() => true);
    expect(document.activeElement).toBe(composer);

    detach();
    composer.blur();

    window.dispatchEvent(new Event("focus"));
    expect(document.activeElement).toBe(document.body);

    document.dispatchEvent(new Event("visibilitychange"));
    expect(document.activeElement).toBe(document.body);
  });
});
