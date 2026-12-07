/**
 * Minimal DOM helpers for the settings page.
 *
 * No framework: the page is small, and plain DOM keeps the bundle (and the mental model)
 * tiny. Everything that decides *what* to render is a pure function in the sibling modules,
 * so the DOM layer stays a thin projection.
 */

export type ToastKind = "info" | "success" | "error";

interface ElementOptions {
  readonly class?: string;
  readonly text?: string;
  readonly attrs?: Readonly<Record<string, string>>;
}

/** Creates an element with optional class, text, attributes and children. */
export function h<K extends keyof HTMLElementTagNameMap>(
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

const TOAST_TIMEOUT_MS = 6000;

/** Shows a transient status message. Errors are announced assertively. */
export function toast(message: string, kind: ToastKind = "info"): void {
  const item = h("div", {
    class: `toast toast--${kind}`,
    text: message,
    attrs: kind === "error" ? { role: "alert" } : { role: "status" },
  });
  toastHost().append(item);
  window.setTimeout(() => item.remove(), TOAST_TIMEOUT_MS);
}

function toastHost(): HTMLElement {
  const existing = document.getElementById("toast-host");
  if (existing) {
    return existing;
  }
  const host = h("div", { class: "toast-host", attrs: { id: "toast-host" } });
  document.body.append(host);
  return host;
}

/** Human-readable message for an unknown thrown value. */
export function messageOf(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }
  return typeof error === "string" ? error : "unknown error";
}

// ---------------------------------------------------------------------------------------------
// Status tones
// ---------------------------------------------------------------------------------------------

/**
 * The four meanings a status line can carry, and the one vocabulary every tab paints it with.
 *
 * - `good` — a state that works: OK, ready, configured, installed, detected, connected, running.
 * - `error` — a state that does not: failed, unavailable, could not run.
 * - `warning` — a state that needs attention: missing, not installed yet, still loading, unknown.
 * - `neutral` — plain information, which keeps the muted ink it already had.
 */
export type StatusTone = "good" | "warning" | "error" | "neutral";

interface ToneRule {
  readonly tone: StatusTone;
  readonly pattern: RegExp;
}

/**
 * A zero or negated count is not a failure.
 *
 * "3 succeeded, 0 failed" and "No warnings or errors in this session" both contain the words of a
 * failure while saying the opposite, so those phrases are removed before any rule reads the
 * sentence.
 */
const ZERO_COUNT_PATTERNS: readonly RegExp[] = [
  /\b(?:0|no)\s+(?:failed|failures?|errors?|warnings?|problems?)\s+or\s+(?:failed|failures?|errors?|warnings?|problems?)\b/gi,
  /\b(?:0|no)\s+(?:failed|failures?|errors?|warnings?|problems?)\b/gi,
];

const WORKING =
  /\b(?:ready|configured|installed|detected|connected|loaded|synced|available|writable)\b/i;
const SUCCEEDING = /\b(?:works|working|succeeded|success|successful|starts|running|listening)\b/i;

/**
 * The tone rules, in the order they are tried: the first match wins, and that order is the
 * contract.
 *
 * The app's sentences mix causes, so precedence carries meaning: a "may still be starting"
 * qualifier beats the failure word beside it (the engine booting is something to wait for), a
 * failure beats the "ready" that the same sentence mentions elsewhere, and a "not … yet" or
 * "missing" beats the working word it negates.
 */
const TONE_RULES: readonly ToneRule[] = [
  // 1. Explicitly still booting: a state to wait for, even when the sentence names the wait.
  { tone: "warning", pattern: /\bmay still be (?:starting|loading)\b/i },

  // 2. Failures — the app's own vocabulary for "this does not work".
  { tone: "error", pattern: /\bfail(?:ed|ing|s|ure)?\b/i },
  { tone: "error", pattern: /\berrors?\b/i },
  { tone: "error", pattern: /\bunavailable\b/i },
  { tone: "error", pattern: /\bnot available\b/i },
  { tone: "error", pattern: /\b(?:could not|couldn't|cannot|can't)\b/i },
  { tone: "error", pattern: /\bnot (?:working|reachable)\b/i },
  { tone: "error", pattern: /\bdid not (?:finish|start|play|list|answer|open)\b/i },
  { tone: "error", pattern: /\b(?:blocked|unreachable)\b/i },

  // 3. Attention: an absence, a wait, or something the page cannot vouch for.
  { tone: "warning", pattern: /\b(?:not|no|nothing)\b[^.;:]{0,40}\byet\b/i },
  {
    tone: "warning",
    pattern:
      /\bnot (?:installed|downloaded|connected|configured|detected|loaded|ready|bundled|in)\b/i,
  },
  { tone: "warning", pattern: /\b(?:missing|warnings?|degraded|partial|unknown|quarantined)\b/i },
  {
    tone: "warning",
    pattern:
      /\b(?:starting|loading|preparing|checking|reading|contacting|asking the|syncing|downloading|queued|waiting|pending)\b/i,
  },
  { tone: "warning", pattern: /\b(?:restart|quit and reopen|does not start)\b/i },
  { tone: "warning", pattern: /\b(?:never synced|no subscription key|reports no)\b/i },

  // 4. Working states.
  { tone: "good", pattern: /\bok\b/i },
  { tone: "good", pattern: WORKING },
  { tone: "good", pattern: SUCCEEDING },
  { tone: "good", pattern: /\b(?:found|http 2\d\d)\b/i },
];

/**
 * The tone a status sentence carries.
 *
 * Pure and English-only: the app's copy is English, so the words are the contract. Anything the
 * rules do not recognise is `neutral` — an unknown sentence must never shout.
 */
export function statusTone(text: string): StatusTone {
  const sentence = ZERO_COUNT_PATTERNS.reduce(
    (current, pattern) => current.replace(pattern, " "),
    text,
  );
  for (const rule of TONE_RULES) {
    if (rule.pattern.test(sentence)) {
      return rule.tone;
    }
  }
  return "neutral";
}

/** The class list for a status line whose tone is already known (a typed state, not a sentence). */
export function toneClass(tone: StatusTone, base = "hint"): string {
  return `${base} status status--${tone}`;
}

/** The class list for a status line, with the tone read from the sentence it will show. */
export function statusClass(text: string, base = "hint"): string {
  return toneClass(statusTone(text), base);
}

/**
 * Sets a status line's text and its tone class in one step, so the two cannot drift.
 *
 * Called with only the node, it re-classifies what the node already says — which is how a line
 * created with its first sentence gets its first tone.
 */
export function paintStatus(node: HTMLElement, text?: string, base = "hint"): void {
  if (text !== undefined) {
    node.textContent = text;
  }
  node.className = statusClass(node.textContent ?? "", base);
}
