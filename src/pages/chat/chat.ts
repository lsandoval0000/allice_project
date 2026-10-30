/**
 * Chat window: message list, composer and the streaming seam.
 *
 * No framework, no state store — the DOM *is* the state. A message element carries its own
 * identity (`id` === `turnId`), so an SSE delta targets it directly without a side table:
 * `reply.delta` calls {@link renderDelta} with the id the backend sent.
 *
 * Wiring lives in {@link attachBackend}: `reply.start` (model footer), `reply.delta`
 * (streamed text), `reply.done` (final text), `reply.mood` (chip), `reply.error` (bubble),
 * the two status sources (sidecar transport + `backend.status`), the control channel's six
 * events (`task.*`, `permission.*`), which go to the read-only task panel — never to a decision
 * handler, because the confirm window is the only place an action is approved — and
 * `skill.proposal`, which opens a review card above the conversation. The Rust supervisor's raw
 * state is subscribed too, because its port is what ends a task whose sidecar was replaced
 * (SP-8 1.2) — no event name is added for it.
 *
 * The composer has two explicit actions (SP-6 5.4): Enter or Send sends a chat message, while
 * Ctrl+Enter or "Run as task" posts the same text to `/control/tasks` and lets the panel report
 * it. There is no intent routing — the person chooses, and the sent row says which was chosen.
 *
 * The shell itself is mounted without a backend by the DOM tests, which keeps them network-free.
 *
 * Text is only ever inserted through `textContent` / text nodes: user input and model output
 * both reach the list as text, never as markup.
 */

import type {
  BackendClient,
  BackendState,
  BackendStatus,
  BackendStatusEvent,
  ChatHistoryEntry,
  ControlClient,
  ControlStatusSnapshot,
} from "../../shared/api";
import { backendClient, controlClient } from "../../shared/api";
import { attachProposalCard, PROPOSAL_LIST_ID } from "./proposalCard";
import {
  attachTaskPanel,
  noteSupervisorStatus,
  noteTransportStatus,
  showTaskRefusal,
  TASK_PANEL_ID,
} from "./taskPanel";

export const APP_NAME = "Allice";

/** Chip text before the first connection attempt settles. */
export const STATUS_TEXT = "backend: connecting";

/** Chip text per transport state; `connected` is what the milestone acceptance looks for. */
export const STATUS_LABELS: Record<BackendState, string> = {
  idle: STATUS_TEXT,
  connecting: STATUS_TEXT,
  connected: "backend: connected",
  reconnecting: "backend: reconnecting",
  error: "backend: error",
};

/** Ids later sub-plans (and the runtime evidence scripts) address. */
export const ROOT_ID = "app";
export const STATUS_ID = "backend-status";
export const NOTICE_ID = "backend-notice";
export const MESSAGE_LIST_ID = "chat-messages";
export const COMPOSER_ID = "chat-composer";
export const TASK_ACTION_ID = "composer-task";
export const TASK_STATE_ID = "composer-task-state";

/** The composer's secondary action: the same text, sent to the control planner (SP-6 5.4). */
export const TASK_ACTION_TEXT = "Run as task";

/**
 * What a sent row's tag says it was.
 *
 * Both paths carry one, so which request the person made is readable after the fact instead of
 * inferable from the absence of a tag — and a refused start is not allowed to claim it ran.
 */
export const CHAT_ROW_LABEL = "chat";
export const TASK_ROW_LABEL = "task";
export const TASK_ROW_REFUSED_LABEL = "task not started";

/** Shown while the availability read (/control/status) is in flight. */
export const TASK_CHECKING_TEXT = "Checking whether computer control is available…";
/** Shell-only mount: there is no control channel in this window to start a task on. */
export const TASK_NO_CLIENT_TEXT = "Computer control is not connected to this window";
/** Only used if the sidecar answers `available:false` without a reason of its own. */
export const TASK_UNAVAILABLE_TEXT = "computer control is unavailable";

/** Marks the element a delta appends its text into. */
const MESSAGE_TEXT_ATTR = "data-message-text";

/** Marks the empty-state line, which the first message removes. */
const EMPTY_ATTR = "data-chat-empty";

/** How close to the bottom the list must be before a new chunk keeps following the stream. */
const PIN_THRESHOLD_PX = 32;

/** Residual `[mood:<name>:<intensity>]` left at the end of a reply, stripped on done. */
const MOOD_TAG = /\[mood:[a-z]+:\d+(?:\.\d+)?\]\s*$/iu;

export type MessageRole = "user" | "assistant";

export interface MessageInit {
  /** Stable element id; a later delta for the same id appends to this message. */
  readonly id: string;
  readonly role: MessageRole;
  /** Initial body text. Always rendered as text, never parsed as markup. */
  readonly text?: string;
}

/**
 * The part of the transport the window needs. Kept structural so tests can pass a fake and
 * the real client is not constructed just by importing this module.
 *
 * `onSupervisor` is optional: it is how the task panel learns the sidecar was replaced (SP-8 1.2),
 * and a surface with no Rust supervisor behind it — a bare message list, a DOM test fake — has
 * nothing to listen to. Without it a task can still end, but only by its own terminal event.
 */
export type ChatBackend = Pick<
  BackendClient,
  "connect" | "on" | "onStatus" | "postChat" | "status"
> & {
  readonly onSupervisor?: BackendClient["onSupervisor"];
};

export interface ChatOptions {
  /**
   * Transport to send through. Without one the composer only echoes locally, which is what
   * the shell-only DOM tests rely on.
   */
  readonly backend?: ChatBackend;
  /**
   * Control channel behind the composer's "Run as task" action. `null`/absent is the shell-only
   * mode: the action is drawn disabled with the reason, because there is nothing to start a task
   * on. Kept separate from {@link ChatBackend} so the chat wire's fakes do not grow members.
   */
  readonly control?: ControlClient | null;
}

let localMessageCounter = 0;

/**
 * Each mounted composer's status re-reader, keyed by its own form element.
 *
 * The composer can mount before the sidecar answers (the window boots faster than the Python
 * process), and only the transport knows when that changes. A `WeakMap` rather than a module
 * singleton keeps this per-mount and collectable, so repeated mounts in the DOM tests cannot
 * refresh a form that is no longer on screen.
 */
const composerRefreshers = new WeakMap<HTMLFormElement, () => void>();

/**
 * Id for a message this window composed itself. Server ids come from the backend, so a
 * `local-` prefix can never collide with them.
 */
function nextLocalMessageId(): string {
  localMessageCounter += 1;
  return `local-${localMessageCounter}`;
}

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

/** The scroll container holding the conversation. */
function messageListOrThrow(): HTMLElement {
  const list = document.getElementById(MESSAGE_LIST_ID);
  if (list === null) {
    throw new Error(
      `#${MESSAGE_LIST_ID} is not mounted: call mountChat() before rendering messages.`,
    );
  }
  return list;
}

/** The body of a message element; created on demand for elements built outside this module. */
function textBody(): HTMLElement {
  const body = element("div", "message__text");
  body.setAttribute(MESSAGE_TEXT_ATTR, "");
  return body;
}

function bodyOf(message: HTMLElement): HTMLElement {
  const existing = message.querySelector<HTMLElement>(`[${MESSAGE_TEXT_ATTR}]`);
  if (existing !== null) {
    return existing;
  }
  const body = textBody();
  message.append(body);
  return body;
}

function isPinnedToBottom(list: HTMLElement): boolean {
  return list.scrollHeight - list.scrollTop - list.clientHeight <= PIN_THRESHOLD_PX;
}

function followStream(list: HTMLElement, wasPinned: boolean): void {
  if (wasPinned) {
    list.scrollTop = list.scrollHeight;
  }
}

/**
 * Returns the message element for `msgId`, creating it when absent.
 *
 * Creation order is call order, which is why a stream that creates two messages in one tick
 * still renders them in the order the backend produced them.
 */
function ensureMessage(list: HTMLElement, msgId: string, role: MessageRole): HTMLElement {
  if (msgId.trim().length === 0) {
    throw new Error("A message needs a non-empty id: the element id is the streaming target.");
  }

  const existing = document.getElementById(msgId);
  if (existing !== null) {
    if (existing.dataset.role === undefined) {
      throw new Error(`Element id "${msgId}" already belongs to something that is not a message.`);
    }
    return existing;
  }

  const message = element("article", `message message--${role}`);
  message.id = msgId;
  // The marker doubles as the "is this one of ours?" check above.
  message.dataset.role = role;
  message.append(
    element("span", "message__author", role === "user" ? "You" : APP_NAME),
    textBody(),
  );

  list.querySelector(`[${EMPTY_ATTR}]`)?.remove();
  list.append(message);
  return message;
}

/**
 * Renders a whole message (replace-style).
 *
 * Used for locally composed messages and for anything that arrives complete. Calling it twice
 * with the same id replaces the text instead of duplicating the bubble.
 */
export function renderMessage(init: MessageInit): HTMLElement {
  const list = messageListOrThrow();
  const wasPinned = isPinnedToBottom(list);
  const message = ensureMessage(list, init.id, init.role);
  bodyOf(message).textContent = init.text ?? "";
  followStream(list, wasPinned);
  return message;
}

/**
 * Tags a sent row with the request it made ("chat" or "task"), replacing any earlier tag.
 *
 * The tag is a visible chip, not a data attribute: the person must be able to tell a chat
 * message from a control task without reading the panel, and `data-kind` is only there so a test
 * can assert the same fact without matching copy.
 */
function labelKind(messageId: string, kind: "chat" | "task", text: string, warn = false): void {
  const message = document.getElementById(messageId);
  if (message === null || message.dataset.role === undefined) {
    return;
  }
  message.dataset.kind = kind;
  message.querySelector(".message__kind")?.remove();
  const chip = element("span", "message__kind", text);
  chip.title = kind === "task" ? "Sent as a computer-control task" : "Sent as a chat message";
  if (warn) {
    chip.classList.add("message__kind--warn");
  }
  message.append(chip);
}

/**
 * Appends `text` to the message `msgId`, creating the message on first use.
 *
 * This is the seam the core-chat sub-plan drives from SSE: it does not know or care whether
 * the message already exists. Text arrives as a text node, so partial markup in a stream
 * (`"<scr"`, `"ipt>"`) can never become an element.
 *
 * Returns the message element for callers that want to inspect or scroll to it.
 */
export function renderDelta(msgId: string, text: string): HTMLElement {
  const list = messageListOrThrow();
  const wasPinned = isPinnedToBottom(list);
  const message = ensureMessage(list, msgId, "assistant");
  if (text.length > 0) {
    bodyOf(message).append(document.createTextNode(text));
  }
  followStream(list, wasPinned);
  return message;
}

/**
 * Builds the composer: the chat path (Send / Enter) and the task path (Run as task / Ctrl+Enter).
 *
 * The two actions are separate requests on purpose — a chat message is `POST /chat` and a task is
 * `POST /control/tasks`, and there is no intent routing between them (SP-6 5.4). The task action
 * is only enabled by a `/control/status` answer that says control is available; when the answer
 * says it is not, the sidecar's own `detail` is drawn next to the action instead of a generic
 * "unavailable".
 */
function buildComposer(
  root: ParentNode,
  list: HTMLElement,
  backend: ChatBackend | undefined,
  control: ControlClient | null,
): HTMLFormElement {
  const label = element("label", "visually-hidden", "Message");
  label.setAttribute("for", COMPOSER_ID);

  const composer = element("textarea", "composer__input");
  composer.id = COMPOSER_ID;
  composer.rows = 1;
  composer.placeholder = "Message Allice…";
  composer.spellcheck = true;
  composer.setAttribute("aria-describedby", "composer-hint");

  const send = element("button", "button", "Send");
  send.type = "submit";

  const task = element("button", "button button--task", TASK_ACTION_TEXT);
  task.type = "button";
  task.id = TASK_ACTION_ID;
  task.title = "Send this as a computer-control task (Ctrl+Enter)";
  task.setAttribute("aria-describedby", TASK_STATE_ID);
  // Nothing may start before the status read says it can — and never without a client.
  task.disabled = true;

  const hint = element(
    "p",
    "composer__hint",
    "Enter sends chat · Ctrl+Enter runs it as a task · Shift+Enter adds a line.",
  );
  hint.id = "composer-hint";

  const taskState = element(
    "p",
    "composer__task-state",
    control === null ? TASK_NO_CLIENT_TEXT : TASK_CHECKING_TEXT,
  );
  taskState.id = TASK_STATE_ID;
  taskState.setAttribute("role", "status");
  taskState.setAttribute("aria-live", "polite");
  taskState.dataset.state = control === null ? "unavailable" : "checking";

  const footer = element("div", "composer__footer");
  footer.append(hint, taskState);

  const form = element("form", "composer");
  form.append(label, composer, send, task, footer);
  form.dataset.control = control === null ? "unavailable" : "checking";

  /** Draws one `/control/status` answer: the action's enabled state and the reason when not. */
  const applyStatus = (snapshot: ControlStatusSnapshot): void => {
    const available = control !== null && snapshot.available;
    task.disabled = !available;
    form.dataset.control = available ? "available" : "unavailable";
    taskState.dataset.state = available ? "available" : "unavailable";
    if (available) {
      taskState.textContent = "";
      taskState.hidden = true;
      return;
    }
    taskState.textContent = snapshot.detail ?? TASK_UNAVAILABLE_TEXT;
    taskState.hidden = false;
  };

  /**
   * Re-reads `/control/status`; a slower answer can never overwrite a newer one.
   *
   * The state is read per composer open rather than once at boot, which is what makes a
   * permissions switch change apply without a reload (5.4 c). A read failure is drawn as an
   * unavailability reason — never thrown at an event handler.
   */
  let latestRead = 0;
  const refresh = (): void => {
    if (control === null) {
      return;
    }
    const read = latestRead + 1;
    latestRead = read;
    void control.status().then(
      (snapshot) => {
        if (read === latestRead) {
          applyStatus(snapshot);
        }
      },
      (error: unknown) => {
        if (read === latestRead) {
          applyStatus({ available: false, enabled: false, detail: messageOf(error) });
        }
      },
    );
  };

  const submitChat = (): void => {
    const text = composer.value;
    if (text.trim().length === 0) {
      return;
    }

    const id = nextLocalMessageId();
    // Snapshot before the new message joins the list: the backend wants the *prior* turns.
    const history = backend === undefined ? [] : conversationHistory(list);
    renderMessage({ id, role: "user", text });
    labelKind(id, "chat", CHAT_ROW_LABEL);
    composer.value = "";
    composer.focus();

    if (backend !== undefined) {
      void sendTurn(backend, id, text, history);
    }
  };

  const submitTask = (): void => {
    const text = composer.value;
    if (text.trim().length === 0 || control === null || task.disabled) {
      return;
    }

    const id = nextLocalMessageId();
    renderMessage({ id, role: "user", text });
    labelKind(id, "task", TASK_ROW_LABEL);
    composer.value = "";
    composer.focus();

    void (async () => {
      let refusal: string | null = null;
      try {
        const started = await control.startTask(text);
        if (!started.ok || !started.available) {
          refusal = started.detail ?? TASK_UNAVAILABLE_TEXT;
        }
      } catch (error) {
        refusal = messageOf(error);
      }
      if (refusal === null) {
        // The task is running: `task.started`/`task.step` paint the existing panel (2.4).
        return;
      }
      // The sidecar's own wording, verbatim, in the panel — never a generic "something failed".
      showTaskRefusal(root, refusal);
      labelKind(id, "task", TASK_ROW_REFUSED_LABEL, true);
      // A refusal is usually the availability having changed under us; re-read so the action's
      // enabled state and reason agree with it.
      refresh();
    })();
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submitChat();
  });

  // The explicit action next to Send: the same submitTask path as Ctrl+Enter.
  task.addEventListener("click", submitTask);

  // Enter sends chat, Ctrl+Enter runs the same text as a task, Shift+Enter inserts a newline,
  // and IME composition never submits mid-word. The modifier is checked *after* the shift guard,
  // so Ctrl+Shift+Enter is still a newline rather than a surprise task.
  composer.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) {
      return;
    }
    event.preventDefault();
    if (event.ctrlKey) {
      if (task.disabled) {
        // The reason is already on screen; refreshing means a switch flipped in Settings applies
        // without the person reopening the window.
        refresh();
        return;
      }
      submitTask();
      return;
    }
    submitChat();
  });

  // "Composer open" is two signals, mirroring `attachComposerFocus`: the composer taking the
  // keyboard (click, tab) and the native window coming back from Settings. Both are cheap reads
  // of one loopback route, and both are dropped once a remount has replaced this form.
  const stopWatchingOpen = (): void => {
    window.removeEventListener("focus", onWindowFocus);
    document.removeEventListener("visibilitychange", onVisibility);
  };
  const onWindowFocus = (): void => {
    if (!form.isConnected) {
      stopWatchingOpen();
      return;
    }
    refresh();
  };
  const onVisibility = (): void => {
    if (document.visibilityState === "visible") {
      onWindowFocus();
    }
  };
  form.addEventListener("focusin", refresh);
  if (control !== null) {
    window.addEventListener("focus", onWindowFocus);
    document.addEventListener("visibilitychange", onVisibility);
  }
  composerRefreshers.set(form, refresh);

  refresh();
  return form;
}

/**
 * Whether the page currently holds the keyboard.
 *
 * A wrapper rather than the bare method: passing `document.hasFocus` around by reference would
 * call it unbound, and Chromium rejects that with "Illegal invocation".
 */
function documentHasFocus(): boolean {
  return document.hasFocus();
}

/**
 * Gives the caret to the composer, at the end of whatever draft is already there.
 *
 * Returns whether it moved the focus, so a caller can tell a real focus from a no-op. The
 * draft is never touched: this is the window appearing, not a submit. The caret position is
 * set explicitly because Chromium's own `focus()` caret placement is not a contract.
 */
export function focusComposer(hasFocus: () => boolean = documentHasFocus): boolean {
  const composer = document.getElementById(COMPOSER_ID);
  if (
    !(composer instanceof HTMLTextAreaElement) ||
    composer === document.activeElement ||
    !hasFocus()
  ) {
    return false;
  }

  composer.focus();
  composer.setSelectionRange(composer.value.length, composer.value.length);
  return true;
}

/**
 * Focuses the composer whenever this page gains the keyboard or becomes visible again.
 *
 * Two signals, because they answer different questions: `focus` is the browsing context gaining
 * the keyboard (a tray "Show chat" or "Open chat", or a click on the page), while
 * `visibilitychange → visible` is the native window coming back from hidden — WebView2 flips
 * the page's visibility there, and that transition need not also dispatch `focus`. The
 * attach-time check covers a boot where the window was created already focused: that `focus`
 * event fired before this listener existed.
 *
 * Returns a detach function, mirroring {@link attachBackend}.
 */
export function attachComposerFocus(hasFocus: () => boolean = documentHasFocus): () => void {
  const onFocus = (): void => {
    focusComposer(hasFocus);
  };
  const onVisibility = (): void => {
    // A hidden page must not take the caret; only the return to `visible` is interesting.
    if (document.visibilityState === "visible") {
      focusComposer(hasFocus);
    }
  };

  window.addEventListener("focus", onFocus);
  document.addEventListener("visibilitychange", onVisibility);

  if (hasFocus()) {
    focusComposer(hasFocus);
  }

  return () => {
    window.removeEventListener("focus", onFocus);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}

/**
 * Sends one turn; failures become an error bubble instead of an exception in an event handler.
 *
 * `POST /chat` only acknowledges the turn: the reply (and any model failure) arrives on the
 * event stream, keyed by the returned `turnId`.
 */
async function sendTurn(
  backend: ChatBackend,
  userMessageId: string,
  text: string,
  history: readonly ChatHistoryEntry[],
): Promise<void> {
  try {
    await backend.postChat(text, history);
  } catch (error) {
    renderErrorBubble(`error-${userMessageId}`, messageOf(error));
  }
}

/** The conversation so far, in DOM order — the same order the user sees it. */
function conversationHistory(list: HTMLElement): ChatHistoryEntry[] {
  const entries: ChatHistoryEntry[] = [];
  for (const node of list.querySelectorAll<HTMLElement>(".message[data-role]")) {
    if (node.classList.contains("message--error")) {
      continue;
    }
    const role = node.dataset.role;
    if (role !== "user" && role !== "assistant") {
      continue;
    }
    const content = node.querySelector<HTMLElement>(`[${MESSAGE_TEXT_ATTR}]`)?.textContent ?? "";
    if (content.trim().length === 0) {
      continue;
    }
    entries.push({ role, content });
  }
  return entries;
}

/**
 * Removes a trailing mood tag from finished text.
 *
 * The backend already strips it while streaming; this is the client-side guarantee the
 * sub-plan asks for, so a model that disobeys the prompt can never leave `[mood:…]` on screen.
 */
export function stripMoodTag(text: string): string {
  return MOOD_TAG.test(text) ? text.replace(MOOD_TAG, "").trimEnd() : text;
}

function renderErrorBubble(id: string, detail: string): void {
  // Reuses the normal bubble, so an error is styled like a message but never mistaken for one.
  const message = renderMessage({ id, role: "assistant", text: `Reply failed — ${detail}` });
  message.classList.add("message--error");
  message.setAttribute("role", "alert");
}

function showModel(turnId: string, model: string): void {
  // Creating the bubble here (empty delta) means the footer exists even before any text.
  const message = renderDelta(turnId, "");
  message.querySelector(".message__model")?.remove();
  const footer = element("span", "message__model", model);
  footer.title = `Model: ${model}`;
  message.append(footer);
}

function finishReply(turnId: string): void {
  const message = document.getElementById(turnId);
  if (message === null || message.dataset.role === undefined) {
    return;
  }
  const body = message.querySelector<HTMLElement>(`[${MESSAGE_TEXT_ATTR}]`);
  if (body !== null) {
    const current = body.textContent ?? "";
    const cleaned = stripMoodTag(current);
    if (cleaned !== current) {
      body.textContent = cleaned;
    }
  }
  message.dataset.state = "done";
}

function showMood(turnId: string, mood: string, intensity: number): void {
  const message = document.getElementById(turnId) ?? renderDelta(turnId, "");
  message.querySelector(".message__mood")?.remove();
  const chip = element("span", "message__mood", mood);
  chip.title = `${mood} (${Math.round(intensity * 100)}%)`;
  message.append(chip);
}

function showTurnError(turnId: string, detail: string): void {
  renderErrorBubble(`error-${turnId}`, detail);
  const message = document.getElementById(turnId);
  if (message !== null) {
    message.dataset.state = "error";
  }
}

function renderStatus(root: ParentNode, status: BackendStatus): void {
  const chip = root.querySelector<HTMLElement>(`#${STATUS_ID}`);
  if (chip === null) {
    return;
  }
  const label = STATUS_LABELS[status.state];
  if (chip.textContent !== label) {
    chip.textContent = label;
  }
  chip.dataset.state = status.state;
  chip.classList.toggle("chip--ok", status.state === "connected");
  chip.classList.toggle("chip--error", status.state === "error");
  chip.title = status.detail ?? `backend ${status.state}`;
}

function showBackendNotice(root: ParentNode, status: BackendStatusEvent): void {
  const chip = root.querySelector<HTMLElement>(`#${STATUS_ID}`);
  if (chip !== null) {
    // The chip stays transport-accurate; `backend.status` is the *application* state.
    chip.dataset.backend = status.state;
  }
  const notice = root.querySelector<HTMLElement>(`#${NOTICE_ID}`);
  if (notice === null) {
    return;
  }
  const failed = status.state === "error";
  notice.hidden = !failed;
  notice.textContent = failed ? status.detail : "";
}

/**
 * Binds the window to a backend: events into the message list, transport state into the chip,
 * control events into the task panel.
 *
 * Returns a detach function, so the settings window or a later sub-plan can rebind without
 * leaking handlers.
 */
export function attachBackend(root: ParentNode, backend: ChatBackend): () => void {
  renderStatus(root, backend.status());
  const offs: Array<() => void> = [
    backend.on("reply.start", ({ turnId, model }) => {
      showModel(turnId, model);
    }),
    backend.on("reply.delta", ({ turnId, text }) => {
      renderDelta(turnId, text);
    }),
    backend.on("reply.done", ({ turnId }) => {
      finishReply(turnId);
    }),
    backend.on("reply.mood", ({ turnId, mood, intensity }) => {
      showMood(turnId, mood, intensity);
    }),
    backend.on("reply.error", ({ turnId, detail }) => {
      showTurnError(turnId, detail);
    }),
    backend.on("backend.status", (status) => {
      showBackendNotice(root, status);
    }),
    backend.onStatus((status) => {
      renderStatus(root, status);
      // A stream that drops and comes back is the port-independent proof that the sidecar was
      // replaced (SP-8 1.2): `/events` only ends when the process does.
      noteTransportStatus(root, status);
      // The composer's task action is gated by a REST read that may run before the sidecar is
      // up (the window boots faster than the Python process). Re-reading on "connected" is what
      // makes the action light up on its own once the backend is reachable (5.4 c).
      if (status.state === "connected") {
        const form = root.querySelector<HTMLFormElement>("form.composer");
        if (form !== null) {
          composerRefreshers.get(form)?.();
        }
      }
    }),
    // The control channel's six names (SP-6 node 2.4(e)): authorised the moment they are listed
    // in CHAT_EVENT_NAMES and decoded above the chat guard, and rendered read-only. They are
    // subscribed through the panel module so there is exactly one list of them — a name added
    // there cannot be half-wired here.
    ...attachTaskPanel(root, backend),
    // The proposal review card (SP-7 node 4.2(e)): one name, its own module, the same composition —
    // the card owns its buttons and its client, so nothing about it leaks into the chat wiring.
    ...attachProposalCard(root, backend),
  ];

  // The supervisor's own state (SP-8 1.2): only its raw port distinguishes a replaced sidecar from
  // a reconnect on the same one, and the task panel is the surface that has to know. Optional,
  // because a shell-only mount has no supervisor to listen to.
  const offSupervisor = backend.onSupervisor?.((status) => {
    noteSupervisorStatus(root, status);
  });
  if (offSupervisor !== undefined) {
    offs.push(offSupervisor);
  }

  return () => {
    for (const off of offs) {
      off();
    }
  };
}

/** Mounts the window and connects it to the real sidecar. The app's entry point. */
export function startChat(
  root: HTMLElement,
  backend: ChatBackend = backendClient,
  control: ControlClient = controlClient,
): HTMLElement {
  const list = mountChat(root, { backend, control });
  attachBackend(root, backend);
  // Page-lifetime listener, like the backend binding above: the window lives as long as the
  // process, so the detach is deliberately dropped. Registered here and not in `mountChat`,
  // which the DOM tests mount repeatedly and must leave with no global handlers attached.
  attachComposerFocus();
  void backend.connect().catch((error: unknown) => {
    console.error("[allice] could not start the chat backend", error);
  });
  return list;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Renders the chat shell into `root` and returns the message list.
 *
 * Idempotent from the caller's point of view: the window boots exactly once, and later
 * sub-plans only stream into the list this returns. Passing a backend wires the composer;
 * without one the window stays a local echo (the DOM tests' mode).
 */
export function mountChat(root: HTMLElement, options: ChatOptions = {}): HTMLElement {
  const status = element("p", "chip", STATUS_TEXT);
  status.id = STATUS_ID;
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.title = "Connecting to the local Allice core…";

  const notice = element("p", "chat__notice", "");
  notice.id = NOTICE_ID;
  notice.hidden = true;
  notice.setAttribute("role", "status");
  notice.setAttribute("aria-live", "polite");

  const statusBlock = element("div", "chat__status");
  statusBlock.append(status, notice);

  const brand = element("div", "chat__brand");
  brand.append(
    element("span", "chat__name", APP_NAME),
    element("span", "chat__tagline", "Desktop companion"),
  );

  const header = element("header", "chat__header");
  header.append(brand, statusBlock);

  // The control channel's slot (SP-6 2.4(c)): reserved here, empty and hidden until a task
  // starts, so a monitoring surface cannot pop into existence and shift the layout mid-turn.
  const panel = element("section", "task-panel");
  panel.id = TASK_PANEL_ID;
  panel.hidden = true;
  panel.setAttribute("aria-label", "Computer-control task");

  // The skill-proposal slot (SP-7 node 4.2): reserved here, empty and hidden until a proposal
  // arrives, for the same reason as the task panel — a widget that pops into existence shifts the
  // layout mid-turn. It is deliberately *not* the message list: cards are not conversation turns.
  const proposals = element("section", "proposal-cards");
  proposals.id = PROPOSAL_LIST_ID;
  proposals.hidden = true;
  proposals.setAttribute("aria-label", "Skill proposals");

  const list = element("div", "chat__messages");
  list.id = MESSAGE_LIST_ID;
  list.tabIndex = 0;
  list.setAttribute("role", "log");
  list.setAttribute("aria-live", "polite");
  list.setAttribute("aria-label", "Conversation");

  const empty = element(
    "p",
    "chat__empty",
    "No messages yet. Say hello — the reply streams in once the backend is connected.",
  );
  empty.setAttribute(EMPTY_ATTR, "");
  list.append(empty);

  const shell = element("div", "chat");
  shell.append(
    header,
    panel,
    proposals,
    list,
    buildComposer(root, list, options.backend, options.control ?? null),
  );

  root.replaceChildren(shell);
  return list;
}
