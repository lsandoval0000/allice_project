// @vitest-environment happy-dom
/**
 * The GPU one-shot, with the network and the shell faked out (SP-10 1.2).
 *
 * These are the invariants a live install cannot cheaply repeat: a normal launch does nothing, a
 * pending source starts cuda exactly once, the Voice tab's own sentence is what the row shows, the
 * restart line survives a terminal status, and a refused POST is retried rather than dropped.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { GPU_RESTART_COPY, PREFETCH_POLL_MS, prefetchLine } from "../settings/tabs/voice";
import type { PrefetchStatus } from "../settings/voiceApi";
import {
  GPU_HANDOFF_COMMAND,
  type GpuHandoffDeps,
  HANDOFF_START_ATTEMPTS,
  HANDOFF_START_RETRY_MS,
  maybeGpuHandoff,
  runGpuHandoff,
} from "./gpuHandoff";

function status(overrides: Partial<PrefetchStatus> = {}): PrefetchStatus {
  return {
    state: "running",
    families: { whisper: "idle", kokoro: "idle", cuda: "running" },
    detail: null,
    restartRequired: false,
    jobId: "job-1",
    ...overrides,
  };
}

function detailOf(row: HTMLElement): string {
  return row.querySelector(".gpu-handoff__detail")?.textContent ?? "";
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("runGpuHandoff", () => {
  it("does nothing when the launch carried no source", async () => {
    const start = vi.fn(async () => {});
    const read = vi.fn(async () => status());
    const mount = vi.fn();

    await runGpuHandoff({
      requestSource: async () => null,
      start,
      read,
      mount,
      sleep: async () => {},
    });

    expect(start).not.toHaveBeenCalled();
    expect(read).not.toHaveBeenCalled();
    expect(mount).not.toHaveBeenCalled();
  });

  it("starts cuda once and renders every polled prefetchLine state", async () => {
    const running = status({ detail: "12 of 22 files (1 200 of 2 474 MB)" });
    const runningWithoutDetail = status({ detail: null });
    const done = status({
      state: "done",
      families: { whisper: "idle", kokoro: "idle", cuda: "done" },
      detail: "GPU runtime installed",
      restartRequired: true,
    });
    const reads = [running, runningWithoutDetail, done];
    const sleeps: number[] = [];
    const snapshots: string[] = [];
    let mounted: HTMLElement | undefined;

    const deps: GpuHandoffDeps = {
      requestSource: async () => "C:\\Program Files\\Allice\\payload",
      start: vi.fn(async () => {}),
      read: vi.fn(async () => reads.shift() ?? done),
      mount: (row) => {
        mounted = row;
      },
      sleep: async (ms) => {
        sleeps.push(ms);
        snapshots.push(mounted === undefined ? "" : detailOf(mounted));
      },
    };

    await runGpuHandoff(deps);

    expect(deps.start).toHaveBeenCalledTimes(1);
    expect(mounted).toBeDefined();
    expect(mounted?.querySelector(".gpu-handoff__source")?.textContent).toBe(
      "C:\\Program Files\\Allice\\payload",
    );
    expect(sleeps).toEqual([PREFETCH_POLL_MS, PREFETCH_POLL_MS]);
    expect(snapshots).toEqual([prefetchLine(running), prefetchLine(runningWithoutDetail)]);
    expect(mounted === undefined ? "" : detailOf(mounted)).toBe(prefetchLine(done));
    expect(mounted === undefined ? "" : detailOf(mounted)).toContain(GPU_RESTART_COPY);
  });

  it("shows the restart copy when the job is already terminal", async () => {
    const done = status({
      state: "done",
      families: { whisper: "idle", kokoro: "idle", cuda: "done" },
      restartRequired: true,
    });
    const read = vi.fn(async () => done);
    let mounted: HTMLElement | undefined;

    await runGpuHandoff({
      requestSource: async () => "C:\\payload",
      start: async () => {},
      read,
      mount: (row) => {
        mounted = row;
      },
      sleep: async () => {
        throw new Error("a terminal job must not poll");
      },
    });

    expect(read).toHaveBeenCalledTimes(1);
    expect(mounted === undefined ? "" : detailOf(mounted)).toContain(GPU_RESTART_COPY);
  });

  it("retries a refused POST and then renders its detail", async () => {
    const start = vi.fn(async () => {
      throw new Error("the download was refused (HTTP 503)");
    });
    const read = vi.fn(async () => status());
    const sleeps: number[] = [];
    let mounted: HTMLElement | undefined;

    await runGpuHandoff({
      requestSource: async () => "C:\\payload",
      start,
      read,
      mount: (row) => {
        mounted = row;
      },
      sleep: async (ms) => {
        sleeps.push(ms);
      },
    });

    expect(start).toHaveBeenCalledTimes(HANDOFF_START_ATTEMPTS);
    expect(sleeps).toHaveLength(HANDOFF_START_ATTEMPTS - 1);
    expect(sleeps.every((ms) => ms === HANDOFF_START_RETRY_MS)).toBe(true);
    expect(read).not.toHaveBeenCalled();
    expect(mounted === undefined ? "" : detailOf(mounted)).toContain(
      "the download was refused (HTTP 503)",
    );
  });
});

describe("maybeGpuHandoff", () => {
  it("names the command the Rust side registers", () => {
    expect(GPU_HANDOFF_COMMAND).toBe("gpu_handoff");
  });

  it("never rejects on a launch without the flag", async () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});

    // happy-dom has no Tauri IPC, which is the browser-preview path: the command call fails and
    // the bootstrap must carry on exactly as it did before this feature existed.
    await expect(maybeGpuHandoff()).resolves.toBeUndefined();

    expect(document.querySelector(".gpu-handoff")).toBeNull();
    logged.mockRestore();
  });
});
