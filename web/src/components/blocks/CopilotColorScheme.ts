// The native Copilot CLI draws in the colour scheme its terminal reports (DEC mode 2031). psmux
// always answers "dark", so the browser reports the web's own light or dark mode.

import type { Terminal } from "@xterm/xterm";

const COPILOT_TERMINAL_ID = "terminal_copilot_main";
const COLOR_SCHEME_MODE = 2031;

export interface CopilotColorScheme {
  /** Report the current mode. */
  report: () => void;
  /** Take the web's mode, reporting it when it changed. */
  setDark: (isDark: boolean) => void;
}

/** `null` for any attach but an interactive one to the native Copilot terminal. */
export function copilotColorScheme(
  term: Terminal,
  attach: { terminalId: string; readOnly: boolean } | undefined,
  isDark: boolean,
  send: (input: string) => void,
): CopilotColorScheme | null {
  if (attach?.terminalId !== COPILOT_TERMINAL_ID || attach.readOnly) return null;
  let dark = isDark;
  const report = () => send(`\x1b[?997;${dark ? 1 : 2}n`);
  // xterm's parser keeps its state between writes, so a split sequence still matches.
  term.parser.registerCsiHandler({ prefix: "?", final: "h" }, (params) => {
    if (params.includes(COLOR_SCHEME_MODE)) report();
    return false;
  });
  return {
    report,
    setDark(next) {
      if (next === dark) return;
      dark = next;
      report();
    },
  };
}
