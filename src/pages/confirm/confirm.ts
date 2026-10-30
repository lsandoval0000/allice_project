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
 * 2. From the moment the question is drawn the page re-reads `GET /control/pending` every
 *    {@link POLL_INTERVAL_MS}, whether or not anything was clicked. A request **expires or is
 *    answered elsewhere** without a click here, and a surface that kept offering its answers for
 *    an id the gate has already concluded would answer the wrong request (SP-8 1.4's reopen: the
 *    gate measured exactly that window).
 * 3. A click posts the answer once and disables both buttons. A **409 is not an error**: it means
 *    the request was already answered (a double click, the timeout, another surface), so the page
 *    moves to the waiting state like any accepted answer.
 * 4. Every poll that proves this page's `requestId` is gone ends the question: nothing else is
 *    waiting → latch and close; a newer request is waiting → draw *that* one. The window is
 *    single-flight (`show_confirm` focuses the open window instead of creating a second), so
 *    adopting the live request is the only way a second question gets answered at all — and it is
 *    the only way a click can never be posted against a dead id.
 * 5. A failed POST is checked against the queue once before it is drawn as a failure. If the
 *    request is gone, the answer was recorded and its reply was lost, so the page is terminal
 *    anyway; if the request is still waiting, the person can answer again.
 *
 * Every terminal outcome — a 200, a 409, a 404, or the request leaving the queue — **latches**
 * both buttons disabled for the rest of the window's life. A later poll or a second click can
 * never revive them, because a question that is over must not keep offering an answer that can
 * only be a 409. A transient failure (no reply, a 5xx) stays retryable: it proves nothing about
 * the request, and taking the only decision surface away would be worse than a second attempt.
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
  /**
   * Which card is current. A card that was replaced (its request left the queue and a newer one
   * took its place) must not paint over, or answer for, the question that is on screen now.
   */
  let generation = 0;
  /** Whether the question on screen already has an outcome that cannot change. */
  let terminal = false;
  /** The current card's pieces, so the page-level poll can end the question it is watching. */
  let status: HTMLElement | null = null;
  let setBusy: ((busy: boolean) => void) | null = null;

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

  /**
   * Ends the question on screen: both answers off, and nothing may turn them back on.
   *
   * `terminal` is page-level and reset only when a *new* question is drawn, so a late poll or a
   * late POST reply for the old card can never revive a question that is over.
   */
  const latch = (text: string): void => {
    terminal = true;
    setBusy?.(true);
    if (status !== null) {
      setStatus(status, text, "pending");
    }
  };

  /**
   * Reads the queue and acts on what it proves — every second, from mount, with or without a click.
   *
   * Three answers are possible, and the queue is the only thing that can give any of them:
   *
   * * the id is still listed → nothing to do; the person's question is still waiting;
   * * the id is gone and another request is waiting → **draw that one**. `show_confirm` focuses the
   *   window that is already open instead of creating a second, so this page is the only surface
   *   the new request will ever get; leaving the dead question up would make the next click answer
   *   an id the gate has already concluded whether or not the person meant the new one;
   * * the id is gone and nothing is waiting → latch and close. Decided, expired or cancelled: the
   *   same class, and none of them may keep offering an answer.
   *
   * A failed read (`!queue.ok`) is none of those: it says nothing about this request, and closing
   * over an unanswered action would be the silent drop the whole channel exists to prevent.
   */
  const poll = async (): Promise<void> => {
    const id = requestId;
    if (id === null || polling || closing) {
      return;
    }
    const watched = generation;
    polling = true;
    try {
      const queue = await loadPending(api);
      if (closing || generation !== watched) {
        // The card was replaced (or the window closed) while the read was in flight.
        return;
      }
      if (!queue.ok || queue.requests.some((entry) => entry.requestId === id)) {
        return;
      }
      if (!terminal) {
        const next = queue.requests[0];
        if (next !== undefined) {
          showRequest(next);
          return;
        }
        latch("This request is no longer waiting for an answer — nothing is left to answer.");
      }
      // The queue, not the POST, says when the window may close: a 200 can still be listed for an
      // event-loop turn, and a 404 is already gone. Either way this read decides.
      await close();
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
    generation += 1;
    const shown = generation;
    requestId = request.requestId;
    terminal = false;
    // A new question is a new decision life: the previous card's POST is over (or irrelevant), so
    // the surface starts answerable. `sending` is page-level, which is why it is reset here.
    sending = false;

    const statusLine = h("p", {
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
      statusLine,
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

    // Hand the page-level {@link latch}/{@link poll} the controls of the card that is actually up.
    status = statusLine;
    setBusy = (busy: boolean): void => {
      approve.disabled = busy;
      deny.disabled = busy;
    };

    const choose = async (verb: DecisionVerb): Promise<void> => {
      if (sending || closing || terminal || generation !== shown) {
        return;
      }
      sending = true;
      setBusy?.(true);
      setStatus(
        statusLine,
        verb === "approve" ? "Sending the approval…" : "Sending the refusal…",
        "",
      );
      try {
        const outcome = await decideRequest(request.requestId, verb, api);
        if (closing || generation !== shown) {
          // The question changed (or the window closed) while the answer was in flight.
          return;
        }
        if (outcome.ok) {
          const recorded = outcome.decision ?? (verb === "approve" ? "approved" : "denied");
          latch(
            outcome.alreadyAnswered
              ? "This request was already answered. Waiting for it to leave the queue…"
              : `${capitalise(recorded)} — waiting for the request to leave the queue…`,
          );
          return;
        }
        // The POST did not answer with an accepted reply. The queue is the only thing that can
        // tell "the answer was recorded but the reply was lost" (terminal) from "nothing
        // happened" (retryable), so ask it once before drawing the failure. This is also what
        // makes a 404 terminal: the sidecar says the id is not pending, and the queue agrees.
        const queue = await loadPending(api);
        if (closing || generation !== shown) {
          return;
        }
        if (queue.ok && !queue.requests.some((entry) => entry.requestId === request.requestId)) {
          latch("This request is no longer pending — nothing is left to answer.");
          return;
        }
        // A real failure the person can retry: the request is still waiting (or the queue could
        // not be read, which proves nothing). Re-enable the surface; the poll that has been running
        // since the question was drawn still watches the queue, so an answer whose reply was lost
        // closes this window instead of leaving a dead question on screen.
        setBusy?.(false);
        setStatus(statusLine, outcome.detail ?? "the decision was not accepted", "error");
      } finally {
        if (generation === shown) {
          sending = false;
        }
      }
    };

    approve.addEventListener("click", () => {
      void choose("approve");
    });
    deny.addEventListener("click", () => {
      void choose("deny");
    });

    // SP-8 1.4: the queue is watched for the whole life of the question, not only after an answer.
    // An unanswered request expires (the gate's own timeout) or is answered on another surface, and
    // a window that never re-reads would keep both answers live for an id that is already over.
    startPolling();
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
