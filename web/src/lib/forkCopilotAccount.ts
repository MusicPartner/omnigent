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

/** A status shown in place of "Configured": `warning` when the machine has no sign-in, else `neutral`. */
export interface SignInStatus {
  text: string;
  tone: "warning" | "neutral";
}

/** The card copy for a Copilot or ACP harness: headline, sentence, and extra plain lines. */
export interface CredentialCopy {
  label: string;
  description: string;
  details: string[];
  /** Replaces the green "Configured" beside the card, when the machine has no usable sign-in. */
  status?: SignInStatus;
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
 * The Harnesses card's value for a Copilot harness with a GitHub sign-in: the one passthrough can
 * use first, the count of other distinct logins, and how many models Copilot has of its own. An
 * environment token is named by its kind, never its variable; the models stay on the detail page.
 * `undefined` when the machine has no sign-in: the status line says so.
 */
export function copilotCardLabel(providers: readonly HarnessAccountProvider[]): string | undefined {
  const signIns = providers.filter((provider) => provider.id.startsWith(GITHUB_PREFIX));
  if (signIns.length === 0) return undefined;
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
  let head = primaryLogin ? `GitHub account ${shortLogin(primaryLogin)}` : "GitHub account";
  if (primary.id.startsWith(`${GITHUB_PREFIX}env:`)) head = "GitHub token from the environment";
  if (others.size > 0) head += ` +${others.size} more`;
  const ownModels = providers.length - signIns.length;
  return ownModels > 0
    ? `${head} · ${ownModels} own ${ownModels === 1 ? "model" : "models"}`
    : head;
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

/**
 * The note for a machine whose GitHub sign-in passthrough cannot use. The Model connections
 * section shows it when a passthrough connection serves Copilot, the only case it matters.
 */
export function passthroughCredentialNote(account: HarnessAccount | undefined): string | null {
  const providers = copilotProviders(account);
  const kind = providers === null ? "none" : githubSignIn(providers).kind;
  if (kind !== "credential-store" && kind !== "environment") return null;
  return "Passthrough model connections can't use this sign-in. They read only Copilot's apps.json or hosts.json.";
}

function accountSignInStatus(account: HarnessAccount | undefined): SignInStatus | null {
  const providers = copilotProviders(account);
  if (providers === null) return { text: "Not reported", tone: "neutral" };
  return githubSignIn(providers).kind === "none"
    ? { text: "Not signed in to GitHub", tone: "warning" }
    : null;
}

/** A Copilot harness's status when its machine has no GitHub sign-in to report; `null` otherwise. */
export function copilotSignInStatus(
  harness: string,
  account: HarnessAccount | undefined,
): SignInStatus | null {
  return isCopilotAccountHarness(harness) ? accountSignInStatus(account) : null;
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
 * The Copilot card: the GitHub sign-in in words, and Copilot's own models. A machine with no
 * sign-in, or an older host that reports no `providers` account, says so instead of "Configured".
 */
export function copilotCredentialCopy(
  account: HarnessAccount | undefined,
  machine: string,
): CredentialCopy {
  const label = "GitHub sign-in";
  const status = accountSignInStatus(account) ?? undefined;
  const providers = copilotProviders(account);
  if (providers === null) {
    return {
      label,
      description: `Not reported by ${machine}. Update Omnigent on ${machine} to see its GitHub sign-in.`,
      details: [],
      status,
    };
  }
  const sign = githubSignIn(providers);
  const ownModels = copilotOwnModels(providers);
  return {
    label,
    description:
      sign.kind === "none"
        ? `Sign in to GitHub Copilot on ${machine}, or use a model connection that has its own key.`
        : signInSentence(sign),
    details: ownModels === null ? [] : [ownModels],
    status,
  };
}

/** An ACP agent's sign-in sentence: its catalog login command, or a generic run instruction. */
export function acpSignInCopy(loginCommand: string | null, machine: string): string {
  const action = loginCommand ? `Run ${loginCommand}` : "Run the agent's sign-in command";
  return `Uses its own sign-in. ${action} on ${machine}.`;
}

/** What an ACP agent's card says while the agent is not installed on the machine. */
export function acpNotInstalledCopy(agent: string, machine: string): string {
  return `Uses its own sign-in. Install ${agent} first, then run its sign-in command on ${machine}.`;
}

/**
 * The fork card copy for a harness, or `null` when the upstream card copy applies (Claude,
 * Codex, and the other native CLIs). `fallbackLabel` keeps the card's own headline for ACP agents.
 */
export function forkCredentialCopy({
  harness,
  name,
  kind,
  installed,
  account,
  machine,
  loginCommand,
  fallbackLabel,
}: {
  harness: string;
  /** The agent's display name. */
  name: string;
  kind: HarnessRow["kind"];
  /** False while the agent's command is missing or unconfigured on the machine. */
  installed: boolean;
  account: HarnessAccount | undefined;
  machine: string;
  loginCommand: string | null;
  fallbackLabel: string;
}): CredentialCopy | null {
  if (isCopilotAccountHarness(harness)) return copilotCredentialCopy(account, machine);
  if (kind !== "acp") return null;
  return installed
    ? { label: fallbackLabel, description: acpSignInCopy(loginCommand, machine), details: [] }
    : { label: "Sign-in", description: acpNotInstalledCopy(name, machine), details: [] };
}

/** One managed connection that serves Copilot, as a line for this machine; `warning` if it can't work here. */
export function connectionModeCopy(
  connection: ManagedConnection,
  account: HarnessAccount | undefined,
  machine: string,
): { text: string; warning: boolean } {
  if (!connection.passthrough_families.includes("copilot")) {
    return {
      text: "Uses the connection's key. No GitHub sign-in needed on this machine.",
      warning: false,
    };
  }
  const needs = `Needs your own GitHub Copilot sign-in on ${machine}.`;
  if (copilotProviders(account) === null) {
    return { text: `${needs} This machine does not report its sign-in.`, warning: true };
  }
  if (!passthroughSignedIn(account)) {
    return { text: `${needs} No sign-in this connection can use was found.`, warning: true };
  }
  return { text: `Uses your own GitHub Copilot sign-in on ${machine}.`, warning: false };
}

/** Whether a managed connection serves the Copilot family (SDK and CLI alike). */
export function connectionServesCopilot(connection: ManagedConnection): boolean {
  return connection.harnesses.includes("copilot");
}

/** The one line an ACP agent's model-connection section shows: connections don't apply. */
export const ACP_MODEL_CONNECTIONS_NOTE =
  "Model connections don't apply: this agent uses its own sign-in.";
