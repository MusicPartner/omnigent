import { describe, expect, it } from "vitest";

import type { HarnessAccount } from "@/hooks/useHosts";
import type { ManagedConnection } from "@/lib/connectionsApi";
import {
  ACP_MODEL_CONNECTIONS_NOTE,
  acpNotInstalledCopy,
  acpSignInCopy,
  connectionModeCopy,
  connectionServesCopilot,
  copilotCardLabel,
  copilotCredentialCopy,
  copilotOwnModels,
  copilotSignInStatus,
  forkCredentialCopy,
  githubSignIn,
  isCopilotAccountHarness,
  passthroughCredentialNote,
  passthroughSignedIn,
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
const LOCAL_MODEL = {
  id: "byok:Local model",
  label: "Local model · openai · localhost",
  auth_type: "no_key",
};

function providers(...rows: { id: string; label: string; auth_type: string }[]): HarnessAccount {
  return { kind: "providers", providers: rows };
}

function connection(overrides: Partial<ManagedConnection>): ManagedConnection {
  return {
    id: "c1",
    name: "Team gateway",
    scope: "personal",
    gateway_url: "https://gateway.example.test",
    backend: "archestra",
    route: "",
    models: [],
    harnesses: ["copilot"],
    passthrough_families: [],
    api_key: "****abcd",
    passthrough_key: null,
    budget_key: null,
    ...overrides,
  };
}

describe("isCopilotAccountHarness", () => {
  it("covers the Copilot SDK and the Copilot CLI only", () => {
    expect(isCopilotAccountHarness("copilot")).toBe(true);
    expect(isCopilotAccountHarness("acp:copilot-cli")).toBe(true);
    expect(isCopilotAccountHarness("claude-native")).toBe(false);
    expect(isCopilotAccountHarness("grok")).toBe(false);
  });
});

describe("githubSignIn", () => {
  it("reads an apps.json sign-in as passthrough's, with its login", () => {
    expect(githubSignIn([APPS_SIGN_IN])).toEqual({
      kind: "passthrough",
      file: "apps.json",
      login: "example-user",
    });
  });

  it("prefers the passthrough file over a credential-store entry", () => {
    const sign = githubSignIn([STORE_SIGN_IN, { ...APPS_SIGN_IN, label: "GitHub sign-in" }]);
    expect(sign).toEqual({ kind: "passthrough", file: "apps.json", login: null });
  });

  it("classifies a credential-store or environment sign-in as one passthrough cannot use", () => {
    expect(githubSignIn([STORE_SIGN_IN])).toEqual({
      kind: "credential-store",
      login: "example-user",
    });
    expect(githubSignIn([ENV_SIGN_IN])).toEqual({ kind: "environment" });
  });

  it("reports no sign-in when only BYOK providers are listed", () => {
    expect(githubSignIn([LOCAL_MODEL])).toEqual({ kind: "none" });
  });
});

describe("passthroughSignedIn", () => {
  it("is true only for a usable apps.json or hosts.json sign-in", () => {
    expect(passthroughSignedIn(providers(APPS_SIGN_IN))).toBe(true);
    expect(passthroughSignedIn(providers(STORE_SIGN_IN))).toBe(false);
    expect(passthroughSignedIn(providers(ENV_SIGN_IN))).toBe(false);
    expect(passthroughSignedIn(undefined)).toBe(false);
  });
});

describe("copilotCardLabel", () => {
  const store = (login: string) => ({
    id: `github:credential-store:${login}`,
    label: `GitHub account ${login}`,
    auth_type: "credential store, passthrough cannot use it",
  });

  it("names the passthrough sign-in and counts the other distinct logins", () => {
    // Three sign-in rows, one login repeated: the apps.json sign-in and its credential-store twin.
    const rows = [APPS_SIGN_IN, store("example-user"), store("second-login")];
    expect(copilotCardLabel(rows)).toBe("GitHub account example-user +1 more");
  });

  it("shows no count when every sign-in row is the same login", () => {
    expect(copilotCardLabel([APPS_SIGN_IN, store("example-user")])).toBe(
      "GitHub account example-user",
    );
  });

  it("names the first other sign-in when passthrough has none, with no count for one login", () => {
    expect(copilotCardLabel([store("second-login"), store("second-login")])).toBe(
      "GitHub account second-login",
    );
  });

  it("counts Copilot's own models instead of listing them", () => {
    const second = { ...LOCAL_MODEL, id: "byok:Second", label: "Second model" };
    expect(copilotCardLabel([APPS_SIGN_IN, LOCAL_MODEL])).toBe(
      "GitHub account example-user · 1 own model",
    );
    expect(copilotCardLabel([APPS_SIGN_IN, LOCAL_MODEL, second])).toBe(
      "GitHub account example-user · 2 own models",
    );
  });

  it("names an environment token by its kind, never by its variable", () => {
    expect(copilotCardLabel([ENV_SIGN_IN])).toBe("GitHub token from the environment");
    expect(copilotCardLabel([ENV_SIGN_IN, LOCAL_MODEL])).toBe(
      "GitHub token from the environment · 1 own model",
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

describe("copilotSignInStatus", () => {
  it("is neutral 'Not reported' when the host reports no Copilot account", () => {
    expect(copilotSignInStatus("copilot", undefined)).toEqual({
      text: "Not reported",
      tone: "neutral",
    });
    expect(copilotSignInStatus("acp:copilot-cli", { kind: "none" })?.text).toBe("Not reported");
  });

  it("warns 'Not signed in to GitHub' when the probe finds no sign-in", () => {
    const warning = { text: "Not signed in to GitHub", tone: "warning" };
    expect(copilotSignInStatus("copilot", providers())).toEqual(warning);
    expect(copilotSignInStatus("copilot", providers(LOCAL_MODEL))).toEqual(warning);
  });

  it("is null for any sign-in, and for a harness that isn't Copilot", () => {
    expect(copilotSignInStatus("copilot", providers(APPS_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("copilot", providers(STORE_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("acp:copilot-cli", providers(ENV_SIGN_IN))).toBeNull();
    expect(copilotSignInStatus("grok", undefined)).toBeNull();
  });
});

describe("passthroughCredentialNote", () => {
  it("names only the files passthrough reads, for a sign-in it cannot use", () => {
    const note =
      "Passthrough model connections can't use this sign-in. They read only Copilot's apps.json or hosts.json.";
    expect(passthroughCredentialNote(providers(STORE_SIGN_IN))).toBe(note);
    expect(passthroughCredentialNote(providers(ENV_SIGN_IN))).toBe(note);
  });

  it("is null when passthrough can use the sign-in, or there is none to report", () => {
    expect(passthroughCredentialNote(providers(APPS_SIGN_IN))).toBeNull();
    expect(passthroughCredentialNote(providers())).toBeNull();
    expect(passthroughCredentialNote(undefined)).toBeNull();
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
      "Copilot's own models: Local model · openai · localhost (no key), Hosted · openai (API key set)",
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
      description: "Signed in to GitHub as example-user (apps.json)",
      details: [],
      status: undefined,
    });
  });

  it("reads a credential-store or environment sign-in as signed in", () => {
    expect(copilotCredentialCopy(providers(STORE_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub as example-user (credential store)",
    );
    expect(copilotCredentialCopy(providers(ENV_SIGN_IN), "my-laptop").description).toBe(
      "Signed in to GitHub through an environment variable",
    );
  });

  it("asks the user to sign in, in the warning style, when the machine has no sign-in", () => {
    const copy = copilotCredentialCopy(providers(), "my-laptop");
    expect(copy.description).toBe(
      "Sign in to GitHub Copilot on my-laptop, or use a model connection that has its own key.",
    );
    expect(copy.status).toEqual({ text: "Not signed in to GitHub", tone: "warning" });
  });

  it("lists Copilot's own models beneath the sign-in", () => {
    const copy = copilotCredentialCopy(providers(APPS_SIGN_IN, LOCAL_MODEL), "my-laptop");
    expect(copy.details).toEqual([
      "Copilot's own models: Local model · openai · localhost (no key)",
    ]);
  });

  it("says so, without an error, for an older host that reports no Copilot account", () => {
    expect(copilotCredentialCopy(undefined, "my-laptop")).toEqual({
      label: "GitHub sign-in",
      description:
        "Not reported by my-laptop. Update Omnigent on my-laptop to see its GitHub sign-in.",
      details: [],
      status: { text: "Not reported", tone: "neutral" },
    });
    expect(copilotCredentialCopy({ kind: "none" }, "my-laptop").details).toEqual([]);
  });
});

describe("acpSignInCopy", () => {
  it("names the catalog agent's own login command", () => {
    expect(acpSignInCopy("grok login --device-auth", "my-laptop")).toBe(
      "Uses its own sign-in. Run grok login --device-auth on my-laptop.",
    );
  });

  it("gives a generic instruction for a user agent with no catalog login", () => {
    expect(acpSignInCopy(null, "my-laptop")).toBe(
      "Uses its own sign-in. Run the agent's sign-in command on my-laptop.",
    );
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
    fallbackLabel: "Signed in",
  } as const;

  it("routes Copilot harnesses to the GitHub copy, whichever row kind they use", () => {
    const copy = forkCredentialCopy({
      ...acpAgent,
      harness: "acp:copilot-cli",
      account: providers(APPS_SIGN_IN),
      loginCommand: null,
      fallbackLabel: "Providers",
    });
    expect(copy?.description).toBe("Signed in to GitHub as example-user (apps.json)");
  });

  it("gives an installed ACP agent its sign-in line under the card's own headline", () => {
    expect(forkCredentialCopy(acpAgent)).toEqual({
      label: "Signed in",
      description: "Uses its own sign-in. Run grok login --device-auth on my-laptop.",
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

describe("connectionModeCopy", () => {
  const passthrough = connection({ passthrough_families: ["copilot"] });

  it("describes an inference-key connection, which needs no GitHub sign-in here", () => {
    expect(connectionModeCopy(connection({}), providers(), "my-laptop")).toEqual({
      text: "Uses the connection's key. No GitHub sign-in needed on this machine.",
      warning: false,
    });
  });

  it("says a passthrough connection uses the sign-in apps.json holds", () => {
    expect(connectionModeCopy(passthrough, providers(APPS_SIGN_IN), "my-laptop")).toEqual({
      text: "Uses your own GitHub Copilot sign-in on my-laptop.",
      warning: false,
    });
  });

  it("warns when no sign-in a passthrough connection can use was found", () => {
    expect(connectionModeCopy(passthrough, providers(STORE_SIGN_IN), "my-laptop")).toEqual({
      text: "Needs your own GitHub Copilot sign-in on my-laptop. No sign-in this connection can use was found.",
      warning: true,
    });
  });

  it("warns, without an error, for a passthrough connection on a machine that reports nothing", () => {
    expect(connectionModeCopy(passthrough, undefined, "my-laptop")).toEqual({
      text: "Needs your own GitHub Copilot sign-in on my-laptop. This machine does not report its sign-in.",
      warning: true,
    });
  });
});

describe("connectionServesCopilot", () => {
  it("is true for a connection that lists the copilot family", () => {
    expect(connectionServesCopilot(connection({ harnesses: ["claude"] }))).toBe(false);
    expect(connectionServesCopilot(connection({ harnesses: ["copilot", "codex"] }))).toBe(true);
  });
});

describe("ACP_MODEL_CONNECTIONS_NOTE", () => {
  it("says connections don't apply to an agent with its own sign-in", () => {
    expect(ACP_MODEL_CONNECTIONS_NOTE).toBe(
      "Model connections don't apply: this agent uses its own sign-in.",
    );
  });
});
