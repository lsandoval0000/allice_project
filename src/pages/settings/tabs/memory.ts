/**
 * Memory tab: what Allice remembers, and the switch that stops her remembering.
 *
 * Three things live here, in the order a person needs them:
 *
 * 1. **The switch.** Storage ships *on* (GR-011), so the copy says what is stored and where, and
 *    that turning it off stops the storing, the learning and the recall. The value is written
 *    through the settings session (never the sidecar — the document belongs to the shell), and
 *    the sidecar builds its memory collaborator from it at start, so the change applies on the
 *    next launch. The tab says that plainly instead of implying an instant effect it cannot
 *    deliver.
 * 2. **What she knows.** A search box over facts and sessions, each fact editable in place and
 *    forgettable one at a time. Dates are shown, because "when did she learn this" is the first
 *    question a wrong fact raises.
 * 3. **The way out.** One button that erases everything, gated by typing `FORGET`. The sidecar
 *    refuses anything else, so a mis-click cannot reach it.
 *
 * Every sidecar answer is drawn as data — counts, a detail line, or `available: false` with the
 * reason — because memory can be off, cold (the embedding model still loading) or unopenable
 * while the rest of Settings keeps working. Nothing here throws into the page.
 */

import { h, messageOf, paintStatus, toast } from "../dom";
import {
  editFact,
  forgetFact,
  loadEpisodes,
  loadFacts,
  loadMemoryStatus,
  type MemoryActionResult,
  type MemoryEpisode,
  type MemoryFact,
  type MemoryStatus,
  rebuildMemoryIndex,
  resetMemory,
  searchMemory,
} from "../memoryApi";
import type { SettingsSession } from "../session";

/** The word that arms the reset. Mirrors `MEMORY_RESET_CONFIRMATION` in `app.py`. */
export const RESET_CONFIRMATION = "FORGET";

/** The switch's label; exported so the tests assert the words the user reads. */
export const MEMORY_ENABLE_LABEL = "Remember our conversations";

/** One timestamp in the reader's locale: "27 Oct 2026, 18:04". */
export function formatStamp(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "unknown date";
  }
  return new Date(seconds * 1000).toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** One line of engine state, in the words that tell the user what to do about it. */
export function statusLine(status: MemoryStatus, enabled: boolean): string {
  if (!enabled) {
    return "Memory is off: new turns are not stored, no facts are learned and nothing is recalled. Turning it back on applies the next time Allice starts.";
  }
  if (!status.available) {
    return `Memory is not available right now (${status.detail ?? "unknown reason"}). Chat still works; nothing new is being remembered.`;
  }
  const count = (value: number, word: string): string =>
    `${value} ${word}${value === 1 ? "" : "s"}`;
  const counts = `${count(status.facts, "fact")} in ${count(status.episodes, "session")}`;
  const warm = status.embedded
    ? "the embedding model is loaded"
    : "the embedding model is still loading, so recall pauses until it is";
  return `${counts}. ${capitalise(warm)}.`;
}

/** The second status line: whether extraction can run at all in this process. */
export function engineLine(status: MemoryStatus): string {
  const parts: string[] = [];
  if (status.model.length > 0) {
    parts.push(`embedding model ${status.model}`);
  }
  if (!status.available) {
    return parts.length > 0 ? `${capitalise(parts[0] ?? "")}.` : "";
  }
  parts.push(
    status.extractor
      ? "new turns are summarised in the background by the utility model"
      : "no subscription key is configured, so nothing new is being extracted",
  );
  if (status.pendingExtractions > 0) {
    parts.push(`${status.pendingExtractions} turn(s) waiting`);
  }
  if (status.droppedExtractions > 0) {
    parts.push(`${status.droppedExtractions} turn(s) skipped while the queue was full`);
  }
  if (status.failedExtractions > 0) {
    parts.push(`${status.failedExtractions} extraction(s) failed`);
  }
  return `${capitalise(parts.join("; "))}.`;
}

function capitalise(text: string): string {
  return text.length === 0 ? text : text.charAt(0).toUpperCase() + text.slice(1);
}

export function renderMemoryTab(panel: HTMLElement, session: SettingsSession): void {
  const memory = session.settings.memory;

  /** What is on screen right now (re-rendered after every load and every mutation). */
  const shown: {
    facts: readonly MemoryFact[];
    episodes: readonly MemoryEpisode[];
    editing: number | null;
    status: MemoryStatus | null;
  } = { facts: [], episodes: [], editing: null, status: null };

  // ------------------------------------------------------------------ header

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Memory" }),
    h("p", {
      class: "panel__subtitle",
      text: "Allice keeps the conversations and the facts she learns about you in one database on this PC. Nothing is sent anywhere. The switch below stops the storing, the learning and the recall.",
    }),
  ]);

  // ------------------------------------------------------------------ the switch

  const statusNote = h("p", {
    class: "hint",
    text: "Checking the memory engine…",
    attrs: { id: "memory-status", role: "status" },
  });
  const engineNote = h("p", { class: "hint", text: "", attrs: { id: "memory-engine" } });
  paintStatus(statusNote);
  paintStatus(engineNote);

  const enabled = h("input", { attrs: { type: "checkbox", id: "memory-enabled" } });
  enabled.checked = memory.enabled;

  async function persistEnabled(next: boolean): Promise<void> {
    try {
      await session.persist({ ...session.settings, memory: { ...memory, enabled: next } });
      toast(
        next
          ? "Memory is on. It applies the next time Allice starts."
          : "Memory is off. It applies the next time Allice starts.",
        "success",
      );
    } catch (error) {
      enabled.checked = session.settings.memory.enabled;
      toast(`Could not save the memory switch (${messageOf(error)}).`, "error");
      return;
    }
    if (panel.isConnected) {
      paintStatus(
        statusNote,
        statusLine(shown.status ?? EMPTY_STATUS, session.settings.memory.enabled),
      );
    }
  }

  enabled.addEventListener("change", () => {
    void persistEnabled(enabled.checked);
  });

  const rebuild = h("button", {
    class: "button",
    text: "Rebuild search index",
    attrs: { type: "button", id: "memory-rebuild" },
  });
  rebuild.addEventListener("click", () => {
    rebuild.disabled = true;
    void rebuildMemoryIndex().then((result) => {
      rebuild.disabled = false;
      report(result, "Search index rebuilt");
      void refresh();
    });
  });

  const storingCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Storing" }),
    h("div", { class: "field field--inline" }, [
      h("label", {
        class: "field__label",
        text: MEMORY_ENABLE_LABEL,
        attrs: { for: "memory-enabled" },
      }),
      enabled,
    ]),
    h("p", {
      class: "hint",
      text: "A fresh install stores by default: the database lives beside the settings file, in the Allice folder under your user profile. The switch applies the next time Allice starts, because the memory engine is built once, at launch.",
    }),
    statusNote,
    engineNote,
    h("div", { class: "row" }, [rebuild]),
  ]);

  // ------------------------------------------------------------------ facts and sessions

  const search = h("input", {
    class: "input",
    attrs: {
      type: "search",
      id: "memory-search",
      placeholder: "Search facts and past sessions",
      "aria-label": "Search facts and past sessions",
    },
  });
  const searchButton = h("button", {
    class: "button",
    text: "Search",
    attrs: { type: "button", id: "memory-search-run" },
  });
  const showAll = h("button", {
    class: "button",
    text: "Show all",
    attrs: { type: "button", id: "memory-refresh" },
  });
  const resultsNote = h("p", {
    class: "hint",
    text: "Loading what Allice remembers…",
    attrs: { id: "memory-results-note", role: "status" },
  });
  paintStatus(resultsNote);
  const factList = h("div", { class: "stack", attrs: { id: "memory-fact-list" } });
  const episodeList = h("div", { class: "stack", attrs: { id: "memory-episode-list" } });

  searchButton.addEventListener("click", () => {
    void refresh();
  });
  showAll.addEventListener("click", () => {
    search.value = "";
    void refresh();
  });
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      void refresh();
    }
  });

  const knowledgeCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "What she knows" }),
    h("div", { class: "row" }, [search, searchButton, showAll]),
    resultsNote,
    factList,
    h("h3", { class: "card__title", text: "Sessions" }),
    episodeList,
  ]);

  // ------------------------------------------------------------------ the way out

  const confirmInput = h("input", {
    class: "input",
    attrs: {
      type: "text",
      id: "memory-reset-confirm",
      placeholder: RESET_CONFIRMATION,
      autocomplete: "off",
      spellcheck: "false",
      "aria-describedby": "memory-reset-hint",
    },
  });
  const resetButton = h("button", {
    class: "button",
    text: "Forget everything",
    attrs: { type: "button", id: "memory-reset" },
  });
  resetButton.disabled = true;
  const armedReset = (): boolean => confirmInput.value.trim() === RESET_CONFIRMATION;
  const syncResetButton = (): void => {
    resetButton.disabled = !armedReset();
  };
  confirmInput.addEventListener("input", syncResetButton);
  confirmInput.addEventListener("change", syncResetButton);
  resetButton.addEventListener("click", () => {
    if (!armedReset()) {
      return;
    }
    resetButton.disabled = true;
    void resetMemory(confirmInput.value.trim()).then((result) => {
      if (report(result, "Everything was forgotten")) {
        confirmInput.value = "";
      }
      syncResetButton();
      void refresh();
    });
  });

  const dangerCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Forget everything" }),
    h("p", {
      class: "hint",
      text: "This erases every stored message, every session and every fact. It cannot be undone, and Allice will not remember anything you told her before it.",
    }),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: `Type ${RESET_CONFIRMATION} to confirm`,
        attrs: { for: "memory-reset-confirm" },
      }),
      h("div", { class: "row" }, [confirmInput, resetButton]),
      h("p", {
        class: "hint",
        text: "The button stays disabled until the word is typed exactly.",
        attrs: { id: "memory-reset-hint" },
      }),
    ]),
  ]);

  panel.replaceChildren(header, storingCard, knowledgeCard, dangerCard);

  // ------------------------------------------------------------------ behaviour

  /** Show a mutation's outcome; returns whether it succeeded. */
  function report(result: MemoryActionResult, success: string): boolean {
    if (result.ok) {
      toast(`${success}.`, "success");
      return true;
    }
    toast(
      result.detail ?? "The memory engine refused the request.",
      result.available ? "error" : "info",
    );
    return false;
  }

  function renderFacts(): void {
    if (shown.facts.length === 0) {
      factList.replaceChildren(h("p", { class: "hint", text: "No facts to show." }));
      return;
    }
    factList.replaceChildren(...shown.facts.map(renderFact));
  }

  function renderFact(fact: MemoryFact): HTMLElement {
    if (shown.editing === fact.id) {
      const field = h("input", {
        class: "input",
        attrs: { type: "text", id: `memory-edit-${fact.id}` },
      });
      field.value = fact.text;
      const save = h("button", {
        class: "button button--primary",
        text: "Save",
        attrs: { type: "button" },
      });
      const cancel = h("button", { class: "button", text: "Cancel", attrs: { type: "button" } });
      save.addEventListener("click", () => {
        const text = field.value.trim();
        if (text.length === 0) {
          toast("A fact needs some text.", "error");
          return;
        }
        save.disabled = true;
        void editFact(fact.id, text).then((result) => {
          save.disabled = false;
          if (report(result, "Fact updated")) {
            shown.editing = null;
            void refresh();
          }
        });
      });
      cancel.addEventListener("click", () => {
        shown.editing = null;
        renderFacts();
      });
      return h("div", { class: "field" }, [field, h("div", { class: "row" }, [save, cancel])]);
    }

    const edit = h("button", { class: "button", text: "Edit", attrs: { type: "button" } });
    edit.addEventListener("click", () => {
      shown.editing = fact.id;
      renderFacts();
    });
    const forget = h("button", { class: "button", text: "Forget", attrs: { type: "button" } });
    forget.addEventListener("click", () => {
      forget.disabled = true;
      void forgetFact(fact.id).then((result) => {
        forget.disabled = false;
        report(result, "Fact forgotten");
        void refresh();
      });
    });

    const updated =
      fact.updatedAt > fact.createdAt ? ` · updated ${formatStamp(fact.updatedAt)}` : "";
    return h("div", { class: "field", attrs: { "data-fact-id": String(fact.id) } }, [
      h("p", { class: "field__value", text: fact.text }),
      h("p", { class: "hint", text: `Learned ${formatStamp(fact.createdAt)}${updated}` }),
      h("div", { class: "row" }, [edit, forget]),
    ]);
  }

  function renderEpisodes(): void {
    if (shown.episodes.length === 0) {
      episodeList.replaceChildren(h("p", { class: "hint", text: "No sessions recorded." }));
      return;
    }
    episodeList.replaceChildren(
      ...shown.episodes.map((episode) => {
        const count = `${episode.messages} message${episode.messages === 1 ? "" : "s"}`;
        const ended =
          episode.endedAt === null ? "still open" : `ended ${formatStamp(episode.endedAt)}`;
        return h("div", { class: "field", attrs: { "data-episode-id": String(episode.id) } }, [
          h("p", {
            class: "field__value",
            text: episode.summary ?? `${count} — no summary yet`,
          }),
          h("p", {
            class: "hint",
            text: `${formatStamp(episode.startedAt)} · ${ended} · ${count}`,
          }),
        ]);
      }),
    );
  }

  /** Reload whatever the search box currently asks for. */
  async function refresh(): Promise<void> {
    const query = search.value.trim();
    const nextStatus = await loadMemoryStatus();
    if (!panel.isConnected) {
      return;
    }
    shown.status = nextStatus;
    paintStatus(statusNote, statusLine(nextStatus, session.settings.memory.enabled));
    paintStatus(engineNote, engineLine(nextStatus));

    if (query.length > 0) {
      const result = await searchMemory(query);
      if (!panel.isConnected) {
        return;
      }
      shown.facts = result.facts;
      shown.episodes = result.episodes;
      paintStatus(
        resultsNote,
        result.available
          ? `${shown.facts.length} fact(s) and ${shown.episodes.length} session(s) mention “${query}”.`
          : (result.detail ?? "Memory is not available — nothing can be searched."),
      );
    } else {
      const [factListing, episodeListing] = await Promise.all([loadFacts(), loadEpisodes()]);
      if (!panel.isConnected) {
        return;
      }
      shown.facts = factListing.facts;
      shown.episodes = episodeListing.episodes;
      paintStatus(
        resultsNote,
        nextStatus.available
          ? `${shown.facts.length} fact(s) shown, newest first. ${shown.episodes.length} session(s).`
          : (nextStatus.detail ?? "Memory is not available — nothing can be shown."),
      );
    }
    renderFacts();
    renderEpisodes();
  }

  void refresh();
}

/** The status used before the first answer arrives (so the switch's copy is already true). */
const EMPTY_STATUS: MemoryStatus = {
  available: false,
  enabled: false,
  detail: "checking",
  facts: 0,
  episodes: 0,
  messages: 0,
  embedded: false,
  model: "",
  extractor: false,
  pendingExtractions: 0,
  droppedExtractions: 0,
  failedExtractions: 0,
};
