/**
 * Credential and model-connection copy for the Copilot and ACP harness pages (fork feature).
 *
 * A host reports the Copilot family as a `providers` account: one row per GitHub sign-in the
 * probe finds and one per Copilot BYOK provider. Passthrough reads only a GitHub sign-in in
 * apps.json or hosts.json, so only that row means passthrough can use the machine's sign-in.
 */
import type { HarnessAccount, HarnessAccountProvider } from "@/hooks/useHosts";
import type { ManagedConnection } from "@/lib/connectionsApi";
import type { HarnessRow } from "@/lib/harnessRows";

/** The harnesses whose account is the Copilot family's: the Copilot SDK and the Copilot CLI. */
export function isCopilotAccountHarness(harness: string): boolean {
  return harness === "copilot" || harness === "acp:copilot-cli";
}

const PASSTHROUGH_FILES = ["apps.json", "hosts.json"] as const;
const GITHUB_PREFIX = "github:";
const GITHUB_ACCOUNT_LABEL = "GitHub account ";
const AUTH_TYPE_TEXT: Readonly<Record<string, string>> = {
  no_key: "no key",
  api_key: "API key set",
  environment: "set in the environment",
};

/** The GitHub sign-in a host reports, by whether passthrough can use it. */
export type GitHubSignIn =
  | { kind: "passthrough"; file: string; login: string | null }
  | { kind: "credential-store"; login: string | null }
  | { kind: "environment" }
  | { kind: "none" };

/** The card copy for a Copilot or ACP harness: headline, sentence, and extra plain lines. */
export interface CredentialCopy {
  label: string;
  description: string;
  details: string[];
}

/** The GitHub login from a probe label such as "GitHub account octocat"; `null` otherwise. */
function loginOf(label: string): string | null {
  return label.startsWith(GITHUB_ACCOUNT_LABEL) ? label.slice(GITHUB_ACCOUNT_LABEL.length) : null;
}

/** The provider rows of a `providers` account; `null` when the host reports no such account. */
export function copilotProviders(
  account: HarnessAccount | undefined,
): HarnessAccountProvider[] | null {
  if (account?.kind !== "providers") return null;
  return account.providers ?? [];
}

/** The GitHub sign-in among the probe's rows. Passthrough's file wins over other sign-ins. */
export function githubSignIn(providers: readonly HarnessAccountProvider[]): GitHubSignIn {
  for (const file of PASSTHROUGH_FILES) {
    const row = providers.find((provider) => provider.id === `${GITHUB_PREFIX}${file}`);
    if (row) return { kind: "passthrough", file, login: loginOf(row.label) };
  }
  const stored = providers.find((provider) =>
    provider.id.startsWith(`${GITHUB_PREFIX}credential-store:`),
  );
  if (stored) return { kind: "credential-store", login: loginOf(stored.label) };
  if (providers.some((provider) => provider.id.startsWith(`${GITHUB_PREFIX}env:`))) {
    return { kind: "environment" };
  }
  return { kind: "none" };
}

/** Whether passthrough on this host can use the GitHub sign-in it reports. */
export function passthroughSignedIn(account: HarnessAccount | undefined): boolean {
  const providers = copilotProviders(account);
  return providers !== null && githubSignIn(providers).kind === "passthrough";
}

// The grid card's status line is one short label; a long login is cut to keep the title on one line.
const CARD_LOGIN_MAX = 32;

/**
 * The Harnesses card's status for a Copilot harness: one GitHub sign-in, the one passthrough can
 * use first, then the count of other distinct logins. Copilot's own models stay on the detail page.
 */
export function copilotCardLabel(providers: readonly HarnessAccountProvider[]): string {
  const signIns = providers.filter((provider) => provider.id.startsWith(GITHUB_PREFIX));
  if (signIns.length === 0) return "not signed in to GitHub";
  const passthrough = PASSTHROUGH_FILES.map((file) =>
    signIns.find((provider) => provider.id === `${GITHUB_PREFIX}${file}`),
  ).find((row) => row !== undefined);
  const primary = passthrough ?? signIns[0];
  const primaryLogin = loginOf(primary.label);
  const others = new Set(
    signIns
      .map((provider) => loginOf(provider.label))
      .filter((login): login is string => login !== null && login !== primaryLogin),
  );
  const head = primaryLogin ? `GitHub: ${shortLogin(primaryLogin)}` : "GitHub: signed in";
  return others.size > 0 ? `${head} +${others.size} more` : head;
}

function shortLogin(login: string): string {
  return login.length <= CARD_LOGIN_MAX ? login : `${login.slice(0, CARD_LOGIN_MAX - 3)}...`;
}

/** "Copilot's own models: …" for the non-GitHub rows, or `null` when there are none. */
export function copilotOwnModels(providers: readonly HarnessAccountProvider[]): string | null {
  const rows = providers.filter((provider) => !provider.id.startsWith(GITHUB_PREFIX));
  if (rows.length === 0) return null;
  const items = rows.map((provider) => {
    const suffix = AUTH_TYPE_TEXT[provider.auth_type];
    return suffix ? `${provider.label} (${suffix})` : provider.label;
  });
  return `Copilot's own models: ${items.join(", ")}`;
}

/** The note shown when the machine has a GitHub sign-in that passthrough cannot use. */
function passthroughNote(sign: GitHubSignIn): string | null {
  if (sign.kind !== "credential-store" && sign.kind !== "environment") return null;
  return "Passthrough can't use this sign-in. It reads only apps.json or hosts.json.";
}

function signInSentence(sign: GitHubSignIn): string {
  switch (sign.kind) {
    case "passthrough":
      return `Signed in to GitHub${sign.login ? ` as ${sign.login}` : ""} (${sign.file})`;
    case "credential-store":
      return `Signed in to GitHub${sign.login ? ` as ${sign.login}` : ""} (credential store)`;
    case "environment":
      return "Signed in to GitHub through an environment variable";
    case "none":
      return "Not signed in to GitHub";
  }
}

/**
 * The Copilot card: the GitHub sign-in in words, Copilot's own models, and the passthrough note.
 * A host that reports no `providers` account (an older host) says so instead.
 */
export function copilotCredentialCopy(
  account: HarnessAccount | undefined,
  machine: string,
): CredentialCopy {
  const providers = copilotProviders(account);
  if (providers === null) {
    return {
      label: "GitHub sign-in",
      description: `Not reported by ${machine}. Update ${machine} to see its GitHub sign-in.`,
      details: [],
    };
  }
  const sign = githubSignIn(providers);
  const details = [copilotOwnModels(providers), passthroughNote(sign)].filter(
    (line): line is string => line !== null,
  );
  return { label: "GitHub sign-in", description: signInSentence(sign), details };
}

/** An ACP agent's sign-in sentence: its catalog login command, or a generic run instruction. */
export function acpSignInCopy(loginCommand: string | null, machine: string): string {
  const action = loginCommand
    ? `run ${loginCommand} on ${machine}`
    : `run the agent's own sign-in command on ${machine}`;
  return `Signs in with its own login; ${action}`;
}

/**
 * The fork card copy for a harness, or `null` when the upstream card copy applies (Claude,
 * Codex, and the other native CLIs). `fallbackLabel` keeps the card's own headline for ACP agents.
 */
export function forkCredentialCopy({
  harness,
  kind,
  account,
  machine,
  loginCommand,
  fallbackLabel,
}: {
  harness: string;
  kind: HarnessRow["kind"];
  account: HarnessAccount | undefined;
  machine: string;
  loginCommand: string | null;
  fallbackLabel: string;
}): CredentialCopy | null {
  if (isCopilotAccountHarness(harness)) return copilotCredentialCopy(account, machine);
  if (kind === "acp") {
    return {
      label: fallbackLabel,
      description: acpSignInCopy(loginCommand, machine),
      details: [],
    };
  }
  return null;
}

/** The mode of one managed connection that serves Copilot, in words, for this machine. */
export function connectionModeCopy(
  connection: ManagedConnection,
  account: HarnessAccount | undefined,
  machine: string,
): string {
  if (!connection.passthrough_families.includes("copilot")) {
    return "Uses the connection's key. No GitHub sign-in needed on this machine.";
  }
  if (copilotProviders(account) === null) {
    return `Uses your own GitHub Copilot sign-in on this machine: not reported by ${machine}.`;
  }
  const found = passthroughSignedIn(account);
  return `Uses your own GitHub Copilot sign-in on this machine: ${found ? "found" : `not found on ${machine}`}.`;
}

/** Whether a managed connection serves the Copilot family (SDK and CLI alike). */
export function connectionServesCopilot(connection: ManagedConnection): boolean {
  return connection.harnesses.includes("copilot");
}

/** The one line an ACP agent's model-connection section shows: connections don't apply. */
export const ACP_MODEL_CONNECTIONS_NOTE =
  "Model connections don't apply: this agent uses its own sign-in.";
