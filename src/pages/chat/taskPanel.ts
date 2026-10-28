/**
 * The task panel: the chat window's **read-only** mirror of the computer-control channel (SP-6 2.4).
 *
 * It shows what Allice is doing — the task in the person's own words, one row per step, and a
 * waiting row for an action that needs an answer — and nothing else. It is deliberately *not* a
 * decision surface: only the confirm window answers `permission.request` (R-009), so this module
 * holds no sidecar client and posts nothing. The Review button only brings that window to the
 * front (`show_confirm`), which is also how a request the person closed without answering is
 * surfaced again — the page draws the oldest request, so a fresh announcement must re-open it.
 *
 * Three rules the renderer keeps:
 *
 * * **Text only.** `summary` and `target` arrive already panel-safe from `redact.task_summary`
 *   (bounded, path-free, secret-free) and are inserted through `textContent`. The panel never asks
 *   for raw tool arguments, because the wire does not carry them.
 * * **A task it did not see start is ignored.** Rows are keyed to the id `task.started` set, so a
 *   late `task.step` or a `permission.*` for another task cannot attach itself to this one.
 * * **A confirmation is never dropped for lack of a row.** `show_confirm` is invoked for every
 *   `permission.request`, even when the row was skipped (see {@link renderTaskEvent}).
 *
 * State lives in the DOM, like the rest of the chat window: the section carries `data-task-id` and
 * `data-state`, so nothing module-level survives a remount and no table can drift from what the
 * person sees.
 */

import type { BackendClient, ChatEventPayloads } from "../../shared/api";

/** The section `mountChat` reserves between the header and the message list. */
export const TASK_PANEL_ID = "task-panel";

/** The IPC command that raises the confirmation window (registered in `src-tauri/src/main.rs`). */
export const SHOW_CONFIRM_COMMAND = "show_confirm";

/** The waiting row's copy. 2.4(d) pins the wording; it names the one place an answer is given. */
export const PENDING_PERMISSION_TEXT =
  "Waiting for confirmation — answer in the confirmation window";

/** The heading in front of the sidecar's own wording when a task never started (5.4 a). */
export const TASK_REFUSED_HEADING = "Task not started";

/** The six names the panel renders. Every one of them is subscribed in `attachTaskPanel`. */
export type TaskEventName =
  | "task.started"
  | "task.step"
  | "task.done"
  | "task.error"
  | "permission.request"
  | "permission.resolved";

/**
 * The part of the transport the panel needs. Structural, so the tests pass a fake and importing
 * this module never constructs a real client.
 */
export type TaskBackend = Pick<BackendClient, "on">;

/** The same pair, as a discriminated union, so the switch below narrows `payload` by `name`. */
type TaskEvent =
  | { readonly name: "task.started"; readonly payload: ChatEventPayloads["task.started"] }
  | { readonly name: "task.step"; readonly payload: ChatEventPayloads["task.step"] }
  | { readonly name: "task.done"; readonly payload: ChatEventPayloads["task.done"] }
  | { readonly name: "task.error"; readonly payload: ChatEventPayloads["task.error"] }
  | {
      readonly name: "permission.request";
      readonly payload: ChatEventPayloads["permission.request"];
    }
  | {
      readonly name: "permission.resolved";
      readonly payload: ChatEventPayloads["permission.resolved"];
    };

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

/** The panel section, or `null` on a surface that never reserved one (a bare message list). */
function panelOrNull(root: ParentNode): HTMLElement | null {
  return root.querySelector<HTMLElement>(`#${TASK_PANEL_ID}`);
}

function stepCountText(steps: number): string {
  return steps === 1 ? "1 step" : `${steps} steps`;
}

function askForConfirmationWindow(): void {
  void openConfirmWindow();
}

/**
 * Raises (or focuses) the confirmation window.
 *
 * Never throws: outside Tauri there is no IPC bridge at all, and a refused command must not take
 * the event handler down — the reading row stays, and Review can ask again.
 */
async function openConfirmWindow(): Promise<void> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke(SHOW_CONFIRM_COMMAND);
  } catch (error) {
    console.error("[allice] the confirmation window could not be opened", error);
  }
}

// --- panel construction ---------------------------------------------------

/**
 * Starts a fresh task: the header (task text + step count) and an empty step list, collapsed.
 *
 * Building the body here rather than at mount is what keeps `mountChat` an empty hidden section —
 * the chat DOM tests read `root.querySelector("button")` and must keep finding Send.
 */
function startTask(panel: HTMLElement, text: string, taskId: string): void {
  panel.dataset.taskId = taskId;
  panel.dataset.state = "running";
  panel.hidden = false;

  const summary = element("summary", "task-panel__summary");
  const label = element("span", "task-panel__text", text);
  // The full text can be longer than one collapsed line; the tooltip keeps it reachable.
  label.title = text;
  const count = element("span", "task-panel__count", stepCountText(0));
  count.setAttribute("aria-live", "polite");
  summary.append(label, count);

  const steps = element("ol", "task-panel__steps");
  steps.setAttribute("aria-label", "Steps");

  const details = element("details", "task-panel__details");
  details.append(summary, steps);
  panel.replaceChildren(details);
}

function detailsOf(panel: HTMLElement): HTMLDetailsElement | null {
  return panel.querySelector<HTMLDetailsElement>("details.task-panel__details");
}

/**
 * Announces that a task the person asked for did not start, in the sidecar's own words (5.4 a).
 *
 * The detail is inserted verbatim as text: a refusal is not a generic failure, and "computer
 * control is switched off in Settings" is the only thing that tells the person what to change.
 * The row is **additive** — `task.started` replaces the panel's content, so the next task clears
 * it, and a refusal that arrives while another task is running does not wipe that task's steps
 * (which would also break `task.step`'s "the task I saw start" check).
 */
export function showTaskRefusal(root: ParentNode, detail: string): void {
  const panel = panelOrNull(root);
  if (panel === null) {
    return;
  }
  panel.hidden = false;
  panel.querySelector(".task-panel__refusal")?.remove();

  const refusal = element("p", "task-panel__refusal");
  refusal.setAttribute("role", "alert");
  refusal.append(
    element("span", "task-panel__refusal-heading", `${TASK_REFUSED_HEADING} — `),
    element("span", "task-panel__refusal-detail", detail),
  );

  // Only claim the panel's state when there is no task on screen to lose. A running task keeps
  // `data-state="running"`, because that is what lets its next step through.
  if (detailsOf(panel) === null) {
    panel.dataset.state = "refused";
  }
  panel.append(refusal);
}

function stepListOf(panel: HTMLElement): HTMLOListElement | null {
  return panel.querySelector<HTMLOListElement>("ol.task-panel__steps");
}

function setStepCount(panel: HTMLElement, steps: number): void {
  const count = panel.querySelector<HTMLElement>(".task-panel__count");
  if (count !== null) {
    count.textContent = stepCountText(steps);
  }
}

/** The terminal line ("Done — 3 steps", "Failed — …"), created once and then updated. */
function setFooter(panel: HTMLElement, text: string, tone: "done" | "stopped" | "error"): void {
  const details = detailsOf(panel);
  if (details === null) {
    return;
  }
  let footer = details.querySelector<HTMLElement>(".task-panel__footer");
  if (footer === null) {
    footer = element("p", "task-panel__footer");
    footer.setAttribute("role", "status");
    details.append(footer);
  }
  footer.textContent = text;
  footer.dataset.tone = tone;
}

/** The list holding the waiting rows, above the steps: a pending question outranks history. */
function permissionListOf(details: HTMLDetailsElement): HTMLUListElement {
  const existing = details.querySelector<HTMLUListElement>("ul.task-panel__permissions");
  if (existing !== null) {
    return existing;
  }
  const list = element("ul", "task-panel__permissions");
  list.setAttribute("aria-label", "Waiting for confirmation");
  const steps = details.querySelector("ol.task-panel__steps");
  if (steps === null) {
    details.append(list);
  } else {
    steps.before(list);
  }
  return list;
}

// --- renderers ------------------------------------------------------------

function addStep(panel: HTMLElement, step: ChatEventPayloads["task.step"]): void {
  // 2.4(d): a step for a task this panel did not see start is ignored, not guessed at.
  if (panel.dataset.taskId !== step.taskId || panel.dataset.state !== "running") {
    return;
  }
  const list = stepListOf(panel);
  if (list === null) {
    return;
  }

  const row = element("li", "task-panel__step");
  row.append(
    element(
      "span",
      "task-panel__line",
      `${step.index} · ${step.tool} · ${step.target} · ${step.status}`,
    ),
  );
  row.dataset.status = step.status;
  row.dataset.index = String(step.index);
  if (step.detail !== undefined && step.detail.length > 0) {
    row.append(element("span", "task-panel__detail", step.detail));
  }
  list.append(row);
  setStepCount(panel, list.querySelectorAll(".task-panel__step").length);
}

function finishTask(panel: HTMLElement, done: ChatEventPayloads["task.done"]): void {
  // A late event may not rewrite an end that already happened: the first terminal event wins.
  if (panel.dataset.taskId !== done.taskId || panel.dataset.state !== "running") {
    return;
  }
  // `ok: false` is a task that stopped short, not a failure: it gets its own tone so the two are
  // never confused in a screenshot.
  panel.dataset.state = done.ok ? "done" : "stopped";
  setStepCount(panel, done.steps);
  setFooter(
    panel,
    done.ok
      ? `Done — ${stepCountText(done.steps)}`
      : `Stopped short — ${stepCountText(done.steps)}`,
    done.ok ? "done" : "stopped",
  );
}

function failTask(panel: HTMLElement, error: ChatEventPayloads["task.error"]): void {
  if (panel.dataset.taskId !== error.taskId || panel.dataset.state !== "running") {
    return;
  }
  panel.dataset.state = "error";
  setFooter(panel, `Failed — ${error.detail}`, "error");
}

/**
 * Adds the read-only waiting row.
 *
 * The row says what would run (the panel-safe summary) and where to answer; it offers no decision
 * of its own. Skipped for a task the panel is not showing — the window is still raised by
 * {@link renderTaskEvent}, so nothing is dropped from the person's view.
 */
function notePermission(
  panel: HTMLElement,
  request: ChatEventPayloads["permission.request"],
): void {
  if (panel.dataset.taskId !== request.taskId) {
    return;
  }
  const details = detailsOf(panel);
  if (details === null) {
    return;
  }

  const waiting = details.querySelectorAll<HTMLElement>(".task-panel__permission");
  for (const row of waiting) {
    // A replayed announcement must not draw the same question twice.
    if (row.dataset.requestId === request.requestId) {
      return;
    }
  }

  const row = element("li", "task-panel__permission");
  row.dataset.requestId = request.requestId;
  row.append(element("p", "task-panel__permission-summary", request.summary));

  const copy = element("p", "task-panel__permission-wait", PENDING_PERMISSION_TEXT);
  copy.setAttribute("aria-live", "polite");

  const review = element("button", "task-panel__review", "Review");
  review.type = "button";
  review.title = "Bring the confirmation window to the front";
  review.addEventListener("click", askForConfirmationWindow);

  row.append(copy, review);
  permissionListOf(details).append(row);
  // Expanded on purpose: a question the person cannot see is a question that times out.
  details.open = true;
}

function resolvePermission(
  panel: HTMLElement,
  resolved: ChatEventPayloads["permission.resolved"],
): void {
  for (const row of panel.querySelectorAll<HTMLElement>(".task-panel__permission")) {
    if (row.dataset.requestId === resolved.requestId) {
      row.remove();
      return;
    }
  }
}

/**
 * The pair as a discriminated union.
 *
 * The assertion is confined to this constructor and is sound because the only production callers
 * are the six typed listeners below, where `backend.on(name, …)` hands over the payload that
 * matches the name. Everything downstream switches on `event.name` and is checked by the compiler.
 */
function taskEvent(name: TaskEventName, payload: ChatEventPayloads[TaskEventName]): TaskEvent {
  return { name, payload } as TaskEvent;
}

/**
 * Renders one event from the control channel into the panel under `root`.
 *
 * Ignored entirely when no panel is mounted, so an embedder that only wants the message list is
 * not forced to reserve one. `permission.request` raises the confirmation window **before** the
 * panel is even looked up: the window is the decision surface, and a request whose row was skipped
 * still has to reach the person.
 */
export function renderTaskEvent(
  root: ParentNode,
  name: TaskEventName,
  payload: ChatEventPayloads[TaskEventName],
): void {
  if (name === "permission.request") {
    askForConfirmationWindow();
  }

  const panel = panelOrNull(root);
  if (panel === null) {
    return;
  }

  const event = taskEvent(name, payload);
  switch (event.name) {
    case "task.started":
      startTask(panel, event.payload.text, event.payload.taskId);
      return;
    case "task.step":
      addStep(panel, event.payload);
      return;
    case "task.done":
      finishTask(panel, event.payload);
      return;
    case "task.error":
      failTask(panel, event.payload);
      return;
    case "permission.request":
      notePermission(panel, event.payload);
      return;
    case "permission.resolved":
      resolvePermission(panel, event.payload);
      return;
  }
}

/**
 * Subscribes the panel to all six names and returns their unsubscribers.
 *
 * The chat window does this through `attachBackend`, which composes this function into its own
 * detach list (one subscription per name, none duplicated); the export exists so a surface that
 * owns only the panel — and the panel's own tests — can bind it the same way.
 */
export function attachTaskPanel(root: ParentNode, backend: TaskBackend): Array<() => void> {
  return [
    backend.on("task.started", (payload) => {
      renderTaskEvent(root, "task.started", payload);
    }),
    backend.on("task.step", (payload) => {
      renderTaskEvent(root, "task.step", payload);
    }),
    backend.on("task.done", (payload) => {
      renderTaskEvent(root, "task.done", payload);
    }),
    backend.on("task.error", (payload) => {
      renderTaskEvent(root, "task.error", payload);
    }),
    backend.on("permission.request", (payload) => {
      renderTaskEvent(root, "permission.request", payload);
    }),
    backend.on("permission.resolved", (payload) => {
      renderTaskEvent(root, "permission.resolved", payload);
    }),
  ];
}
