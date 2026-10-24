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
