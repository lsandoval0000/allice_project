// @vitest-environment happy-dom
/**
 * The skill-proposal review card (SP-7 node 4.2 e).
 *
 * The card is the *decision* surface for a generated skill: it shows what the accept would write and
 * offers exactly two answers. These tests pin what a screenshot cannot:
 *
 * * the slot is reserved by `mountChat` (empty and hidden) and the card never enters the message
 *   list, so `conversationHistory` cannot pick a proposal up as a prior turn;
 * * all six fields are drawn from the event plus the one listing read — name, description,
 *   capabilities, lint, the dry-run verdict and the diff;
 * * Accept posts once and then keeps the server's own outcome (including "not committed"), Dismiss
 *   removes the card and posts nothing else, and a 409 is drawn verbatim with the buttons dead;
 * * a replayed frame and a remount cannot draw a second card for one proposal.
 *
 * `renderProposal` is driven directly for the rendering cases and through `attachBackend` for the
 * wiring ones, so a name that is subscribed but never rendered (or the reverse) fails here.
 */

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { BackendStatus, ChatEventName, ChatEventPayloads } from "../../shared/api";
import type { ProposalDecision, Skill, SkillProposal } from "../settings/skillsApi";
import { attachBackend, type ChatBackend, MESSAGE_LIST_ID, mountChat } from "./chat";
import {
  ACCEPT_BLOCKED_TEXT,
  ACCEPT_TEXT,
  attachProposalCard,
  DISMISS_TEXT,
  HIDE_DIFF_TEXT,
  NO_CAPABILITIES_TEXT,
  NO_LINT_TEXT,
  PROPOSAL_EYEBROW_TEXT,
  PROPOSAL_LIST_ID,
  type ProposalApi,
  type ProposalDescription,
  renderProposal,
  SHOW_DIFF_TEXT,
} from "./proposalCard";
import { TASK_PANEL_ID } from "./taskPanel";

/** Minimal in-memory backend: it records subscriptions and lets a test push any event. */
class FakeBackend implements ChatBackend {
  readonly subscribed: ChatEventName[] = [];
  current: BackendStatus = { state: "connected", port: 4321, detail: null };

  private readonly listeners = new Map<
    ChatEventName,
    Set<(payload: ChatEventPayloads[ChatEventName]) => void>
  >();

  connect(): Promise<void> {
    return Promise.resolve();
  }

  status(): BackendStatus {
    return this.current;
  }

  on<E extends ChatEventName>(
    event: E,
    handler: (payload: ChatEventPayloads[E]) => void,
  ): () => void {
    this.subscribed.push(event);
    const listeners =
      this.listeners.get(event) ?? new Set<(payload: ChatEventPayloads[ChatEventName]) => void>();
    const stored = handler as (payload: ChatEventPayloads[ChatEventName]) => void;
    listeners.add(stored);
    this.listeners.set(event, listeners);
    return () => {
      listeners.delete(stored);
    };
  }

  onStatus(): () => void {
    return () => undefined;
  }

  postChat(): Promise<{ turnId: string }> {
    throw new Error("the proposal card must never post a chat message");
  }

  emit<E extends ChatEventName>(event: E, payload: ChatEventPayloads[E]): void {
    for (const listener of [...(this.listeners.get(event) ?? [])]) {
      listener(payload);
    }
  }
}

const flush = (): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, 0);
  });

async function until(predicate: () => boolean, label: string): Promise<void> {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (predicate()) {
      return;
    }
    await flush();
  }
  throw new Error(`timed out waiting for ${label}`);
}

// --- fixtures -------------------------------------------------------------

/** The event's payload: exactly what `skill.proposal` carries (no dry run, no status). */
const ANNOUNCEMENT: ChatEventPayloads["skill.proposal"] = {
  proposalId: "3027e194c7ecc1924ecede6af20912df",
  name: "note-writer",
  description: "Write the clipboard into Notepad and save it in Documents.",
  capabilities: ["uia.act", "uia.read"],
  diff: "--- /dev/null\n+++ b/note-writer/SKILL.md\n@@ -0,0 +1,2 @@\n+---\n+name: note-writer\n",
  lint: ["secret: a credential-looking literal (scripts/main.py:3)"],
};

const DRY_RUN: ProposalDescription = {
  known: true,
  status: "pending",
  dryRun: { status: "ok", detail: "the script started and finished with every capability stubbed" },
  detail: null,
};

function skill(overrides: Partial<Skill> = {}): Skill {
  return {
    name: "note-writer",
    description: "Write the clipboard into Notepad and save it in Documents.",
    trust: "reviewed",
    capabilities: ["uia.act"],
    lastRunAt: null,
    successCount: 0,
    failCount: 0,
    entry: "scripts/main.py",
    path: "C:\\Users\\tester\\AppData\\Roaming\\Allice\\skills\\note-writer",
    dryRunBlocked: false,
    blockedReason: null,
    ...overrides,
  };
}

function storedProposal(overrides: Partial<SkillProposal> = {}): SkillProposal {
  return {
    proposalId: ANNOUNCEMENT.proposalId,
    name: ANNOUNCEMENT.name,
    description: ANNOUNCEMENT.description,
    capabilities: [...ANNOUNCEMENT.capabilities],
    diff: ANNOUNCEMENT.diff,
    lint: [...ANNOUNCEMENT.lint],
    dryRun: {
      status: "ok",
      detail: "the script started and finished with every capability stubbed",
    },
    status: "accepted",
    ...overrides,
  };
}

function decision(overrides: Partial<ProposalDecision> = {}): ProposalDecision {
  return {
    ok: true,
    available: true,
    status: 200,
    detail: null,
    proposal: storedProposal(),
    skill: skill(),
    git: { ok: true, detail: "1a2b3c4 skills: add note-writer" },
    ...overrides,
  };
}

interface FakeApi {
  readonly api: ProposalApi;
  readonly calls: Array<{ proposalId: string; decision: "accept" | "dismiss" }>;
  readonly described: string[];
}

function fakeApi(overrides: Partial<ProposalApi> = {}): FakeApi {
  const calls: Array<{ proposalId: string; decision: "accept" | "dismiss" }> = [];
  const described: string[] = [];
  const api: ProposalApi = {
    describe: async (proposalId) => {
      described.push(proposalId);
      return DRY_RUN;
    },
    decide: async (proposalId, choice) => {
      calls.push({ proposalId, decision: choice });
      return decision();
    },
    ...overrides,
  };
  return { api, calls, described };
}

// --- the mount ------------------------------------------------------------

let root: HTMLElement;

beforeEach(() => {
  document.body.innerHTML = "";
  root = document.createElement("div");
  root.id = "app";
  document.body.append(root);
  mountChat(root);
});

afterEach(() => {
  document.body.innerHTML = "";
});

function card(): HTMLElement | null {
  return root.querySelector<HTMLElement>(".proposal-card");
}

function buttons(): HTMLButtonElement[] {
  return [...root.querySelectorAll<HTMLButtonElement>(".proposal-card__action")];
}

function dryRunRow(): string {
  return card()?.querySelector(".proposal-card__dry-run")?.textContent ?? "";
}

// --- the slot -------------------------------------------------------------

describe("the reserved slot", () => {
  it("exists, hidden and empty, beside the task panel — not inside the message list", () => {
    const slot = root.querySelector<HTMLElement>(`#${PROPOSAL_LIST_ID}`);
    const panel = root.querySelector<HTMLElement>(`#${TASK_PANEL_ID}`);
    const messages = root.querySelector<HTMLElement>(`#${MESSAGE_LIST_ID}`);

    expect(slot).not.toBeNull();
    expect(slot?.hidden).toBe(true);
    expect(slot?.childElementCount).toBe(0);
    expect(panel?.nextElementSibling).toBe(slot);
    expect(messages?.contains(slot ?? null)).toBe(false);
    // Nothing was drawn and nothing was asked for: a mount costs no request.
    expect(card()).toBeNull();
  });

  it("renders nothing into a surface that never reserved one", () => {
    const bare = document.createElement("div");
    document.body.append(bare);

    expect(renderProposal(bare, ANNOUNCEMENT, fakeApi().api)).toBeNull();
  });
});

// --- what the card shows --------------------------------------------------

describe("the review card", () => {
  it("draws the six fields and both buttons", async () => {
    const { api, described } = fakeApi();
    renderProposal(root, ANNOUNCEMENT, api);

    const node = card();
    expect(node).not.toBeNull();
    if (node === null) {
      return;
    }
    // 1. name, with the eyebrow that stops it reading as a message
    expect(node.querySelector(".proposal-card__eyebrow")?.textContent).toBe(PROPOSAL_EYEBROW_TEXT);
    expect(node.querySelector(".proposal-card__name")?.textContent).toBe("note-writer");
    // 2. description
    expect(node.querySelector(".proposal-card__description")?.textContent).toBe(
      ANNOUNCEMENT.description,
    );
    // 3. capabilities
    expect(
      [...node.querySelectorAll(".proposal-card__capability")].map((item) => item.textContent),
    ).toEqual(["uia.act", "uia.read"]);
    // 4. lint warnings
    expect(node.querySelector(".proposal-card__lint-item")?.textContent).toBe(ANNOUNCEMENT.lint[0]);
    // 5. the dry run, from the one listing read this card makes
    await until(
      () => node.querySelector<HTMLElement>(".proposal-card__dry-run")?.dataset.state === "ok",
      "the dry-run verdict",
    );
    expect(node.querySelector(".proposal-card__dry-run")?.textContent).toBe(
      "ok — the script started and finished with every capability stubbed",
    );
    expect(described).toEqual([ANNOUNCEMENT.proposalId]);
    // 6. the diff, collapsed by default
    const details = node.querySelector<HTMLDetailsElement>(".proposal-card__diff");
    expect(details?.open).toBe(false);
    expect(details?.querySelector("summary")?.textContent).toBe(SHOW_DIFF_TEXT);
    expect(details?.querySelector(".proposal-card__diff-body")?.textContent).toContain(
      "+++ b/note-writer/SKILL.md",
    );
    // both answers
    expect(buttons().map((button) => button.textContent)).toEqual([ACCEPT_TEXT, DISMISS_TEXT]);
    expect(root.querySelector<HTMLElement>(`#${PROPOSAL_LIST_ID}`)?.hidden).toBe(false);
  });

  it("says 'no lint warnings' and 'none' rather than drawing an empty list", () => {
    renderProposal(root, { ...ANNOUNCEMENT, capabilities: [], lint: [] }, fakeApi().api);

    const node = card();
    expect(node?.querySelector(".proposal-card__clean")?.textContent).toBe(NO_LINT_TEXT);
    expect(node?.querySelector(".proposal-card__empty")?.textContent).toBe(NO_CAPABILITIES_TEXT);
    expect(node?.querySelectorAll(".proposal-card__lint-item")).toHaveLength(0);
  });

  it("follows the diff toggle instead of the summary being decoration", () => {
    renderProposal(root, ANNOUNCEMENT, fakeApi().api);
    const details = card()?.querySelector<HTMLDetailsElement>(".proposal-card__diff");
    if (details === null || details === undefined) {
      throw new Error("the diff block was not drawn");
    }

    details.open = true;
    details.dispatchEvent(new Event("toggle"));
    expect(details.querySelector("summary")?.textContent).toBe(HIDE_DIFF_TEXT);

    details.open = false;
    details.dispatchEvent(new Event("toggle"));
    expect(details.querySelector("summary")?.textContent).toBe(SHOW_DIFF_TEXT);
  });

  it("draws one card for a replayed frame", () => {
    const { api } = fakeApi();
    renderProposal(root, ANNOUNCEMENT, api);
    renderProposal(root, ANNOUNCEMENT, api);

    expect(root.querySelectorAll(".proposal-card")).toHaveLength(1);
  });

  it("never inserts markup: a hostile diff and description stay text", () => {
    renderProposal(
      root,
      {
        ...ANNOUNCEMENT,
        description: "<img src=x onerror=alert(1)>",
        diff: "+<script>alert(1)</script>",
        lint: ["secret: <b>bold</b>"],
      },
      fakeApi().api,
    );

    const node = card();
    expect(node?.querySelector("img")).toBeNull();
    expect(node?.querySelector("script")).toBeNull();
    expect(node?.querySelector(".proposal-card__diff-body")?.textContent).toContain("<script>");
    expect(node?.querySelector(".proposal-card__lint-item")?.textContent).toContain("<b>bold</b>");
  });
});

// --- accepting ------------------------------------------------------------

describe("accept", () => {
  it("posts once, keeps the card, and shows the skill and the commit", async () => {
    const { api, calls } = fakeApi();
    renderProposal(root, ANNOUNCEMENT, api);
    const node = card();
    if (node === null) {
      throw new Error("the card was not drawn");
    }

    const accept = buttons()[0];
    accept?.click();

    await until(() => node.dataset.status === "accepted", "the accepted card");
    expect(calls).toEqual([{ proposalId: ANNOUNCEMENT.proposalId, decision: "accept" }]);
    expect(node.querySelector(".proposal-card__status")?.textContent).toBe(
      "Accepted — note-writer is in the library at reviewed.",
    );
    expect(node.querySelector(".proposal-card__commit")?.textContent).toBe(
      "Committed: 1a2b3c4 skills: add note-writer",
    );
    // The buttons stay, disabled: the card is the record of what was decided.
    expect(node.isConnected).toBe(true);
    expect(buttons().every((button) => button.disabled)).toBe(true);
  });

  it("says 'not committed' instead of pretending the history exists", async () => {
    const { api } = fakeApi({
      decide: async () =>
        decision({ git: { ok: false, detail: "git could not run: FileNotFoundError" } }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    buttons()[0]?.click();

    await until(() => card()?.dataset.status === "accepted", "the accepted card");
    const commit = card()?.querySelector<HTMLElement>(".proposal-card__commit");
    expect(commit?.textContent).toBe("Not committed: git could not run: FileNotFoundError");
    expect(commit?.dataset.tone).toBe("warn");
  });
});

// --- refusing -------------------------------------------------------------

describe("a refused decision", () => {
  it("draws the 409 verbatim and never offers the buttons again", async () => {
    const detail = `the proposal ${ANNOUNCEMENT.proposalId} was already accepted; a proposal is decided once`;
    const { api } = fakeApi({
      decide: async () => ({
        ok: false,
        available: true,
        status: 409,
        detail,
        proposal: null,
        skill: null,
        git: null,
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    buttons()[0]?.click();

    await until(() => card()?.dataset.status === "decided", "the decided card");
    expect(card()?.querySelector(".proposal-card__status")?.textContent).toBe(detail);
    expect(card()?.querySelector<HTMLElement>(".proposal-card__status")?.dataset.tone).toBe(
      "error",
    );
    expect(buttons().every((button) => button.disabled)).toBe(true);
  });

  it("re-enables the buttons for a refusal the person can act on", async () => {
    const detail =
      "the loader refused the accepted skill 'note-writer': 'allowed_paths' is required";
    const { api } = fakeApi({
      decide: async () => ({
        ok: false,
        available: true,
        status: 422,
        detail,
        proposal: null,
        skill: null,
        git: null,
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    buttons()[0]?.click();

    await until(
      () => card()?.querySelector(".proposal-card__status")?.textContent === detail,
      "the 422",
    );
    expect(card()?.dataset.status).toBe("pending");
    expect(buttons().every((button) => button.disabled)).toBe(false);
  });
});

// --- dismissing -----------------------------------------------------------

describe("dismiss", () => {
  it("posts the decision and removes the card, leaving nothing behind", async () => {
    const { api, calls } = fakeApi();
    renderProposal(root, ANNOUNCEMENT, api);
    expect(root.querySelectorAll(".proposal-card")).toHaveLength(1);

    buttons()[1]?.click();

    await until(() => card() === null, "the removed card");
    expect(calls).toEqual([{ proposalId: ANNOUNCEMENT.proposalId, decision: "dismiss" }]);
    // The slot goes back to its reserved, invisible state.
    expect(root.querySelector<HTMLElement>(`#${PROPOSAL_LIST_ID}`)?.hidden).toBe(true);
    expect(document.querySelectorAll(".message")).toHaveLength(0);
  });
});

// --- the queue's other two facts -----------------------------------------

describe("the listing read", () => {
  it("stops offering a decision the sidecar already recorded", async () => {
    const { api } = fakeApi({
      describe: async () => ({
        known: true,
        status: "accepted",
        dryRun: { status: "ok", detail: "clean" },
        detail: null,
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    await until(() => card()?.dataset.status === "decided", "the already-decided card");
    expect(card()?.querySelector(".proposal-card__status")?.textContent).toBe(
      "This proposal was already accepted.",
    );
    expect(buttons().every((button) => button.disabled)).toBe(true);
  });

  it("says the dry run is unavailable when the queue cannot answer, and keeps the buttons", async () => {
    const { api } = fakeApi({
      describe: async () => ({
        known: false,
        status: null,
        dryRun: null,
        detail: "the skills library is not running yet",
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    await until(
      () =>
        card()?.querySelector<HTMLElement>(".proposal-card__dry-run")?.dataset.state === "unknown",
      "the unavailable verdict",
    );
    expect(card()?.querySelector(".proposal-card__dry-run")?.textContent).toBe(
      "the skills library is not running yet",
    );
    expect(buttons().every((button) => button.disabled)).toBe(false);
  });

  it("disables Accept and shows the sentence when the dry run blocks it", async () => {
    // GR-035 / node 8.2: the sidecar answers 422 for exactly this verdict, so the card must not
    // offer the click. Dismiss stays available, because dismissing writes nothing.
    const detail = "AttributeError: 'NoneType' object has no attribute 'call'";
    const { api } = fakeApi({
      describe: async () => ({
        known: true,
        status: "pending",
        dryRun: { status: "failed", detail },
        detail: null,
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    await until(
      () =>
        card()?.querySelector<HTMLElement>(".proposal-card__dry-run")?.dataset.state === "failed",
      "the failed verdict",
    );
    const [accept, dismiss] = buttons();
    expect(accept?.disabled).toBe(true);
    expect(dismiss?.disabled).toBe(false);
    expect(dryRunRow()).toBe(`failed — ${detail}`);
    const sentence = card()?.querySelector(".proposal-card__status")?.textContent ?? "";
    expect(sentence).toContain(ACCEPT_BLOCKED_TEXT);
    expect(sentence).toContain(detail);
  });

  it("never posts an accept for a blocked verdict, even from a synthetic click", async () => {
    const { api, calls } = fakeApi({
      describe: async () => ({
        known: true,
        status: "pending",
        dryRun: { status: "violation", detail: "the script called an undeclared tool" },
        detail: null,
      }),
    });
    renderProposal(root, ANNOUNCEMENT, api);

    await until(() => card()?.dataset.dryRun === "blocking", "the blocked card");
    const accept = buttons()[0];
    expect(accept?.disabled).toBe(true);
    // Widen the wall the button itself cannot: a synthetic click must still not post the accept.
    if (accept !== undefined) {
      accept.disabled = false;
      accept.click();
    }

    expect(calls).toEqual([]);
  });
});

// --- the wiring -----------------------------------------------------------

describe("the chat wiring", () => {
  it("is subscribed by attachBackend exactly once and does not touch the conversation", () => {
    const backend = new FakeBackend();
    const messages = root.querySelector<HTMLElement>(`#${MESSAGE_LIST_ID}`);
    const before = messages?.childElementCount ?? 0;

    const detach = attachBackend(root, backend);

    expect(backend.subscribed.filter((name) => name === "skill.proposal")).toHaveLength(1);
    backend.emit("skill.proposal", ANNOUNCEMENT);

    expect(root.querySelectorAll(".proposal-card")).toHaveLength(1);
    // Not one message: a proposal is not a turn, and the empty state is still the only child.
    expect(messages?.childElementCount).toBe(before);
    expect(root.querySelectorAll(".message")).toHaveLength(0);
    detach();
  });

  it("can be attached on its own, for a surface that owns only the card list", async () => {
    const backend = new FakeBackend();
    const { api, described } = fakeApi();
    const detach = attachProposalCard(root, backend, api);

    backend.emit("skill.proposal", ANNOUNCEMENT);

    expect(card()).not.toBeNull();
    await until(() => described.length === 1, "the description read");
    detach.forEach((off) => {
      off();
    });
    backend.emit("skill.proposal", { ...ANNOUNCEMENT, proposalId: "another" });
    expect(root.querySelectorAll(".proposal-card")).toHaveLength(1);
  });
});
