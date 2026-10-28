/**
 * `skillsApi` — the Run Now call shape, with no socket and no Tauri runtime.
 *
 * The one contract this file pins is the one the button depends on: "a run started" is
 * `{ok: true, taskId}`, and everything else is a sentence the tab can show — a skill already running
 * (a normal double-click), a sidecar without a runner, an unknown name, or no sidecar at all. None
 * of those may reject: the settings window has to keep drawing.
 */

import { describe, expect, it } from "vitest";

import {
  loadSkills,
  parseSkillsListing,
  runSkill,
  type SkillsApiDeps,
  type SkillsFetchLike,
  type SkillsFetchResponse,
  unavailableListing,
} from "./skillsApi";

function response(body: unknown, status = 200): SkillsFetchResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

interface Call {
  readonly url: string;
  readonly method: string;
  readonly body: string | undefined;
}

function depsWith(
  reply: SkillsFetchResponse,
  calls: Call[] = [],
  port: number | null = 41234,
): SkillsApiDeps {
  const fetch: SkillsFetchLike = async (url, init) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    return reply;
  };
  return { discoverPort: async () => port, fetch };
}

const LISTING = {
  available: true,
  detail: null,
  runner: true,
  skills: [
    {
      name: "note-writer",
      description: "Writes one note.",
      trust: "trusted",
      capabilities: ["fs.write"],
      lastRunAt: null,
      successCount: 0,
      failCount: 0,
      entry: "C:\\skills\\note-writer\\scripts\\main.py",
      path: "C:\\skills\\note-writer",
    },
  ],
};

describe("skillsApi — the listing", () => {
  it("carries the runner flag through, so the tab knows whether to offer Run Now", async () => {
    const listing = await loadSkills(depsWith(response(LISTING)));

    expect(listing.runner).toBe(true);
    expect(listing.skills).toHaveLength(1);
    expect(listing.skills[0]?.name).toBe("note-writer");
  });

  it("reads a missing runner flag as false — never as an assumed capability", async () => {
    expect(parseSkillsListing({ ...LISTING, runner: undefined }).runner).toBe(false);
  });

  it("reports a missing port as unavailable instead of throwing", async () => {
    const listing = await loadSkills(depsWith(response(LISTING), [], null));

    expect(listing).toEqual(unavailableListing("the skills library is not running yet"));
  });
});

describe("skillsApi — Run Now", () => {
  it("POSTs to the run route and returns the task id the panel will key on", async () => {
    const calls: Call[] = [];
    const reply = await runSkill(
      "note-writer",
      depsWith(
        response({
          available: true,
          detail: null,
          taskId: "skill-note-writer-1a2b3c4d",
          runner: true,
        }),
        calls,
      ),
    );

    expect(reply).toEqual({
      ok: true,
      available: true,
      detail: null,
      taskId: "skill-note-writer-1a2b3c4d",
      runner: true,
    });
    expect(calls[0]?.url).toBe("http://127.0.0.1:41234/skills/note-writer/run");
    expect(calls[0]?.method).toBe("POST");
  });

  it("treats a second click on a running skill as a notice, not a failure", async () => {
    const reply = await runSkill(
      "note-writer",
      depsWith(
        response({
          available: false,
          detail: "note-writer is already running (skill-note-writer-1a2b3c4d); wait for that run.",
          taskId: null,
          runner: true,
        }),
      ),
    );

    expect(reply.ok).toBe(false);
    expect(reply.available).toBe(false);
    expect(reply.detail).toContain("already running");
    // The runner exists: the reason is about this request, not about the feature being absent.
    expect(reply.runner).toBe(true);
  });

  it("reports a sidecar with no runner as unavailable, with its own sentence", async () => {
    const reply = await runSkill(
      "note-writer",
      depsWith(
        response({
          available: false,
          detail: "skills cannot be run because this process has no skill runner",
          taskId: null,
          runner: false,
        }),
      ),
    );

    expect(reply.available).toBe(false);
    expect(reply.runner).toBe(false);
    expect(reply.taskId).toBeNull();
    expect(reply.detail).toContain("no skill runner");
  });

  it("turns a 404 into the sidecar's own detail", async () => {
    const reply = await runSkill(
      "ghost",
      depsWith(response({ detail: "the skill 'ghost' does not exist" }, 404)),
    );

    expect(reply.ok).toBe(false);
    expect(reply.taskId).toBeNull();
    expect(reply.detail).toContain("does not exist");
  });

  it("never rejects when the sidecar cannot be reached at all", async () => {
    const fetch: SkillsFetchLike = async () => {
      throw new Error("connection refused");
    };
    const reply = await runSkill("note-writer", { discoverPort: async () => 41234, fetch });

    expect(reply.ok).toBe(false);
    expect(reply.available).toBe(false);
    expect(reply.detail).toContain("connection refused");
  });

  it("does not treat an accepted reply without a task id as a started run", async () => {
    const reply = await runSkill(
      "note-writer",
      depsWith(response({ available: true, detail: null, taskId: null, runner: true })),
    );

    expect(reply.ok).toBe(false);
    expect(reply.taskId).toBeNull();
    expect(reply.runner).toBe(true);
  });
});
