/**
 * The installer's GPU one-shot, frontend half (SP-10 1.2).
 *
 * The finish page starts the freshly installed app once with `--gpu-setup "<payload root>"`. The
 * shell notes that root and seeds `ALLICE_PAYLOAD_SOURCE` before the builder spawns the sidecar
 * (`src-tauri/src/handoff.rs`); this module is the other end: it asks Rust for the pending source
 * exactly once, starts the **existing** cuda prefetch job, and draws its progress with the Voice
 * tab's own sentence.
 *
 * No new event and no new vocabulary: `prefetchLine`, `PREFETCH_POLL_MS`, the GPU family list and
 * `GPU_RESTART_COPY` all come from `settings/tabs/voice.ts`, and the request the module sends is
 * the same `{"families":["cuda"]}` the Voice tab's "Add GPU acceleration" button sends.
 *
 * A normal launch carries no flag: `requestSource()` resolves `null`, nothing mounts, nothing is
 * POSTed. `maybeGpuHandoff()` never rejects either, so the chat window boots unchanged when the
 * shell is not there (a browser preview) or the engine is still starting.
 */

import {
  GPU_RESTART_COPY,
  PREFETCH_GPU_FAMILIES,
  PREFETCH_POLL_MS,
  prefetchLine,
} from "../settings/tabs/voice";
import { loadPrefetchStatus, type PrefetchStatus, startPrefetch } from "../settings/voiceApi";
import "./gpuHandoff.css";

/** Rust command that hands the pending payload root over once (`null` afterwards). */
export const GPU_HANDOFF_COMMAND = "gpu_handoff";

/** Total POST attempts: the sidecar can take a while to say hello on a fresh install. */
export const HANDOFF_START_ATTEMPTS = 30;

/** Wait between refused POSTs. */
export const HANDOFF_START_RETRY_MS = 1_000;

/** Upper bound on GETs (one hour at `PREFETCH_POLL_MS`), so a stuck job cannot poll forever. */
export const HANDOFF_MAX_POLLS = 2_400;

export interface GpuHandoffDeps {
  /** `invoke("gpu_handoff")`: the root this launch carried, `null` after the first call. */
  requestSource(): Promise<string | null>;
  /** POST `/voice/prefetch` for cuda; rejects with the refusal's detail. */
  start(): Promise<void>;
  /** GET `/voice/prefetch`; `null` while the engine cannot answer yet. */
  read(): Promise<PrefetchStatus | null>;
  /** Places the row (production: a fixed strip in `document.body`). */
  mount(row: HTMLElement): void;
  /** Test seam. Production uses a real timer. */
  sleep?(ms: number): Promise<void>;
}

/**
 * Runs the one-shot when the launch carried a source; resolves immediately otherwise.
 *
 * The row is the only UI this feature adds, and it is mounted only when there is something to do.
 * A refused POST is retried (the engine may still be booting) and its final detail is rendered;
 * once the job is terminal the row keeps the last sentence - including the restart line - until
 * the person closes it.
 */
export async function runGpuHandoff(deps: GpuHandoffDeps): Promise<void> {
  const source = await deps.requestSource();
  if (source === null || source.trim().length === 0) {
    return;
  }
  const sleep = deps.sleep ?? defaultSleep;
  const row = createRow(source);
  deps.mount(row.element);

  let cancelled = false;
  row.close.addEventListener("click", () => {
    cancelled = true;
    row.element.remove();
  });

  for (let attempt = 1; attempt <= HANDOFF_START_ATTEMPTS; attempt += 1) {
    try {
      await deps.start();
      break;
    } catch (error) {
      if (cancelled) {
        return;
      }
      if (attempt === HANDOFF_START_ATTEMPTS) {
        row.detail.textContent = `Could not start the GPU install: ${messageOf(error)}.`;
        row.finish();
        return;
      }
      await sleep(HANDOFF_START_RETRY_MS);
    }
  }
  if (cancelled) {
    return;
  }

  for (let poll = 0; poll < HANDOFF_MAX_POLLS; poll += 1) {
    if (cancelled) {
      return;
    }
    const status = await deps.read();
    if (cancelled) {
      return;
    }
    row.detail.textContent = statusLine(status);
    if (status !== null && status.state !== "running") {
      row.finish();
      return;
    }
    await sleep(PREFETCH_POLL_MS);
  }
  row.finish();
}

/**
 * Production wiring, called once from `src/main.ts` after the chat mounts.
 *
 * Every seam fails soft: without Tauri IPC (a browser preview) or without the flag, this resolves
 * without touching the page. The command is the only new IPC surface, and it returns the pending
 * root once (`src-tauri/src/handoff.rs::gpu_handoff`).
 */
export async function maybeGpuHandoff(): Promise<void> {
  try {
    await runGpuHandoff({
      requestSource: async () => {
        const { invoke } = await import("@tauri-apps/api/core");
        const value = await invoke<string | null>(GPU_HANDOFF_COMMAND);
        return typeof value === "string" && value.trim().length > 0 ? value : null;
      },
      start: async () => {
        // Same request the Voice tab's GPU button sends; a refusal is a rejection with its detail.
        const result = await startPrefetch(PREFETCH_GPU_FAMILIES);
        if (!result.ok) {
          throw new Error(result.detail);
        }
      },
      read: async () => await loadPrefetchStatus(),
      mount: (element) => {
        document.body.append(element);
      },
    });
  } catch (error) {
    console.error("[allice] the GPU hand-off did not run", error);
  }
}

interface HandoffRow {
  readonly element: HTMLElement;
  readonly detail: HTMLElement;
  readonly close: HTMLButtonElement;
  finish(): void;
}

/** The row: a title, the Voice tab's sentence, the payload root, and Close. */
function createRow(source: string): HandoffRow {
  const element = document.createElement("aside");
  element.className = "gpu-handoff";
  element.setAttribute("role", "status");
  element.setAttribute("aria-live", "polite");

  const title = document.createElement("p");
  title.className = "gpu-handoff__title";
  title.textContent = "Adding GPU acceleration";

  const close = document.createElement("button");
  close.type = "button";
  close.className = "gpu-handoff__close";
  close.textContent = "Close";

  const detail = document.createElement("p");
  detail.className = "gpu-handoff__detail";
  detail.textContent = prefetchLine(null);

  const origin = document.createElement("p");
  origin.className = "gpu-handoff__source";
  origin.textContent = source;
  origin.title = source;

  element.append(title, close, detail, origin);
  return {
    element,
    detail,
    close,
    finish: () => {
      element.classList.add("gpu-handoff--done");
    },
  };
}

/**
 * The Voice tab's sentence, plus the restart line if a terminal status requires one and the
 * sentence did not already carry it. `prefetchLine` owns the wording today; this only guarantees
 * the one sentence a person must act on can never be dropped by a future rephrasing.
 */
function statusLine(status: PrefetchStatus | null): string {
  const line = prefetchLine(status);
  if (status?.restartRequired === true && !line.includes(GPU_RESTART_COPY)) {
    return `${line} ${GPU_RESTART_COPY}`;
  }
  return line;
}

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    globalThis.setTimeout(resolve, ms);
  });
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
