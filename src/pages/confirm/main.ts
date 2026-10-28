import "./confirm.css";

import { CONFIRM_ROOT_ID, mountConfirmPage } from "./confirm";

/**
 * Confirmation window bootstrap.
 *
 * One page, one question: the mount reads the pending queue itself, so there is nothing to load
 * first. A missing root can only mean the document and the bundle disagree, which is a build
 * mistake worth a console error rather than a blank always-on-top window.
 */
function bootstrap(): void {
  const root = document.getElementById(CONFIRM_ROOT_ID);
  if (root === null) {
    console.error("[allice] #confirm-root missing — confirmation UI aborted");
    return;
  }
  void mountConfirmPage(root);
}

bootstrap();
