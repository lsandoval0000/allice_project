/**
 * The skill-proposal review card: one generated candidate in the chat window, Accept or Dismiss.
 *
 * It is the **decision** surface for node 4.2, and it is deliberately the only one: the event that
 * opens it (`skill.proposal`) carries the id, the name, the description, the capabilities, the diff
 * and the lint findings, and nothing else ever draws this card.
 *
 * Five rules the renderer keeps:
 *
 * * **A reserved slot, not the message list.** `mountChat` reserves `#proposal-cards` above the
 *   conversation, exactly as it reserves `#task-panel` for the control channel. Injecting an
 *   `article` into `#chat-messages` would put a non-message child inside a `role="log"` with
 *   `aria-live`, and inside the DOM range `conversationHistory` walks — the card would be read out
 *   as chat text and could be sent back to the model as a prior turn.
 * * **Text only.** The description, the lint lines and the diff are model output; every one of them
 *   is inserted through `textContent`, and the diff lives in a `<pre>` inside a collapsed
 *   `<details>` so a 20 000-character diff cannot push the buttons off screen.
 * * **The dry-run verdict comes from the sidecar's own listing.** The event deliberately does not
 *   carry it (see `SkillProposalEvent`); the card reads `GET /skills/proposals` once for the id and
 *   fills the line in. That read is also how a card that survived a restart learns the proposal was
 *   already decided, and stops offering a button that could only be a 409.
 * * **A failure is the server's sentence.** Every non-2xx answer from the decision route is drawn
 *   verbatim, including the 409 for a second accept. The buttons come back only when the answer
 *   means "try again" (offline, or a 422 the person can act on); a 409 means the proposal is decided
 *   and the two buttons stay disabled.
 * * **Dismiss removes the card; Accept keeps it.** Nothing was written on a dismissal, so there is
 *   nothing left to look at. An accept keeps the card with its diff and the commit line — including
 *   "not committed", because that is a real outcome of an accept and hiding it would be a lie about
 *   the library's history.
 *
 * State lives in the DOM, like the rest of the chat window: the card carries `data-proposal-id` and
 * `data-status`, so nothing module-level survives a remount.
 */

import type { ChatEventPayloads } from "../../shared/api";
import {
  decideProposal,
  loadProposals,
  type ProposalDecision,
  type ProposalDryRunStatus,
  type ProposalStatus,
  type SkillProposal,
} from "../settings/skillsApi";

/** The slot `mountChat` reserves for these cards (between the task panel and the messages). */
export const PROPOSAL_LIST_ID = "proposal-cards";

/** The two buttons' copy. */
export const ACCEPT_TEXT = "Accept";
export const DISMISS_TEXT = "Dismiss";

/** The diff is collapsed by default; the summary says what the click will do. */
export const SHOW_DIFF_TEXT = "Show diff";
export const HIDE_DIFF_TEXT = "Hide diff";

/** The heading above the name, so a card is never mistaken for a message. */
export const PROPOSAL_EYEBROW_TEXT = "New skill proposal";

/** Shown while the one listing read is in flight. */
export const DRY_RUN_CHECKING_TEXT = "checking the dry-run verdict…";

/** Shown when the listing could not say (the sidecar is down, or the proposal is gone). */
export const DRY_RUN_UNKNOWN_TEXT = "unavailable";

/** Shown when the proposal has no lint finding — a clean proposal still says so. */
export const NO_LINT_TEXT = "No lint warnings.";

/** Shown when a proposal declares no capability (an instructions-only skill). */
export const NO_CAPABILITIES_TEXT = "none";

/**
 * The dry-run verdicts that forbid an accept (GR-035, node 8.2).
 *
 * The sidecar refuses these server-side with a 422; the card must not offer a button that can only
 * fail. `ok` and `skipped` are the two that may be accepted, exactly like `DryRun.ok` in Python.
 */
export const BLOCKING_DRY_RUN_STATUSES: ReadonlySet<ProposalDryRunStatus> = new Set([
  "failed",
  "timeout",
  "violation",
]);

/** The line the card shows when the dry run forbids accepting it. */
export const ACCEPT_BLOCKED_TEXT = "Accept is disabled: the dry run did not pass";

/** The blocked line with the sidecar's own verdict and sentence, so the cause is on screen. */
export function acceptBlockedText(status: ProposalDryRunStatus, detail: string): string {
  const reason = detail.trim();
  return reason.length > 0
    ? `${ACCEPT_BLOCKED_TEXT} (${status}: ${reason}).`
    : `${ACCEPT_BLOCKED_TEXT} (${status}).`;
}

/** The queued decisions, as the card renders them. */
export type ProposalDecisionKind = "accept" | "dismiss";

/** What the card learns from the review queue about one proposal. */
export interface ProposalDescription {
  /** Whether the proposal is still in the queue at all. */
  readonly known: boolean;
  readonly status: ProposalStatus | null;
  readonly dryRun: { readonly status: ProposalDryRunStatus; readonly detail: string } | null;
  /** Why the queue could not answer, when it could not. */
  readonly detail: string | null;
}

/**
 * The part of the sidecar the card talks to. Structural, so a test injects a fake and importing
 * this module never constructs a real client or touches the port.
 */
export interface ProposalApi {
  decide(proposalId: string, decision: ProposalDecisionKind): Promise<ProposalDecision>;
  describe(proposalId: string): Promise<ProposalDescription>;
}

/** The production wiring: the Skills tab's own client, so there is one port-discovery path. */
export const defaultProposalApi: ProposalApi = {
  decide: (proposalId, decision) => decideProposal(proposalId, decision),
  describe: async (proposalId) => {
    const listing = await loadProposals();
    if (!listing.available) {
      return { known: false, status: null, dryRun: null, detail: listing.detail };
    }
    const found = listing.proposals.find((entry) => entry.proposalId === proposalId);
    if (found === undefined) {
      return {
        known: false,
        status: null,
        dryRun: null,
        detail: "the proposal is not in the review queue",
      };
    }
    return { known: true, status: found.status, dryRun: found.dryRun, detail: null };
  },
};

/** The part of the transport the card needs: one subscription, no posting. */
export type ProposalBackend = {
  on<E extends "skill.proposal">(
    event: E,
    handler: (payload: ChatEventPayloads[E]) => void,
  ): () => void;
};

/** The event's payload: the six fields the frame carries (the listing adds the other two). */
export type ProposalAnnouncement = Omit<SkillProposal, "dryRun" | "status">;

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

/** The reserved list, or `null` on a surface that never reserved one. */
function listOrNull(root: ParentNode): HTMLElement | null {
  return root.querySelector<HTMLElement>(`#${PROPOSAL_LIST_ID}`);
}

/** The card already drawn for this proposal, if a frame was replayed. */
function existingCard(list: HTMLElement, proposalId: string): HTMLElement | null {
  for (const card of list.querySelectorAll<HTMLElement>(".proposal-card")) {
    if (card.dataset.proposalId === proposalId) {
      return card;
    }
  }
  return null;
}

function setButtonsEnabled(card: HTMLElement, enabled: boolean): void {
  for (const button of card.querySelectorAll<HTMLButtonElement>(".proposal-card__action")) {
    // A blocked dry run keeps Accept dead even when a retryable refusal restores the buttons
    // (GR-035, node 8.2): Dismiss stays available, accepting does not.
    const blocked = card.dataset.dryRun === "blocking" && button.dataset.decision === "accept";
    button.disabled = !enabled || blocked;
  }
}

/** One definition row: a label and the element that carries its value. */
function fact(label: string, value: HTMLElement): DocumentFragment {
  const fragment = document.createDocumentFragment();
  fragment.append(
    element("dt", "proposal-card__fact-label", label),
    (() => {
      const wrapper = element("dd", "proposal-card__fact-value");
      wrapper.append(value);
      return wrapper;
    })(),
  );
  return fragment;
}

/** The capabilities as chips, or the honest "none" for an instructions-only skill. */
function capabilitiesValue(proposal: ProposalAnnouncement): HTMLElement {
  const list = element("ul", "proposal-card__capabilities");
  if (proposal.capabilities.length === 0) {
    list.append(element("li", "proposal-card__empty", NO_CAPABILITIES_TEXT));
    return list;
  }
  for (const capability of proposal.capabilities) {
    list.append(element("li", "proposal-card__capability", capability));
  }
  return list;
}

/** The lint findings as warnings, or the clean line when there are none. */
function lintValue(proposal: ProposalAnnouncement): HTMLElement {
  if (proposal.lint.length === 0) {
    return element("p", "proposal-card__clean", NO_LINT_TEXT);
  }
  const list = element("ul", "proposal-card__lint");
  list.setAttribute("aria-label", "Lint warnings");
  for (const finding of proposal.lint) {
    const item = element("li", "proposal-card__lint-item", finding);
    item.dataset.tone = "warn";
    list.append(item);
  }
  return list;
}

/** The dry-run row: a placeholder until the listing answers, then the sidecar's verdict. */
function dryRunValue(): HTMLElement {
  const value = element("p", "proposal-card__dry-run", DRY_RUN_CHECKING_TEXT);
  value.dataset.state = "checking";
  return value;
}

function diffBlock(diff: string): HTMLDetailsElement {
  const details = element("details", "proposal-card__diff");
  const summary = element("summary", "proposal-card__diff-summary", SHOW_DIFF_TEXT);
  const body = element(
    "pre",
    "proposal-card__diff-body",
    diff.length > 0 ? diff : "the proposal has no files to show",
  );
  body.setAttribute("aria-label", "Proposed files");
  details.append(summary, body);
  // Native <details> owns the open state; the label follows it so the person always knows what the
  // next click does. Collapsed by default: a diff is evidence, not the headline.
  details.addEventListener("toggle", () => {
    summary.textContent = details.open ? HIDE_DIFF_TEXT : SHOW_DIFF_TEXT;
  });
  return details;
}

/**
 * Draws one review card for `proposal` and wires its two buttons.
 *
 * Returns the card, the existing one for a replayed frame, or `null` when the surface has no
 * reserved slot (a bare message list must keep working without one).
 */
export function renderProposal(
  root: ParentNode,
  proposal: ProposalAnnouncement,
  api: ProposalApi = defaultProposalApi,
): HTMLElement | null {
  const list = listOrNull(root);
  if (list === null) {
    return null;
  }
  const replayed = existingCard(list, proposal.proposalId);
  if (replayed !== null) {
    return replayed;
  }

  const card = element("article", "proposal-card");
  card.dataset.proposalId = proposal.proposalId;
  card.dataset.status = "pending";
  card.setAttribute("aria-label", `Skill proposal: ${proposal.name}`);

  const facts = element("dl", "proposal-card__facts");
  const dryRun = dryRunValue();
  facts.append(
    fact("Capabilities", capabilitiesValue(proposal)),
    fact("Lint", lintValue(proposal)),
    fact("Dry run", dryRun),
  );

  const actions = element("div", "proposal-card__actions");
  const accept = element(
    "button",
    "button proposal-card__action proposal-card__accept",
    ACCEPT_TEXT,
  );
  accept.type = "button";
  accept.dataset.decision = "accept";
  const dismiss = element(
    "button",
    "button proposal-card__action proposal-card__dismiss",
    DISMISS_TEXT,
  );
  dismiss.type = "button";
  dismiss.dataset.decision = "dismiss";
  actions.append(accept, dismiss);

  const status = element("p", "proposal-card__status", "");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");

  card.append(
    element("p", "proposal-card__eyebrow", PROPOSAL_EYEBROW_TEXT),
    element("p", "proposal-card__name", proposal.name),
    element("p", "proposal-card__description", proposal.description),
    facts,
    diffBlock(proposal.diff),
    actions,
    status,
  );
  list.append(card);
  list.hidden = false;

  const fail = (detail: string, retryable: boolean): void => {
    status.textContent = detail;
    status.dataset.tone = "error";
    card.dataset.status = retryable ? "pending" : "decided";
    setButtonsEnabled(card, retryable);
  };

  const succeeded = (decision: ProposalDecisionKind, result: ProposalDecision): void => {
    if (decision === "dismiss") {
      card.remove();
      // Nothing was written, so there is nothing left to show; the slot returns to its reserved,
      // invisible state rather than leaving an empty strip where the card was.
      if (list.querySelector(".proposal-card") === null) {
        list.hidden = true;
      }
      return;
    }
    card.dataset.status = "accepted";
    status.dataset.tone = "ok";
    const skill = result.skill;
    status.textContent =
      skill === null
        ? "Accepted."
        : `Accepted — ${skill.name} is in the library at ${skill.trust}.`;
    if (result.git !== null) {
      const commit = element(
        "p",
        "proposal-card__commit",
        result.git.ok ? `Committed: ${result.git.detail}` : `Not committed: ${result.git.detail}`,
      );
      commit.dataset.tone = result.git.ok ? "ok" : "warn";
      card.insertBefore(commit, status);
    }
  };

  const decide = (decision: ProposalDecisionKind): void => {
    if (card.dataset.status !== "pending") {
      return;
    }
    if (decision === "accept" && card.dataset.dryRun === "blocking") {
      // The button is disabled; this is the second wall, so a synthetic click cannot post a
      // decision the sidecar would refuse with a 422 (GR-035, node 8.2).
      return;
    }
    // A second click while the first request is in flight would be a second accept attempt.
    card.dataset.status = "deciding";
    setButtonsEnabled(card, false);
    status.dataset.tone = "pending";
    status.textContent = decision === "accept" ? "Saving the skill…" : "Dismissing…";
    void api.decide(proposal.proposalId, decision).then(
      (result) => {
        if (result.ok) {
          succeeded(decision, result);
          return;
        }
        // The sidecar's sentence verbatim, 409 included; only a retryable answer restores the
        // buttons, because a decided proposal must not offer a decision that can only fail.
        fail(result.detail ?? "the proposal could not be decided", result.status !== 409);
      },
      (error: unknown) => {
        fail(error instanceof Error ? error.message : String(error), true);
      },
    );
  };

  accept.addEventListener("click", () => {
    decide("accept");
  });
  dismiss.addEventListener("click", () => {
    decide("dismiss");
  });

  // One read fills the dry-run line (and learns whether the card is already decided). It cannot
  // fail the card: a proposal with no verdict on screen is still a proposal with two buttons.
  void api.describe(proposal.proposalId).then(
    (described) => {
      if (!card.isConnected) {
        return;
      }
      const verdict = described.dryRun;
      if (verdict === null) {
        dryRun.textContent = described.detail ?? DRY_RUN_UNKNOWN_TEXT;
        dryRun.dataset.state = "unknown";
      } else {
        const detail = verdict.detail.trim();
        dryRun.textContent = detail ? `${verdict.status} — ${detail}` : verdict.status;
        dryRun.dataset.state = verdict.status;
      }
      if (
        described.known &&
        described.status !== null &&
        described.status !== "pending" &&
        card.dataset.status === "pending"
      ) {
        card.dataset.status = "decided";
        status.textContent = `This proposal was already ${described.status}.`;
        setButtonsEnabled(card, false);
        return;
      }
      if (
        verdict !== null &&
        BLOCKING_DRY_RUN_STATUSES.has(verdict.status) &&
        card.dataset.status === "pending"
      ) {
        // The server says 422 for exactly this verdict, so the card must not offer the decision
        // (GR-035, node 8.2). The sentence is the dry run's own, and Dismiss stays available.
        card.dataset.dryRun = "blocking";
        status.dataset.tone = "error";
        status.textContent = acceptBlockedText(verdict.status, verdict.detail);
        setButtonsEnabled(card, true);
      }
    },
    (error: unknown) => {
      if (!card.isConnected) {
        return;
      }
      dryRun.textContent = error instanceof Error ? error.message : String(error);
      dryRun.dataset.state = "unknown";
    },
  );

  return card;
}

/**
 * Subscribes the card list to `skill.proposal` and returns the unsubscriber.
 *
 * One name, one subscription: the chat window composes this into its own detach list beside the task
 * panel, so a remount cannot leave two listeners drawing two cards for one proposal.
 */
export function attachProposalCard(
  root: ParentNode,
  backend: ProposalBackend,
  api: ProposalApi = defaultProposalApi,
): Array<() => void> {
  return [
    backend.on("skill.proposal", (payload) => {
      renderProposal(root, payload, api);
    }),
  ];
}
