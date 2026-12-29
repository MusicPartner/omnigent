/** The fork's vitest setup, run after upstream's `test-setup.ts`. */
import type * as PathModule from "node:path";
import type * as VmModule from "node:vm";
import type * as UserEventModule from "@testing-library/user-event";
import { beforeEach, expect, vi } from "vitest";

import type * as ConnectionsApiModule from "@/lib/connectionsApi";
import type * as ForkClaudeLaunchArgsModule from "@/lib/forkClaudeLaunchArgs";
import type * as SettingsCatalogModule from "@/pages/settings/search/catalog";

// Fixture paths start at `web/`, which `vitest --root web` doesn't make the working directory.
process.chdir(`${import.meta.dirname}/../..`);

// CI runs in UTC with the en-US locale; a developer's machine need not.
process.env.TZ = "UTC";

/** Make a call that names no locale name en-US: Node on Windows ignores `LANG`. */
function withDefaultLocale(args: unknown[], localeIndex: number): unknown[] {
  const filled = [...args];
  filled[localeIndex] ??= "en-US";
  return filled;
}

type LocaleRealm = Pick<typeof globalThis, "BigInt" | "Date" | "Intl" | "Number" | "String">;

/** Make every call in `realm` that names no locale name en-US. */
function setDefaultLocale({ BigInt, Date, Intl, Number, String }: LocaleRealm) {
  for (const name of [
    "Collator",
    "DateTimeFormat",
    "ListFormat",
    "NumberFormat",
    "PluralRules",
    "RelativeTimeFormat",
    "Segmenter",
  ] as const) {
    Object.defineProperty(Intl, name, {
      configurable: true,
      writable: true,
      value: new Proxy(Intl[name] as unknown as new (...args: unknown[]) => object, {
        construct: (target, args, newTarget) =>
          Reflect.construct(target, withDefaultLocale(args, 0), newTarget) as object,
        apply: (target, thisArg, args) =>
          Reflect.apply(
            target as unknown as (...args: unknown[]) => unknown,
            thisArg,
            withDefaultLocale(args, 0),
          ),
      }),
    });
  }

  // The built-in methods below read the system locale themselves, not through `Intl`.
  for (const [prototype, method, localeIndex] of [
    [Date.prototype, "toLocaleString", 0],
    [Date.prototype, "toLocaleDateString", 0],
    [Date.prototype, "toLocaleTimeString", 0],
    [Number.prototype, "toLocaleString", 0],
    [BigInt.prototype, "toLocaleString", 0],
    [String.prototype, "toLocaleLowerCase", 0],
    [String.prototype, "toLocaleUpperCase", 0],
    [String.prototype, "localeCompare", 1],
  ] as const) {
    const original = Reflect.get(prototype, method) as (...args: unknown[]) => unknown;
    Reflect.set(prototype, method, function (this: unknown, ...args: unknown[]) {
      return original.apply(this, withDefaultLocale(args, localeIndex));
    });
  }
}
setDefaultLocale(globalThis);

// The Spaces templates' tests run each template in a context of its own, with its own `Intl`.
if (expect.getState().testPath?.includes("Template")) {
  vi.doMock("node:vm", async (importOriginal) => {
    const vm = await importOriginal<typeof VmModule>();
    const createContext: typeof vm.createContext = (...args) => {
      const context = vm.createContext(...args);
      setDefaultLocale(vm.runInContext("globalThis", context) as LocaleRealm);
      return context;
    };
    return { ...vm, createContext, default: { ...vm, createContext } };
  });
}

// The Settings page audit renders the pages with the fork's server features off, so it can't show
// the fork's own settings. `forkSettingsAudit.test.tsx` makes the same checks for those.
if (expect.getState().testPath?.includes("settingsPageAudit")) {
  vi.doMock("@/pages/settings/search/catalog", async (importOriginal) => {
    const catalog = await importOriginal<typeof SettingsCatalogModule>();
    const { FORK_SETTINGS } = await import("@/pages/settings/search/catalog/forkSettings");
    const forkIds = new Set(FORK_SETTINGS.map((entry) => entry.id));
    return {
      ...catalog,
      SETTINGS_ENTRIES: catalog.SETTINGS_ENTRIES.filter((entry) => !forkIds.has(entry.id)),
    };
  });
}

// The fake servers of these upstream tests don't know the project's Model connections, so they
// answer as a server that has none. `ProjectSettingsDialog.connections.test.tsx` covers them.
if (
  /(ProjectSettingsDialog|FactorySmokeJourneys)\.test\.tsx$/.test(expect.getState().testPath ?? "")
) {
  vi.doMock("@/lib/connectionsApi", async (importOriginal) => ({
    ...(await importOriginal<typeof ConnectionsApiModule>()),
    listManagedConnections: async () => null,
  }));
}

// The fork names Claude Code's Manual mode where upstream sends no flag, which
// `claudeManualMode.fork.test.tsx` checks. The upstream tests below expect no flag. The dialog
// tests among them also cover agents, models and sandboxes, so each runs against upstream's
// launch args; the New Chat tests only expect the missing flag and are skipped.
const UPSTREAM_LAUNCH_ARGS_TESTS = [
  /^passes the chosen agent_id when switching agent$/,
  /^on a cross-host fork, handles .*another harness.*s model/,
  /^explains a failed gateway listing and still forks on Default$/,
  /^keeps a source's saved inference settings instead of offering/,
  /^runs in the sandbox the new-session page last used, cloning/,
];
let upstreamLaunchArgs = false;
if (/(ForkSession|WorkflowSession)Dialog\.test\.tsx$/.test(expect.getState().testPath ?? "")) {
  vi.doMock("@/lib/forkClaudeLaunchArgs", async (importOriginal) => {
    const fork = await importOriginal<typeof ForkClaudeLaunchArgsModule>();
    const { useMemo } = await import("react");
    return {
      ...fork,
      useClaudeArgs: (...args: Parameters<typeof fork.useClaudeArgs>) => {
        const [mode, touched, remembered] = args;
        const upstream = useMemo(() => {
          if (!touched.permission && !remembered) return undefined;
          return mode === "default" ? [] : ["--permission-mode", mode];
        }, [mode, touched.permission, remembered]);
        const named = fork.useClaudeArgs(...args);
        return upstreamLaunchArgs ? { args: upstream, shown: mode } : named;
      },
    };
  });
}
const REPLACED_TESTS = new Set([
  "omits terminal_launch_args when the permission mode is left on Default",
  "omits terminal_launch_args when permission mode is left at default for claude-native",
  // It expects no permission choice for an ACP agent; `useCopilotPermission.fork.test.tsx` covers
  // the one the fork offers there.
  "preserves Kilocode's Agent Harness setting under Other",
]);
beforeEach(({ task, skip }) => {
  upstreamLaunchArgs = UPSTREAM_LAUNCH_ARGS_TESTS.some((name) => name.test(task.name));
  if (REPLACED_TESTS.has(task.name)) skip();
});

// jsdom names `process.platform` in the user agent: `win32` matches none of the platforms the app
// labels, and upstream's tests expect the label CI's Linux gives.
if (process.platform === "win32" && typeof navigator !== "undefined") {
  Object.defineProperty(navigator, "userAgent", {
    configurable: true,
    value: navigator.userAgent.replace("win32", "linux"),
  });
}

// A 0 ms timer takes a clock tick of about 15 ms on Windows, and some tests wait for hundreds.
if (process.platform === "win32") vi.setConfig({ testTimeout: 20_000 });

// user-event waits for such a timer between its steps: the tray's hover card then closes before
// its test has finished clicking.
if (process.platform === "win32" && expect.getState().testPath?.includes("ComposerContextTray")) {
  vi.doMock("@testing-library/user-event", async (importOriginal) => {
    const original = await importOriginal<typeof UserEventModule>();
    const userEvent = {
      ...original.userEvent,
      setup: (options?: Parameters<typeof original.userEvent.setup>[0]) =>
        original.userEvent.setup({ delay: null, ...options }),
    };
    return { ...original, userEvent, default: userEvent };
  });
}

// The Settings source guard compares `node:path` results with the TypeScript compiler's file
// names, which always use `/`. Its tests get a `path` that answers with `/` on Windows too.
if (process.platform === "win32" && expect.getState().testPath?.includes("settingsSearchSource")) {
  vi.doMock("node:path", async (importOriginal) => {
    const { default: path } = await importOriginal<{ default: typeof PathModule }>();
    const forward = <Args extends unknown[]>(native: (...args: Args) => string) => {
      return (...args: Args) => native(...args).replaceAll("\\", "/");
    };
    const slashed = {
      ...path,
      sep: "/",
      dirname: forward(path.dirname),
      join: forward(path.join),
      normalize: forward(path.normalize),
      relative: forward(path.relative),
      resolve: forward(path.resolve),
    };
    return { ...slashed, default: slashed };
  });
}
