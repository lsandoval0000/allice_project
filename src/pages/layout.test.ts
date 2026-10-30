/**
 * Layout invariants for the five shipped windows (SP-8 node 8.5).
 *
 * The defect this pins is not a colour or a spacing value: it is the *shape* of each window's
 * layout. With a 200-message conversation and 50 items per list, the chat grid's five `auto`
 * rows claimed their whole content height, the settings pane grew past the window, and the
 * wizard's footer was pushed below a window that could not scroll — controls ended up clipped
 * and the primary action out of reach. Those shapes are declared in CSS, so the regression is
 * caught here, without a browser, by reading the five stylesheets and asserting the properties
 * that make each page give way instead of overflowing.
 *
 * Every assertion names the property that actually changed for the measured defect; none of them
 * is a snapshot of the file, so a later restyle is free as long as the shape holds.
 */

import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

/** Reads a stylesheet beside this test, with comments removed (they contain braces in prose). */
function source(relative: string): string {
  const text = readFileSync(new URL(relative, import.meta.url), "utf8");
  return text.replace(/\/\*[\s\S]*?\*\//g, "");
}

/**
 * The text with every `@media` block removed.
 *
 * A conditional rule only applies inside its condition, so it must not overwrite the unconditional
 * declaration of the same property for the tests that read the base shape (the `.settings` grid is
 * a rail beside the pane above the breakpoint and a single column below it). The condition is
 * asserted by reading its block explicitly, with `mediaBlock`.
 */
function stripMedia(css: string): string {
  let text = css;
  for (let start = text.indexOf("@media"); start >= 0; start = text.indexOf("@media")) {
    let depth = 0;
    let end = text.length;
    for (let index = text.indexOf("{", start); index < text.length; index += 1) {
      if (text[index] === "{") {
        depth += 1;
      }
      if (text[index] === "}") {
        depth -= 1;
        if (depth === 0) {
          end = index + 1;
          break;
        }
      }
    }
    text = text.slice(0, start) + text.slice(end);
  }
  return text;
}

/**
 * The declarations that apply to `selector`, merged across every rule whose selector list
 * contains it in cascade order (later declarations win, as they do for equal specificity). A Map
 * keeps each assertion to one property.
 */
function declarations(css: string, selector: string): Map<string, string> {
  const wanted = selector.trim();
  const found = new Map<string, string>();
  for (const match of stripMedia(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = (match[1] ?? "").split(",").map((entry) => entry.trim());
    if (!selectors.includes(wanted)) {
      continue;
    }
    for (const entry of (match[2] ?? "").split(";")) {
      const colon = entry.indexOf(":");
      if (colon < 0) {
        continue;
      }
      const name = entry.slice(0, colon).trim();
      if (name.length > 0) {
        found.set(
          name,
          entry
            .slice(colon + 1)
            .replace(/\s+/g, " ")
            .trim(),
        );
      }
    }
  }
  return found;
}

/**
 * The body of one `@media` rule, by its condition.
 *
 * A media query is where a layout states its *breakpoint* — the width below which a shape changes.
 * The declarations inside it are read with the same helper the top-level rules use, so the
 * assertions stay about properties rather than about the file's text.
 */
function mediaBlock(css: string, condition: string): string {
  const marker = `@media ${condition}`;
  const start = css.indexOf(marker);
  if (start < 0) {
    return "";
  }
  const open = css.indexOf("{", start);
  if (open < 0) {
    return "";
  }
  let depth = 0;
  for (let index = open; index < css.length; index += 1) {
    const char = css[index];
    if (char === "{") {
      depth += 1;
    }
    if (char === "}") {
      depth -= 1;
      if (depth === 0) {
        return css.slice(open + 1, index);
      }
    }
  }
  return "";
}

/** Splits a track list on whitespace, keeping `minmax(0, 1fr)` as one track. */
function tracks(value: string): string[] {
  const result: string[] = [];
  let depth = 0;
  let current = "";
  for (const char of value) {
    if (char === "(") depth += 1;
    if (char === ")") depth -= 1;
    if (depth === 0 && /\s/.test(char)) {
      if (current.length > 0) {
        result.push(current);
        current = "";
      }
      continue;
    }
    current += char;
  }
  if (current.length > 0) {
    result.push(current);
  }
  return result;
}

describe("chat window (chat.css)", () => {
  const css = source("./chat/chat.css");

  it("gives the conversation the only flexible row and bounds the other four", () => {
    const chat = declarations(css, ".chat");
    const rows = tracks(chat.get("grid-template-rows") ?? "");

    expect(rows).toHaveLength(5);
    // Exactly one track gives: the conversation. Two would mean one of them can be starved.
    expect(rows.filter((row) => row === "minmax(0, 1fr)")).toHaveLength(1);
    // A bare `auto` track is sized by its content: twelve steps plus a proposal card made the
    // five of them taller than an 800x560 window (measured), crushing the conversation to 40 px
    // and pushing the composer out of it.
    expect(rows).not.toContain("auto");
    for (const row of rows) {
      expect(row === "max-content" || row.startsWith("minmax(0,")).toBe(true);
    }
    expect(chat.get("min-height")).toBe("0");
  });

  it("caps the task panel and lets the panel itself scroll", () => {
    const panel = declarations(css, ".task-panel");
    expect(panel.get("max-height")).toMatch(/^\d+vh$/);
    expect(panel.get("min-height")).toBe("0");
    expect(panel.get("overflow-y")).toBe("auto");
  });

  it("keeps both capped task lists scrolling on their own", () => {
    for (const selector of [".task-panel__steps", ".task-panel__permissions"]) {
      const list = declarations(css, selector);
      expect(list.get("max-height"), selector).toMatch(/^\d+px$/);
      expect(list.get("overflow-y"), selector).toBe("auto");
    }
  });

  it("caps the proposal slot and the diff scroller", () => {
    const slot = declarations(css, ".proposal-cards");
    expect(slot.get("max-height")).toMatch(/^\d+vh$/);
    expect(slot.get("min-height")).toBe("0");
    expect(slot.get("overflow-y")).toBe("auto");

    const diff = declarations(css, ".proposal-card__diff-body");
    expect(diff.get("max-height")).toMatch(/^\d+px$/);
    expect(["auto", "scroll"]).toContain(diff.get("overflow"));
  });

  it("keeps the conversation the one region that scrolls", () => {
    const messages = declarations(css, ".chat__messages");
    expect(messages.get("min-height")).toBe("0");
    expect(messages.get("overflow-y")).toBe("auto");
  });

  it("bounds the composer's growing input so a draft cannot starve the conversation", () => {
    expect(declarations(css, ".composer__input").get("max-height")).toMatch(
      /^min\(\d+px, \d+vh\)$/,
    );
  });

  it("wraps a long backend notice instead of widening the header", () => {
    expect(declarations(css, ".chat__notice").get("overflow-wrap")).toBe("anywhere");
  });
});

describe("settings window (settings.css)", () => {
  const css = source("./settings/settings.css");

  it("bounds the content column so the pane, not the document, scrolls", () => {
    const settings = declarations(css, ".settings");
    expect(tracks(settings.get("grid-template-columns") ?? "")).toEqual([
      "var(--rail-width)",
      "minmax(0, 1fr)",
    ]);
    expect(settings.get("grid-template-rows")).toBe("minmax(0, 1fr)");
    expect(settings.get("min-height")).toBe("0");

    const content = declarations(css, ".content");
    expect(content.get("min-height")).toBe("0");
    expect(content.get("overflow-y")).toBe("auto");
  });

  it("keeps the rail scrollable and the page action in view", () => {
    const rail = declarations(css, ".rail");
    expect(rail.get("min-height")).toBe("0");
    expect(rail.get("overflow-y")).toBe("auto");

    const footer = declarations(css, ".footer");
    expect(footer.get("position")).toBe("sticky");
    expect(footer.get("bottom")).toBe("0");
  });

  it("wraps a row of controls instead of widening the pane", () => {
    expect(declarations(css, ".row").get("flex-wrap")).toBe("wrap");
  });

  it("stacks the rail above the pane at the smallest shipped width", () => {
    // The defect (SP-8 8.6): at the 560 x 520 minimum the fixed 196 px rail left the pane 308 px,
    // and its content needed ~130 px more — a horizontal scrollbar *inside* `.content` while the
    // document itself stayed put, which is why 8.5's clause passed. Below this breakpoint the shell
    // has one column, so the pane owns the whole width and no card can ask for more than it has.
    const narrow = mediaBlock(css, "(max-width: 719px)");
    expect(narrow).not.toBe("");

    const settings = declarations(narrow, ".settings");
    expect(tracks(settings.get("grid-template-columns") ?? "")).toEqual(["minmax(0, 1fr)"]);
    expect(settings.get("grid-template-rows")).toBe("auto minmax(0, 1fr)");

    // The rail becomes a wrapping row of tabs: seven tabs cannot stack in a 560 px column without
    // costing the pane the width the fix just gave it.
    const tabs = declarations(narrow, ".rail__tabs");
    expect(tabs.get("flex-direction")).toBe("row");
    expect(tabs.get("flex-wrap")).toBe("wrap");
    expect(declarations(narrow, ".rail").get("flex-wrap")).toBe("wrap");
  });

  it("lets an unbreakable line wrap instead of setting the pane's minimum width", () => {
    // Paths, skill names and sidecar tracebacks have no break points. `overflow-wrap: anywhere`
    // (not `break-word`) also shrinks the element's min-content size, which is what keeps a long
    // line from becoming the pane's minimum width at any size.
    expect(declarations(css, ".hint").get("overflow-wrap")).toBe("anywhere");
    expect(declarations(css, "code").get("overflow-wrap")).toBe("anywhere");

    // A flex child's automatic minimum is its content's; the floor is what lets these two shrink.
    expect(declarations(css, ".panel").get("min-width")).toBe("0");
    expect(declarations(css, ".card").get("min-width")).toBe("0");
  });
});

describe("setup window (wizard.css)", () => {
  const css = source("./settings/wizard.css");

  it("declares the 190 px rail and the 220 px screenshot bounded", () => {
    const layout = declarations(css, ".wizard__layout");
    expect(tracks(layout.get("grid-template-columns") ?? "")).toEqual(["190px", "minmax(0, 1fr)"]);
    expect(layout.get("grid-template-rows")).toBe("minmax(0, 1fr)");
    expect(layout.get("min-height")).toBe("0");

    const shot = declarations(css, ".wizard__shot-image");
    expect(shot.get("max-width")).toBe("100%");
    expect(shot.get("max-height")).toMatch(/^\d+px$/);
  });

  it("scrolls the body and the step list, never the window", () => {
    expect(declarations(css, ".wizard").get("overflow")).toBe("hidden");

    for (const selector of [".wizard__body", ".wizard__steps"]) {
      const pane = declarations(css, selector);
      expect(pane.get("min-height"), selector).toBe("0");
      expect(pane.get("overflow-y"), selector).toBe("auto");
    }
    // A footer that shrinks clips its own buttons instead of scrolling: that is how the three
    // actions ended up 67 px below an 800x560 window.
    expect(declarations(css, ".wizard__footer").get("flex")).toBe("none");
  });

  it("keeps the key command block scrolling sideways", () => {
    expect(declarations(css, ".wizard__code").get("overflow-x")).toBe("auto");
  });
});

describe("confirmation window (confirm.css)", () => {
  const css = source("./confirm/confirm.css");

  it("scrolls the fixed-height window inside the card", () => {
    expect(declarations(css, "#confirm-root").get("overflow")).toBe("hidden");

    const card = declarations(css, ".confirm");
    expect(card.get("min-width")).toBe("0");
    expect(card.get("min-height")).toBe("0");
    expect(card.get("overflow-y")).toBe("auto");
  });

  it("pins the two answers to the bottom of the card", () => {
    const actions = declarations(css, ".confirm__actions");
    expect(actions.get("position")).toBe("sticky");
    expect(actions.get("bottom")).toBe("0");
  });
});

describe("avatar overlay (overlay/styles.css)", () => {
  const css = source("./overlay/styles.css");

  it("keeps the fixed, transparent window from scrolling", () => {
    const html = declarations(css, "html");
    expect(html.get("overflow")).toBe("hidden");
    expect(html.get("height")).toBe("100%");
  });

  it("lets the fallback card scroll rather than clip its hint", () => {
    const card = declarations(css, ".overlay-fallback");
    expect(card.get("min-height")).toBe("0");
    expect(card.get("overflow-y")).toBe("auto");
  });
});
