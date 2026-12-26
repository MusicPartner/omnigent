/**
 * Credential and model-connection copy for the Copilot and ACP harness pages (fork feature).
 *
 * A host reports the Copilot family as a `providers` account: one row per GitHub sign-in the
 * probe finds and one per Copilot BYOK provider. Passthrough reads only a GitHub sign-in in
 * apps.json or hosts.json, so only that row means passthrough can use the machine's sign-in.
 */
import type { HarnessAccount, HarnessAccountProvider } from "@/hooks/useHosts";
import { builtinHarness, type HarnessRow } from "@/lib/harnessRows";

/** The harnesses whose account is the Copilot family's: the Copilot SDK and the Copilot CLI. */
export function isCopilotAccountHarness(harness: string): boolean {
  return harness === "copilot" || builtinHarness(harness) === "acp:copilot-cli";
}

const PASSTHROUGH_FILES = ["apps.json", "hosts.json"] as const;
const GITHUB_PREFIX = "github:";
const GITHUB_ACCOUNT_LABEL = "GitHub account ";
export const COPILOT_LOGIN_COMMAND = "copilot login";
const AUTH_TYPE_TEXT: Readonly<Record<string, string>> = {
  no_key: "does not require an API key",
  api_key: "API key set",
  environment: "set in the environment",
};

/** The GitHub sign-in a host reports, by whether passthrough can use it. */
export type GitHubSignIn =
  | { kind: "passthrough"; file: string; login: string | null }
  | { kind: "credential-store"; login: string | null }
  | { kind: "environment"; variable: string }
  | { kind: "none" };

/** A status shown in place of "Configured". */
export interface SignInStatus {
  text: string;
  tone: "warning" | "neutral";
}

/** The card copy for a Copilot or ACP harness: headline, sentence, and extra plain lines. */
export interface CredentialCopy {
  label: string;
  description: string;
  command?: string;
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
  const envPrefix = `${GITHUB_PREFIX}env:`;
  const environment = providers.find((provider) => provider.id.startsWith(envPrefix));
  if (environment) {
    return { kind: "environment", variable: environment.id.slice(envPrefix.length) };
  }
  return { kind: "none" };
}

// The grid card's status line is one short label; a long login is cut to keep the title on one line.
const CARD_LOGIN_MAX = 32;

/**
 * The Harnesses card's value for a Copilot harness with a GitHub sign-in: the one passthrough can
 * use first, the count of other distinct logins, and the number of models. An
 * environment token is named by its kind; the detail page names its variable.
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
    ? `${head} (${ownModels} ${ownModels === 1 ? "model" : "models"} of its own)`
    : head;
}

function shortLogin(login: string): string {
  return login.length <= CARD_LOGIN_MAX ? login : `${login.slice(0, CARD_LOGIN_MAX - 3)}...`;
}

/** Copilot's own models for the non-GitHub rows, or `null` when there are none. */
export function copilotOwnModels(providers: readonly HarnessAccountProvider[]): string | null {
  const rows = providers.filter((provider) => !provider.id.startsWith(GITHUB_PREFIX));
  if (rows.length === 0) return null;
  const items = rows.map((provider) => {
    const suffix = AUTH_TYPE_TEXT[provider.auth_type];
    return suffix ? `${provider.label} (${suffix})` : provider.label;
  });
  return `Copilot has ${rows.length} ${rows.length === 1 ? "model" : "models"} of its own: ${items.join(", ")}.`;
}

function accountSignInStatus(account: HarnessAccount | undefined): SignInStatus | null {
  const providers = copilotProviders(account);
  if (providers === null) return { text: "Sign-in not reported", tone: "neutral" };
  return githubSignIn(providers).kind === "none"
    ? { text: "Not signed in to GitHub", tone: "neutral" }
    : null;
}

/** A Copilot harness's status when its machine has no GitHub sign-in to report; `null` otherwise. */
export function copilotSignInStatus(
  harness: string,
  account: HarnessAccount | undefined,
): SignInStatus | null {
  return isCopilotAccountHarness(harness) ? accountSignInStatus(account) : null;
}

function signInSentence(sign: Exclude<GitHubSignIn, { kind: "none" }>): string {
  switch (sign.kind) {
    case "passthrough":
      return `Signed in to GitHub${sign.login ? ` as ${sign.login}` : ""} (${sign.file}).`;
    case "credential-store":
      return `Signed in to GitHub${sign.login ? ` as ${sign.login}` : ""} (credential store).`;
    case "environment":
      return `Signed in to GitHub through ${sign.variable}.`;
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
        ? "Not signed in to GitHub. Sign-in is only needed for Copilot's GitHub models and connections that use your own sign-in. To sign in, run"
        : signInSentence(sign),
    ...(sign.kind === "none" ? { command: COPILOT_LOGIN_COMMAND } : {}),
    details: ownModels === null ? [] : [ownModels],
    status,
  };
}

/** What an ACP agent's card says while the agent is not installed on the machine. */
export function acpNotInstalledCopy(agent: string, machine: string): string {
  return `Uses its own sign-in. Install ${agent} first, then run its sign-in command on ${machine}.`;
}

/**
 * The fork card copy for a harness, or `null` when the upstream card copy applies (Claude,
 * Codex, and the other native CLIs).
 */
export function forkCredentialCopy({
  harness,
  name,
  kind,
  installed,
  account,
  machine,
  loginCommand,
  needsAuth,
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
  needsAuth: boolean;
}): CredentialCopy | null {
  if (isCopilotAccountHarness(harness)) {
    return copilotCredentialCopy(account, machine);
  }
  if (kind !== "acp") return null;
  if (!installed) {
    return { label: "Sign-in", description: acpNotInstalledCopy(name, machine), details: [] };
  }
  return {
    label: needsAuth ? "Not signed in" : "Uses its own sign-in",
    description: loginCommand
      ? needsAuth
        ? "To sign in, run"
        : "To switch accounts, run"
      : `Run the agent's sign-in command on ${machine} to ${needsAuth ? "sign in" : "switch accounts"}.`,
    ...(loginCommand ? { command: loginCommand } : {}),
    details: [],
  };
}

/** Warn when Copilot passthrough cannot read a sign-in the host found. */
export function connectionModeCopy(
  account: HarnessAccount | undefined,
  machine: string,
): string | null {
  const providers = copilotProviders(account);
  if (providers === null) return null;
  const sign = githubSignIn(providers);
  if (sign.kind !== "credential-store" && sign.kind !== "environment") return null;
  const source =
    sign.kind === "credential-store"
      ? "the credential store"
      : `the ${sign.variable} environment variable`;
  return `This connection can't use the GitHub Copilot sign-in on ${machine}: it's stored in ${source}. It only reads Copilot's apps.json or hosts.json. Use an inference API key if you want to keep this sign-in.`;
}
