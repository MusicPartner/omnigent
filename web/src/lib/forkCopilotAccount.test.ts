import { describe, expect, it } from "vitest";

import type { HarnessAccount } from "@/hooks/useHosts";
import {
  acpNotInstalledCopy,
  copilotAccounts,
  copilotAccountText,
  copilotCardLabel,
  copilotCredentialCopy,
  copilotOwnModels,
  copilotSignInStatus,
  forkCredentialCopy,
  githubSignIn,
  isCopilotAccountHarness,
} from "./forkCopilotAccount";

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

  it("counts Copilot's own models instead of listing them", () => {
    const second = { ...LOCAL_MODEL, id: "byok:Second", label: "Second model" };
    expect(copilotCardLabel([APPS_SIGN_IN, LOCAL_MODEL])).toBe(
      "GitHub account example-user (1 model of its own)",
    );
    expect(copilotCardLabel([APPS_SIGN_IN, LOCAL_MODEL, second])).toBe(
      "GitHub account example-user (2 models of its own)",
    );
  });

  it("names an environment token by its kind, never by its variable", () => {
    expect(copilotCardLabel([ENV_SIGN_IN])).toBe("GitHub token from the environment");
    expect(copilotCardLabel([ENV_SIGN_IN, LOCAL_MODEL])).toBe(
      "GitHub token from the environment (1 model of its own)",
    );
  });

  it("is undefined without a GitHub sign-in, including for Copilot's own models alone", () => {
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

  it("says the used account is used without a connection", () => {
    expect(lines(APPS_SIGN_IN, used(second))).toEqual([
      "second-login · credential store · used without a connection",
      "example-user · Copilot's sign-in file apps.json",
    ]);
  });

  it("changes nothing when both are the same account", () => {
    expect(lines(APPS_SIGN_IN, used(STORE_SIGN_IN), second)).toEqual([
      "example-user · credential store, Copilot's sign-in file apps.json · used",
      "second-login · credential store",
    ]);
  });

  it("says so for a sign-in file or a token whose account is unknown", () => {
    const unnamed = { ...APPS_SIGN_IN, label: "GitHub sign-in" };
    expect(lines(unnamed, used(STORE_SIGN_IN), second)[0]).toBe(
      "example-user · credential store · used without a connection",
    );
    expect(lines(APPS_SIGN_IN, used(ENV_SIGN_IN))[0]).toBe(
      "GitHub token · environment variable GH_TOKEN · used without a connection",
    );
  });
});

describe("a token stored by omnigent setup", () => {
  const SETUP = {
    id: "github:setup-token",
    label: "GitHub token stored by omnigent setup",
    auth_type: "in the secret store",
  };
  const rows = [used(STORE_SIGN_IN), SETUP];

  it("is what the harness without a terminal signs in with", () => {
    const copy = copilotCredentialCopy(providers(...rows), "my-laptop", "copilot");
    expect(copy.description).toBe(
      "Signed in to GitHub (stored by omnigent setup in the secret store).",
    );
    expect(copy.details).toEqual([
      "GitHub token · stored by omnigent setup in the secret store · used",
      "example-user · credential store",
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
    expect(copy.description).toBe("Signed in to GitHub (set in omnigent's config file).");
    expect(copilotCardLabel([written], "copilot")).toBe(
      "GitHub token set in omnigent's config file",
    );
  });

  it("counts as signed in only where sessions take it", () => {
    expect(copilotSignInStatus("copilot", providers(SETUP))).toBeNull();
    expect(copilotSignInStatus("copilot-native", providers(SETUP))?.text).toBe(
      "Not signed in to GitHub",
    );
  });
});

describe("a sign-in that sessions without a terminal don't take", () => {
  const ignored = used({ ...STORE_SIGN_IN, auth_type: "credential store" });
  const rows = [{ ...ignored, auth_type: `${ignored.auth_type}, not without a terminal` }];
  const lines = (harness: string) =>
    copilotCredentialCopy(providers(...rows, ENV_SIGN_IN), "my-laptop", harness).details;

  it("is not said to be used there", () => {
    expect(lines("copilot").join()).not.toContain("used");
  });

  it("stays marked for the terminal", () => {
    expect(lines("copilot-native")[0]).toBe("example-user · credential store · used");
  });
});

describe("copilotAccounts", () => {
  it.each([
    [
      "one login in two places",
      [APPS_SIGN_IN, used(STORE_SIGN_IN)],
      ["example-user · credential store, Copilot's sign-in file apps.json · used"],
    ],
    [
      "two logins and an environment token",
      [APPS_SIGN_IN, { ...STORE_SIGN_IN, label: "GitHub account second-login" }, used(ENV_SIGN_IN)],
      [
        "GitHub token · environment variable GH_TOKEN · used without a connection",
        "second-login · credential store",
        "example-user · Copilot's sign-in file apps.json",
      ],
    ],
    [
      "a sign-in file without a login",
      [{ ...APPS_SIGN_IN, label: "GitHub sign-in" }],
      ["GitHub account · Copilot's sign-in file apps.json"],
    ],
    [
      "rows without a mark",
      [APPS_SIGN_IN, { ...STORE_SIGN_IN, label: "GitHub account second-login" }],
      ["second-login · credential store", "example-user · Copilot's sign-in file apps.json"],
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
    "reports no GitHub sign-in without warning",
    (account) => {
      expect(copilotSignInStatus("copilot", account)).toEqual({
        text: "Not signed in to GitHub",
        tone: "neutral",
      });
    },
  );

  it("is null for any sign-in, and for a harness that isn't Copilot", () => {
    expect(copilotSignInStatus("copilot", providers(APPS_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("copilot", providers(STORE_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("acp:copilot-cli", providers(ENV_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("grok", undefined)).toBeNull();
  });
});

describe("copilotOwnModels", () => {
  it("names Copilot's own providers with their key state, and omits GitHub rows", () => {
    expect(
      copilotOwnModels([
        APPS_SIGN_IN,
        LOCAL_MODEL,
        { id: "byok:Hosted", label: "Hosted · openai", auth_type: "api_key" },
      ]),
    ).toBe(
      "Copilot has 2 models of its own: Local model · openai · localhost (does not require an API key), Hosted · openai (API key set).",
    );
  });

  it("is null when the host lists no providers", () => {
    expect(copilotOwnModels([APPS_SIGN_IN])).toBeNull();
  });
});

describe("copilotCredentialCopy", () => {
  it("reads a signed-in apps.json account, with no status override", () => {
    expect(copilotCredentialCopy(providers(APPS_SIGN_IN), "my-laptop")).toEqual({
      label: "GitHub sign-in",
      description: "Signed in to GitHub as example-user (Copilot's sign-in file apps.json).",
      details: [],
      status: undefined,
    });
  });

  it("reads a credential-store or environment sign-in as signed in", () => {
    expect(copilotCredentialCopy(providers(STORE_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub as example-user (credential store).",
    );
    expect(copilotCredentialCopy(providers(ENV_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub (environment variable GH_TOKEN).",
    );
  });

  it("lists every account beneath the one in use", () => {
    const second = used({ ...STORE_SIGN_IN, label: "GitHub account second-login" });
    const copy = copilotCredentialCopy(providers(APPS_SIGN_IN, second), "my-laptop");
    expect(copy.description).toBe("Signed in to GitHub as second-login (credential store).");
    expect(copy.details).toEqual([
      "second-login · credential store · used without a connection",
      "example-user · Copilot's sign-in file apps.json",
    ]);
  });

  it("lists Copilot's own models beneath the sign-in", () => {
    const copy = copilotCredentialCopy(providers(APPS_SIGN_IN, LOCAL_MODEL), "my-laptop");
    expect(copy.details).toEqual([
      "Copilot has 1 model of its own: Local model · openai · localhost (does not require an API key).",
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
    expect(copy?.description).toBe(
      "Signed in to GitHub as example-user (Copilot's sign-in file apps.json).",
    );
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
