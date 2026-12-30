import { describe, expect, it } from "vitest";

import type { HarnessAccount } from "@/hooks/useHosts";
import {
  acpNotInstalledCopy,
  copilotAccounts,
  copilotAccountText,
  copilotCardLabel,
  copilotCredentialCopy,
  copilotNeedsSignIn,
  copilotOtherSignIns,
  copilotProviders,
  copilotSignInStatus,
  copilotSwitch,
  copilotTokenBeforeLogin,
  forkCredentialCopy,
  githubSignIn,
  isCopilotAccountHarness,
  signedInAccount,
  usedCopilotAccount,
} from "./forkCopilotAccount";
import HOST_CASES from "./forkCopilotAccountRows.json";

const APPS_SIGN_IN = {
  id: "github:apps.json",
  label: "GitHub account example-user",
  auth_type: "apps.json",
};
const STORE_SIGN_IN = {
  id: "github:credential-store:example-user",
  label: "GitHub account example-user",
  auth_type: "credential store, passthrough cannot use it",
};
const ENV_SIGN_IN = {
  id: "github:env:GH_TOKEN",
  label: "GitHub sign-in (GH_TOKEN)",
  auth_type: "environment, passthrough cannot use it",
};
// The row the host marks as the one its sessions sign in with.
function used<Row extends { auth_type: string }>(row: Row): Row {
  return { ...row, auth_type: `${row.auth_type}, used by sessions` };
}

const LOCAL_MODEL = {
  id: "byok:Local model",
  label: "Local model · openai · localhost",
  auth_type: "no_key",
};

function providers(...rows: { id: string; label: string; auth_type: string }[]): HarnessAccount {
  return { kind: "providers", providers: rows };
}

describe("isCopilotAccountHarness", () => {
  it("covers the Copilot SDK, the terminal and the ACP agent only", () => {
    expect(isCopilotAccountHarness("copilot")).toBe(true);
    expect(isCopilotAccountHarness("copilot-native")).toBe(true);
    expect(isCopilotAccountHarness("acp:copilot-cli")).toBe(true);
    expect(isCopilotAccountHarness("acp:copilot-cli--review")).toBe(true);
    expect(isCopilotAccountHarness("acp:copilot-client")).toBe(false);
    expect(isCopilotAccountHarness("claude-native")).toBe(false);
    expect(isCopilotAccountHarness("grok")).toBe(false);
  });
});

describe("githubSignIn", () => {
  it("reads an apps.json sign-in as passthrough's", () => {
    expect(githubSignIn([APPS_SIGN_IN])).toEqual({ kind: "passthrough" });
  });

  it("prefers the passthrough file over a credential-store entry", () => {
    expect(githubSignIn([STORE_SIGN_IN, APPS_SIGN_IN])).toEqual({ kind: "passthrough" });
  });

  it("classifies a credential-store or environment sign-in as one passthrough cannot use", () => {
    expect(githubSignIn([STORE_SIGN_IN])).toEqual({ kind: "credential-store" });
    expect(githubSignIn([ENV_SIGN_IN])).toEqual({ kind: "environment", variable: "GH_TOKEN" });
  });

  it("reports no sign-in when only BYOK providers are listed", () => {
    expect(githubSignIn([LOCAL_MODEL])).toEqual({ kind: "none" });
  });
});

describe("copilotCardLabel", () => {
  const store = (login: string) => ({
    id: `github:credential-store:${login}`,
    label: `GitHub account ${login}`,
    auth_type: "credential store, passthrough cannot use it",
  });

  it("names the marked sign-in wherever the host lists it", () => {
    const rows = [APPS_SIGN_IN, store("example-user"), used(store("second-login"))];
    expect(copilotCardLabel(rows)).toBe("GitHub account second-login +1 more");
  });

  it("names a marked environment token before the signed-in account", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, STORE_SIGN_IN, used(ENV_SIGN_IN)])).toBe(
      "GitHub token from the environment +1 more",
    );
  });

  it("names a credential-store login before an unmarked environment token or sign-in file", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, ENV_SIGN_IN, store("second-login")])).toBe(
      "GitHub account second-login +2 more",
    );
  });

  it("counts one login in another case once", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, store("Example-User")])).toBe(
      "GitHub account Example-User",
    );
  });

  it("does not count a sign-in file without a login beside another account", () => {
    const unnamed = { ...APPS_SIGN_IN, label: "GitHub sign-in" };
    expect(copilotCardLabel([unnamed, STORE_SIGN_IN])).toBe("GitHub account example-user");
    expect(copilotCardLabel([unnamed, ENV_SIGN_IN])).toBe("GitHub token from the environment");
  });

  it("shows no count when every sign-in row is the same login", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, store("example-user")])).toBe(
      "GitHub account example-user",
    );
  });

  it("shows no count for one login listed twice", () => {
    expect(copilotCardLabel([store("second-login"), store("second-login")])).toBe(
      "GitHub account second-login",
    );
  });

  it("names an environment token by its kind, never by its variable", () => {
    expect(copilotCardLabel([ENV_SIGN_IN])).toBe("GitHub token from the environment");
  });

  it("ignores the models of its own that an older host still reports", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, LOCAL_MODEL])).toBe("GitHub account example-user");
    expect(copilotCredentialCopy(providers(APPS_SIGN_IN, LOCAL_MODEL), "my-laptop")).toEqual(
      copilotCredentialCopy(providers(APPS_SIGN_IN), "my-laptop"),
    );
  });

  it("is undefined without a GitHub sign-in", () => {
    expect(copilotCardLabel([])).toBeUndefined();
    expect(copilotCardLabel([LOCAL_MODEL])).toBeUndefined();
  });

  it("keeps a long login within the grid card's status width", () => {
    const longLogin = "x".repeat(300);
    const label = copilotCardLabel([store(longLogin), store("other")]);
    expect(label).toBe(`GitHub account ${"x".repeat(29)}... +1 more`);
  });
});

describe("a connection that sends another sign-in than the used one", () => {
  const second = {
    ...STORE_SIGN_IN,
    id: "github:credential-store:second-login",
    label: "GitHub account second-login",
  };
  const lines = (...rows: (typeof APPS_SIGN_IN)[]) => copilotAccounts(rows).map(copilotAccountText);

  it("says the used account is used without a model connection", () => {
    expect(lines(APPS_SIGN_IN, used(second))).toEqual([
      "second-login · in use without a model connection",
      "example-user",
    ]);
  });

  it("changes nothing when both are the same account", () => {
    expect(lines(APPS_SIGN_IN, used(STORE_SIGN_IN), second)).toEqual([
      "example-user · in use",
      "second-login",
    ]);
  });

  it("says so for a sign-in file or a token whose account is unknown", () => {
    const unnamed = { ...APPS_SIGN_IN, label: "GitHub sign-in" };
    expect(lines(unnamed, used(STORE_SIGN_IN), second)[0]).toBe(
      "example-user · in use without a model connection",
    );
    expect(lines(APPS_SIGN_IN, used(ENV_SIGN_IN))[0]).toBe(
      "GitHub token from the environment · in use without a model connection",
    );
  });
});

describe("a token stored by omnigent setup, from an older host that doesn't mark it", () => {
  const SETUP = {
    id: "github:setup-token",
    label: "GitHub token stored by omnigent setup",
    auth_type: "in the secret store",
  };
  const rows = [used(STORE_SIGN_IN), SETUP];

  it("is what the harness without a terminal signs in with", () => {
    const copy = copilotCredentialCopy(providers(...rows), "my-laptop", "copilot");
    expect(copy.description).toBe("Signed in to GitHub:");
    expect(copy.details).toEqual([
      "GitHub token stored by omnigent setup · in use",
      "example-user",
    ]);
    expect(copilotCardLabel(rows, "copilot")).toBe("GitHub token stored by omnigent setup +1 more");
  });

  it.each(["copilot-native", "acp:copilot-cli", undefined])(
    "is not shown for %s, which keeps the login",
    (harness) => {
      expect(copilotCardLabel(rows, harness)).toBe("GitHub account example-user");
    },
  );

  it("says a hand-written token is set in the config file, not stored by setup", () => {
    const written = {
      ...SETUP,
      label: "GitHub token set in omnigent's config file",
      auth_type: "in the config file",
    };
    const copy = copilotCredentialCopy(providers(written), "my-laptop", "copilot");
    expect(copy.description).toBe("Signed in to GitHub with a token.");
    expect(copilotCardLabel([written], "copilot")).toBe(
      "GitHub token set in omnigent's config file",
    );
  });

  it("counts as signed in only where sessions take it", () => {
    expect(copilotSignInStatus("copilot", providers(SETUP))).toBeNull();
    expect(copilotCardLabel([SETUP], "copilot-native")).toBeUndefined();
  });
});

describe("a sign-in that sessions without a terminal don't take", () => {
  const ignored = used({ ...STORE_SIGN_IN, auth_type: "credential store" });
  const rows = [{ ...ignored, auth_type: `${ignored.auth_type}, not without a terminal` }];
  const lines = (harness: string) =>
    copilotCredentialCopy(providers(...rows, ENV_SIGN_IN), "my-laptop", harness).details;

  it("is not said to be used there", () => {
    expect(lines("copilot").join()).not.toContain("in use");
  });

  it("stays marked for the terminal", () => {
    expect(lines("copilot-native")[0]).toBe("example-user · in use");
  });
});

describe("copilotSwitch", () => {
  const SETUP = {
    id: "github:setup-token",
    label: "GitHub token stored by omnigent setup",
    auth_type: "in the secret store",
  };
  const on = (harness: string, ...rows: (typeof APPS_SIGN_IN)[]) =>
    copilotSwitch(providers(...rows), harness);

  it("can switch where the login decides, also beside a token no session takes", () => {
    expect(on("copilot-native", used(STORE_SIGN_IN))).toEqual({ blocked: false });
    expect(on("acp:copilot-cli", used(STORE_SIGN_IN), SETUP)).toEqual({ blocked: false });
  });

  it("names the token that goes before the login", () => {
    expect(on("copilot", STORE_SIGN_IN, used(ENV_SIGN_IN))).toEqual({
      blocked: true,
      reason:
        "The GH_TOKEN environment variable goes before Copilot's own login. To switch accounts, remove it first.",
    });
    const stored = on("copilot-native", ENV_SIGN_IN, used(SETUP));
    expect(stored?.replaceable).toBe(true);
    expect(stored?.reason).toBe(
      "The GitHub token stored by omnigent setup goes before Copilot's own login. To switch accounts, remove it first.",
    );
  });

  it("offers no switch where a connection uses the sign-in files", () => {
    const account = providers(APPS_SIGN_IN, used(STORE_SIGN_IN));
    expect(copilotSwitch(account, "copilot-native", "Gateway")).toEqual({
      blocked: false,
      reason:
        "Sessions on the model connection Gateway use the sign-in in apps.json or hosts.json, which `copilot login` doesn't change.",
    });
    expect(copilotSwitch(providers(used(ENV_SIGN_IN)), "copilot", "Gateway")?.blocked).toBe(true);
  });

  it("leaves a refused token to the card, and has nothing to switch without an account", () => {
    const refused = { ...SETUP, auth_type: `${used(SETUP).auth_type}, refused by GitHub` };
    expect(on("copilot", refused)).toEqual({ blocked: true });
    expect(on("copilot")).toBeNull();
    expect(copilotSwitch(undefined, "copilot")).toBeNull();
  });

  it("names what a sign-out leaves, and the token that goes first", () => {
    const account = providers(used(STORE_SIGN_IN), ENV_SIGN_IN);
    expect(copilotOtherSignIns(account, "copilot")).toBe("GH_TOKEN environment variable");
    expect(copilotTokenBeforeLogin(account, "copilot")).toBeNull();
    expect(usedCopilotAccount(account, "copilot")).toBe("example-user");

    const token = providers(STORE_SIGN_IN, used(ENV_SIGN_IN));
    expect(copilotTokenBeforeLogin(token, "copilot")).toBe("GH_TOKEN environment variable");
    expect(usedCopilotAccount(token, "copilot")).toBeNull();
    expect(signedInAccount(account, "copilot")).toEqual({ email: "example-user" });
    expect(signedInAccount(token, "copilot")).toEqual({});
    const other: HarnessAccount = { kind: "chatgpt", email: "user@example.com", plan: "Plus" };
    expect(signedInAccount(other, "codex-native")).toBe(other);
    expect(copilotOtherSignIns(providers(used(STORE_SIGN_IN)), "copilot")).toBeNull();
  });

  it("asks for a sign-in where Copilot has none of its own, or a refused token", () => {
    const needs = (...rows: (typeof APPS_SIGN_IN)[]) =>
      copilotNeedsSignIn(providers(...rows), "copilot-native");
    expect(needs()).toBe(true);
    expect(needs(APPS_SIGN_IN)).toBe(true);
    expect(
      needs({ ...used(SETUP), auth_type: `${used(SETUP).auth_type}, refused by GitHub` }),
    ).toBe(true);
    expect(needs(APPS_SIGN_IN, STORE_SIGN_IN)).toBe(false);
    expect(needs(used(ENV_SIGN_IN))).toBe(false);
    // An older host reports nothing, so the page can't tell.
    expect(copilotNeedsSignIn(undefined, "copilot-native")).toBe(false);
  });
});

describe("copilotAccounts", () => {
  it.each([
    ["one login in two places", [APPS_SIGN_IN, used(STORE_SIGN_IN)], ["example-user · in use"]],
    [
      "two logins and an environment token",
      [APPS_SIGN_IN, { ...STORE_SIGN_IN, label: "GitHub account second-login" }, used(ENV_SIGN_IN)],
      [
        "GitHub token from the environment · in use without a model connection",
        "second-login",
        "example-user",
      ],
    ],
    [
      "a sign-in file without a login",
      [{ ...APPS_SIGN_IN, label: "GitHub sign-in" }],
      ["GitHub account"],
    ],
    [
      "rows without a mark",
      [APPS_SIGN_IN, { ...STORE_SIGN_IN, label: "GitHub account second-login" }],
      ["second-login", "example-user"],
    ],
    ["own models only", [LOCAL_MODEL], []],
  ])("lists each account once for %s", (_case, rows, lines) => {
    expect(copilotAccounts(rows).map(copilotAccountText)).toEqual(lines);
  });
});

describe("copilotSignInStatus", () => {
  it("is neutral when the machine reports no Copilot account", () => {
    expect(copilotSignInStatus("copilot", undefined)).toEqual({
      text: "Sign-in not reported",
      tone: "neutral",
    });
    expect(copilotSignInStatus("acp:copilot-cli", { kind: "none" })?.text).toBe(
      "Sign-in not reported",
    );
  });

  it.each([providers(), providers(LOCAL_MODEL)])(
    "leaves a missing sign-in to the state of the harness",
    (account) => {
      expect(copilotSignInStatus("copilot", account)).toBeNull();
    },
  );

  it("is null for any sign-in, and for a harness that isn't Copilot", () => {
    expect(copilotSignInStatus("copilot", providers(APPS_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("copilot", providers(STORE_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("acp:copilot-cli", providers(ENV_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("grok", undefined)).toBeNull();
  });
});

describe("copilotCredentialCopy", () => {
  it("reads a signed-in apps.json account, with no status override", () => {
    expect(copilotCredentialCopy(providers(APPS_SIGN_IN), "my-laptop")).toEqual({
      label: "GitHub sign-in",
      description: "Signed in to GitHub as example-user.",
      details: [],
      status: undefined,
    });
  });

  it("reads a credential-store or environment sign-in as signed in", () => {
    expect(copilotCredentialCopy(providers(STORE_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub as example-user.",
    );
    expect(copilotCredentialCopy(providers(ENV_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub with a token from the environment.",
    );
  });

  it("lists every account beneath the one in use", () => {
    const second = used({ ...STORE_SIGN_IN, label: "GitHub account second-login" });
    const copy = copilotCredentialCopy(providers(APPS_SIGN_IN, second), "my-laptop");
    expect(copy.description).toBe("Signed in to GitHub:");
    expect(copy.details).toEqual([
      "second-login · in use without a model connection",
      "example-user",
    ]);
  });

  it("says so, without an error, for an older host that reports no Copilot account", () => {
    expect(copilotCredentialCopy(undefined, "my-laptop")).toEqual({
      label: "GitHub sign-in",
      description:
        "Not reported by my-laptop. Update Omnigent on my-laptop to see its GitHub sign-in.",
      details: [],
      status: { text: "Sign-in not reported", tone: "neutral" },
    });
    expect(copilotCredentialCopy({ kind: "none" }, "my-laptop").details).toEqual([]);
  });
});

describe("acpNotInstalledCopy", () => {
  it("asks to install the agent before signing in", () => {
    expect(acpNotInstalledCopy("Grok Build", "my-laptop")).toBe(
      "Uses its own sign-in. Install Grok Build first, then run its sign-in command on my-laptop.",
    );
  });
});

describe("forkCredentialCopy", () => {
  const acpAgent = {
    harness: "grok",
    name: "Grok Build",
    kind: "acp",
    installed: true,
    account: undefined,
    machine: "my-laptop",
    loginCommand: "grok login --device-auth",
    needsAuth: false,
  } as const;

  it("routes Copilot harnesses to the GitHub copy, whichever row kind they use", () => {
    const copy = forkCredentialCopy({
      ...acpAgent,
      harness: "acp:copilot-cli",
      account: providers(APPS_SIGN_IN),
      loginCommand: null,
    });
    expect(copy?.description).toBe("Signed in to GitHub as example-user.");
  });

  it.each([
    [false, "Uses its own sign-in", "To switch accounts, run"],
    [true, "Not signed in", "To sign in, run"],
  ])("describes the ACP credential when needsAuth is %s", (needsAuth, label, description) => {
    expect(forkCredentialCopy({ ...acpAgent, needsAuth })).toEqual({
      label,
      description,
      command: "grok login --device-auth",
      details: [],
    });
  });

  it("titles a not-installed ACP agent's card 'Sign-in' and says to install it first", () => {
    expect(forkCredentialCopy({ ...acpAgent, installed: false })).toEqual({
      label: "Sign-in",
      description:
        "Uses its own sign-in. Install Grok Build first, then run its sign-in command on my-laptop.",
      details: [],
    });
  });

  it("leaves Claude and Codex to the upstream card copy", () => {
    expect(
      forkCredentialCopy({ ...acpAgent, harness: "claude-native", kind: "native" }),
    ).toBeNull();
  });
});

describe("sign-ins nothing tells apart", () => {
  it("are listed once: two token variables without a login", () => {
    const rows = [
      ENV_SIGN_IN,
      { ...ENV_SIGN_IN, id: "github:env:GITHUB_TOKEN", label: "GitHub sign-in (GITHUB_TOKEN)" },
    ];
    expect(copilotAccounts(rows)).toHaveLength(1);
  });
});

// The rows the host's own test makes it send, so a wording changed on one side fails here or there.
describe("the host's account rows", () => {
  const account = (login: string | null, inUse: boolean, more: object = {}) =>
    expect.objectContaining({ login, used: inUse, ...more });
  const EXPECTED = {
    "a sign-in file and the credential store": [
      account("store-user", true, { signInFile: false, usedWithoutConnectionOnly: true }),
      account("file-user", false, { signInFile: true }),
    ],
    "a token variable beside a sign-in file and the credential store": [
      account(null, true, { token: "environment", usedWithoutConnectionOnly: true }),
      account("store-user", false, { token: null }),
      account("file-user", false, { signInFile: true }),
    ],
    "a model provider as the backend, without a terminal": [account("store-user", false)],
    "a token from omnigent's settings, without a terminal": [
      account(null, true, { token: "setup", title: "GitHub token stored by omnigent setup" }),
      account("store-user", false),
    ],
    "a token from omnigent's settings that GitHub refused": [
      account(null, true, { token: "setup", refused: true }),
    ],
    "only the sign-in of the GitHub CLI, without a terminal": [
      account(null, true, { title: "GitHub sign-in (GitHub CLI)" }),
    ],
    "the GitHub CLI beside a sign-in of Copilot": [account("store-user", true)],
    "the GitHub CLI on another host": [],
  };

  it("says that sessions use the sign-in of the GitHub CLI, and offers one of Copilot's own", () => {
    const { rows } = HOST_CASES.find(({ name }) => name.startsWith("only the sign-in of the"))!;
    for (const harness of ["copilot", "copilot-native", "acp:copilot-cli"]) {
      const card = copilotCredentialCopy(providers(...rows), "Laptop", harness);

      expect(card.description).toBe("Signed in to GitHub with the GitHub CLI.");
      expect(card.command).toBeUndefined();
      expect(copilotCardLabel(rows, harness)).toBe("GitHub sign-in (GitHub CLI)");
      expect(copilotNeedsSignIn(providers(...rows), harness)).toBe(true);
    }
  });

  it("says how to replace a stored token that GitHub refused", () => {
    const { rows } = HOST_CASES.find(({ name }) => name.endsWith("that GitHub refused"))!;
    for (const harness of ["copilot", "copilot-native", "acp:copilot-cli"]) {
      const card = copilotCredentialCopy(providers(...rows), "Laptop", harness);

      expect(card.status).toEqual({ text: "GitHub refused the token", tone: "warning" });
      expect(card.description).toMatch(/goes before Copilot's own login.* To replace or remove it/);
      expect(card.command).toBe("omnigent setup");
      expect(copilotSignInStatus(harness, providers(...rows))).toEqual(card.status);
    }
    const [refused] = copilotAccounts(copilotProviders(providers(...rows))!);
    expect(copilotAccountText(refused)).toBe(
      "GitHub token stored by omnigent setup · in use · refused by GitHub",
    );
  });

  it("has a reading for every case in the list", () => {
    expect(HOST_CASES.map(({ name }) => name)).toEqual(Object.keys(EXPECTED));
  });

  it.each(HOST_CASES)("reads $name", ({ name, rows, withoutTerminal }) => {
    const harness = withoutTerminal ? "copilot" : "acp:copilot-cli";
    const shown = copilotProviders(providers(...rows), harness)!;

    expect(copilotAccounts(shown)).toEqual(EXPECTED[name as keyof typeof EXPECTED]);
  });

  it.each(["copilot-native", "acp:copilot-cli"])("reads them for %s", (harness) => {
    const shown = (name: string) => {
      const { rows } = HOST_CASES.find((hostCase) => hostCase.name === name)!;
      return copilotAccounts(copilotProviders(providers(...rows), harness)!);
    };
    // The terminal's mark stays where only the harness without one doesn't take the sign-in.
    expect(shown("a model provider as the backend, without a terminal")).toEqual([
      account("store-user", true),
    ]);
    // A stored token is the one every Copilot harness signs in with.
    const stored = "a token from omnigent's settings, without a terminal";
    expect(shown(stored)).toEqual(EXPECTED[stored]);
  });
});
