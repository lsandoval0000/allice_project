import "./settings.css";

import { h, messageOf } from "./dom";
import { openSettingsSession, type SettingsSession } from "./session";
import { renderSettingsShell } from "./shell";

/**
 * Settings window bootstrap.
 *
 * The document is loaded (or created on first run) before anything is painted, so the pickers
 * always show persisted values rather than flickering through defaults.
 */
async function bootstrap(): Promise<void> {
  const root = document.getElementById("settings-root");
  if (root === null) {
    console.error("[allice] #settings-root missing — settings UI aborted");
    return;
  }

  let session: SettingsSession;
  try {
    session = await openSettingsSession();
  } catch (error) {
    root.replaceChildren(
      h("div", { class: "fatal" }, [
        h("h1", { class: "fatal__title", text: "Settings unavailable" }),
        h("p", {
          class: "hint",
          text: `The settings document could not be opened (${messageOf(error)}).`,
        }),
      ]),
    );
    return;
  }

  renderSettingsShell(root, session);
}

void bootstrap();
