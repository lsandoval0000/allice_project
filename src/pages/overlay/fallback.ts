/**
 * The in-window hint shown when the avatar cannot be drawn.
 *
 * Deliberately DOM-only and free of any Pixi or engine import: it has to work when the renderer
 * failed to initialise, and also when the `cubism4` entry refused to evaluate (it throws at
 * import time when `window.Live2DCubismCore` is missing). That is why this is its own module
 * rather than part of `model.ts`.
 *
 * A blank transparent window is the failure mode this exists to prevent: on a transparent,
 * click-through surface there is nothing else to notice, and the user would reasonably conclude
 * the app is broken.
 */

export interface FallbackContent {
  /** One line: what could not happen. */
  readonly title: string;
  /** What went wrong, in the words the user can act on. */
  readonly detail: string;
  /** What to do about it. */
  readonly hint: string;
  /** Resource that was expected, when the failure is about a missing file. */
  readonly expectedPath?: string;
}

/** Human-readable message for an unknown thrown value (the settings page has its own copy). */
export function describeError(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }
  if (typeof error === "string" && error.trim().length > 0) {
    return error;
  }
  return "unknown error";
}

/**
 * Hides the canvas and renders the hint panel.
 *
 * The canvas is hidden rather than removed: a blank stage behind a solid card is less confusing
 * than a half-mounted `#overlay-root`. Calling this twice replaces the previous panel.
 */
export function renderFallback(content: FallbackContent): void {
  for (const canvas of document.querySelectorAll("canvas")) {
    canvas.hidden = true;
  }
  document.querySelector(".overlay-fallback")?.remove();

  const panel = element("section", "overlay-fallback");
  panel.setAttribute("role", "alert");
  panel.append(
    element("h1", "overlay-fallback__title", content.title),
    element("p", "overlay-fallback__detail", content.detail),
  );
  if (content.expectedPath !== undefined) {
    panel.append(element("p", "overlay-fallback__path", `Expected ${content.expectedPath}`));
  }
  panel.append(element("p", "overlay-fallback__hint", content.hint));

  const host = document.body ?? document.documentElement;
  host.append(panel);
}

function element(tag: "section" | "h1" | "p", className: string, text?: string): HTMLElement {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}
