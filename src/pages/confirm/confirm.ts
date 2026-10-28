/**
 * The decision page: one gated action, one question, two answers.
 *
 * This page is the single decision surface of the computer-control channel (R-009). The chat
 * window shows a read-only row that points here; only this window posts a decision, so there is
 * exactly one place a person can approve or refuse an action.
 *
 * What it renders, in the order the question is asked: the tool that would run, the human summary
 * the planner wrote for it, the capabilities that approval would grant as chips, the task the step
 * belongs to, and **Deny (focused) / Approve**. Deny holds the focus because this window takes the
 * keyboard and the safe answer must be the one Enter reaches.
 *
 * The lifecycle is deliberately short:
 *
 * 1. `GET /control/pending` on mount. No request → "Nothing to confirm" and the window closes
 *    itself after {@link EMPTY_CLOSE_DELAY_MS} (the action it was opened for is gone).
 * 2. A click posts the answer once. A **409 is not an error**: it means the request was already
 *    answered (a double click, the timeout, another surface), so the page moves to the waiting
 *    state like any accepted answer.
 * 3. After an accepted answer the page polls `GET /control/pending` every
 *    {@link POLL_INTERVAL_MS} and closes as soon as its `requestId` is gone — decided, expired or
 *    cancelled. That disappearance is the only signal the page trusts; the queue is the truth.
 * 4. A failed POST never closes and never leaves the buttons disabled: the sidecar's detail is
 *    drawn, and the person can answer again.
 *
 * Copy rule: the page says only what the sidecar can prove. It does not claim the action ran — it
 * says the answer was recorded and that the request left the queue.
 */

import {
  type ConfirmApiDeps,
  type DecisionVerb,
  decideRequest,
  loadPending,
  type PendingQueue,
  type PendingRequest,
} from "./confirmApi";

/** Element ids, exported so the tests and the live protocol address the same nodes. */
export const CONFIRM_ROOT_ID = "confirm-root";
export const CONFIRM_TOOL_ID = "confirm-tool";
export const CONFIRM_SUMMARY_ID = "confirm-summary";
export const CONFIRM_CAPABILITIES_ID = "confirm-capabilities";
export const CONFIRM_TASK_ID = "confirm-task";
export const CONFIRM_STATUS_ID = "confirm-status";
export const CONFIRM_APPROVE_ID = "confirm-approve";
export const CONFIRM_DENY_ID = "confirm-deny";

/** The empty state's heading. 2.3(c) pins the wording. */
export const NOTHING_TO_CONFIRM = "Nothing to confirm";

/** Poll period after an answer: how often the page asks whether its request left the queue. */
export const POLL_INTERVAL_MS = 1000;

/** How long "Nothing to confirm" stays visible before the window closes itself. */
export const EMPTY_CLOSE_DELAY_MS = 1500;

/** The four timer calls the page uses, injectable so tests never start a real clock. */
export interface ConfirmTimers {
  setInterval(handler: () => void | Promise<void>, ms: number): number;
  clearInterval(handle: number): void;
  setTimeout(handler: () => void | Promise<void>, ms: number): number;
  clearTimeout(handle: number): void;
}

export interface ConfirmPageDeps {
  /** Port discovery and `fetch` for the sidecar client. */
  readonly api?: ConfirmApiDeps;
  /** Timer implementation; the browser's by default, a fake clock in the tests. */
  readonly timers?: ConfirmTimers;
  /** How to close the window. Defaults to `getCurrentWindow().close()`. */
  readonly closeWindow?: () => void | Promise<void>;
  readonly pollIntervalMs?: number;
  readonly emptyCloseDelayMs?: number;
}

/**
 * The browser's timers, wrapped so a handler may be async.
 *
 * `window.setInterval` ignores a returned promise, so the wrapper cannot be `async`; it drops the
 * promise instead, and each handler owns its own error path. The injectable form keeps the return
 * value, which is what lets the tests await one tick.
 */
const browserTimers: ConfirmTimers = {
  setInterval: (handler, ms) =>
    window.setInterval(() => {
      void handler();
    }, ms),
  clearInterval: (handle) => {
    window.clearInterval(handle);
  },
  setTimeout: (handler, ms) =>
    window.setTimeout(() => {
      void handler();
    }, ms),
  clearTimeout: (handle) => {
    window.clearTimeout(handle);
  },
};

/** Closes this webview's window, the way every other Allice page does. */
async function closeCurrentWindow(): Promise<void> {
  const { getCurrentWindow } = await import("@tauri-apps/api/window");
  await getCurrentWindow().close();
}

interface ElementOptions {
  readonly class?: string;
  readonly text?: string;
  readonly attrs?: Readonly<Record<string, string>>;
}

/**
 * Creates an element with optional class, text, attributes and children.
 *
 * The same helper as the settings page (`../settings/dom.ts`), local to this page for the same
 * reason: no framework, and the page decides *what* to render as a function that returns nodes.
 */
function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  options: ElementOptions = {},
  children: readonly (Node | string)[] = [],
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  if (options.class !== undefined) {
    element.className = options.class;
  }
  if (options.text !== undefined) {
    element.textContent = options.text;
  }
  for (const [name, value] of Object.entries(options.attrs ?? {})) {
    element.setAttribute(name, value);
  }
  element.append(...children);
  return element;
}

function capitalise(word: string): string {
  return `${word.charAt(0).toUpperCase()}${word.slice(1)}`;
}

/** Writes the status line and its tone. `role="status"` already announces it politely. */
function setStatus(element: HTMLElement, text: string, tone: "" | "pending" | "error"): void {
  element.textContent = text;
  element.className = tone === "" ? "confirm__status" : `confirm__status confirm__status--${tone}`;
}

/**
 * Mounts the decision page into `root`.
 *
 * Resolves once the first paint is done — the click handlers keep running after that, and the
 * window closes itself through {@link ConfirmPageDeps.closeWindow}. Never rejects: a failure to
 * read the queue is drawn, not thrown.
 */
export async function mountConfirmPage(
  root: HTMLElement,
  deps: ConfirmPageDeps = {},
): Promise<void> {
  const api = deps.api ?? {};
  const timers = deps.timers ?? browserTimers;
  const closeWindow = deps.closeWindow ?? closeCurrentWindow;
  const pollIntervalMs = deps.pollIntervalMs ?? POLL_INTERVAL_MS;
  const emptyCloseDelayMs = deps.emptyCloseDelayMs ?? EMPTY_CLOSE_DELAY_MS;

  let pollHandle: number | null = null;
  let emptyHandle: number | null = null;
  let requestId: string | null = null;
  let sending = false;
  let polling = false;
  let closing = false;

  const stopTimers = (): void => {
    if (pollHandle !== null) {
      timers.clearInterval(pollHandle);
      pollHandle = null;
    }
    if (emptyHandle !== null) {
      timers.clearTimeout(emptyHandle);
      emptyHandle = null;
    }
  };

  /** Closes this window at most once, after cancelling whatever timer was running. */
  const close = async (): Promise<void> => {
    if (closing) {
      return;
    }
    closing = true;
    stopTimers();
    try {
      await closeWindow();
    } catch (error) {
      // Nothing else can be done from here: the window is decorated, so its X still works.
      console.error("[allice] the confirmation window could not close itself", error);
    }
  };

  const poll = async (): Promise<void> => {
    const id = requestId;
    if (id === null || polling || closing) {
      return;
    }
    polling = true;
    try {
      const queue = await loadPending(api);
      // Only an *answered* queue can say the request is gone. A transport failure or an unavailable
      // service says nothing about this request, and closing over an unanswered action would be the
      // silent drop the whole channel exists to prevent.
      if (queue.ok && !queue.requests.some((entry) => entry.requestId === id)) {
        await close();
      }
    } finally {
      polling = false;
    }
  };

  const startPolling = (): void => {
    if (pollHandle !== null || closing) {
      return;
    }
    pollHandle = timers.setInterval(() => poll(), pollIntervalMs);
  };

  const showEmpty = (detail: string | null): void => {
    root.replaceChildren(
      h("div", { class: "confirm confirm--empty" }, [
        h("h1", { class: "confirm__empty", text: NOTHING_TO_CONFIRM }),
        h("p", {
          class: "confirm__hint",
          text: "No action is waiting for an answer. This window closes itself.",
        }),
        ...(detail === null ? [] : [h("p", { class: "confirm__detail", text: detail })]),
      ]),
    );
    emptyHandle = timers.setTimeout(() => close(), emptyCloseDelayMs);
  };

  const showUnavailable = (detail: string | null): void => {
    // Deliberately no self-close: the request may still be waiting and the person needs to see why
    // the page cannot read the queue. The window is decorated, so it can be dismissed by hand, and
    // the gate records a timeout if nobody answers.
    root.replaceChildren(
      h("div", { class: "confirm confirm--unavailable" }, [
        h("h1", { class: "confirm__empty", text: "Confirmations are unavailable" }),
        h("p", {
          class: "confirm__hint",
          text: "Allice could not read the confirmation queue, so this action cannot be answered here.",
        }),
        ...(detail === null ? [] : [h("p", { class: "confirm__detail", text: detail })]),
      ]),
    );
  };

  const showRequest = (request: PendingRequest): void => {
    requestId = request.requestId;

    const status = h("p", {
      class: "confirm__status",
      attrs: { id: CONFIRM_STATUS_ID, role: "status", "aria-live": "polite" },
    });
    const approve = h("button", {
      class: "button button--approve",
      text: "Approve",
      attrs: { id: CONFIRM_APPROVE_ID, type: "button" },
    });
    const deny = h("button", {
      class: "button button--deny",
      text: "Deny",
      attrs: { id: CONFIRM_DENY_ID, type: "button" },
    });

    const chips = h("ul", { class: "chips", attrs: { id: CONFIRM_CAPABILITIES_ID } });
    if (request.capabilities.length === 0) {
      // Honest rather than blank: a gated action normally names what it would be granted, so an
      // empty list is worth showing as unreported instead of as "needs nothing".
      chips.append(h("li", { class: "chip chip--none", text: "no capability reported" }));
    } else {
      for (const capability of request.capabilities) {
        chips.append(h("li", { class: "chip", text: capability }));
      }
    }

    const card = h("div", { class: "confirm" }, [
      h("p", { class: "confirm__eyebrow", text: "Allice is asking to use your computer" }),
      h("h1", {
        class: "confirm__tool",
        text: request.tool.length > 0 ? request.tool : "unknown tool",
        attrs: { id: CONFIRM_TOOL_ID },
      }),
      h("p", {
        class: "confirm__summary",
        text:
          request.summary.length > 0 ? request.summary : "No summary was provided for this action.",
        attrs: { id: CONFIRM_SUMMARY_ID },
      }),
      h("div", { class: "confirm__caps" }, [
        h("span", { class: "confirm__label", text: "Capabilities" }),
        chips,
      ]),
      h("p", { class: "confirm__task" }, [
        h("span", { class: "confirm__label", text: "Task" }),
        h("code", {
          text: request.taskId.length > 0 ? request.taskId : "unreported",
          attrs: { id: CONFIRM_TASK_ID },
        }),
      ]),
      status,
      h("div", { class: "confirm__actions" }, [approve, deny]),
      h("p", {
        class: "confirm__footnote",
        text: "One answer per request: it cannot be changed once it is recorded.",
      }),
    ]);

    root.replaceChildren(card);
    // Deny by default: this window takes the keyboard, so the safe answer must be the one Enter
    // reaches. Approve is one click (or one Shift+Tab) away.
    deny.focus();

    const setBusy = (busy: boolean): void => {
      approve.disabled = busy;
      deny.disabled = busy;
    };

    const choose = async (verb: DecisionVerb): Promise<void> => {
      if (sending || closing) {
        return;
      }
      sending = true;
      setBusy(true);
      setStatus(status, verb === "approve" ? "Sending the approval…" : "Sending the refusal…", "");
      const outcome = await decideRequest(request.requestId, verb, api);
      sending = false;
      if (closing) {
        return;
      }
      if (!outcome.ok) {
        // 2.3(e): a failed POST leaves the window open and the buttons usable. The queue may still
        // hold this request, and a transient error must not take the only decision surface away.
        setBusy(false);
        setStatus(status, outcome.detail ?? "the decision was not accepted", "error");
        return;
      }
      const recorded = outcome.decision ?? (verb === "approve" ? "approved" : "denied");
      setStatus(
        status,
        outcome.alreadyAnswered
          ? "This request was already answered. Waiting for it to leave the queue…"
          : `${capitalise(recorded)} — waiting for the request to leave the queue…`,
        "pending",
      );
      // 409 included: the request is over, so the poll below is what closes the window.
      startPolling();
    };

    approve.addEventListener("click", () => {
      void choose("approve");
    });
    deny.addEventListener("click", () => {
      void choose("deny");
    });
  };

  const queue: PendingQueue = await loadPending(api);
  if (closing) {
    return;
  }
  if (!queue.ok) {
    showUnavailable(queue.detail);
    return;
  }
  const oldest = queue.requests[0];
  if (oldest === undefined) {
    showEmpty(queue.detail);
    return;
  }
  showRequest(oldest);
}
