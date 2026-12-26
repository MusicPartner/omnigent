/**
 * Credential and model-connection copy for the Copilot and ACP harness pages (fork feature).
 *
 * A host reports the Copilot family as a `providers` account: one row per GitHub sign-in the
 * probe finds and one per Copilot BYOK provider. Passthrough reads only a GitHub sign-in in
 * apps.json or hosts.json, so only that row means passthrough can use the machine's sign-in.
 */
import type { HarnessAccount, HarnessAccountProvider } from "@/hooks/useHosts";
import { builtinHarness, type HarnessRow } from "@/lib/harnessRows";

const COPILOT_HARNESSES: ReadonlySet<string> = new Set([
  "copilot",
  "copilot-native",
  "acp:copilot-cli",
]);

/**
 * The Copilot family, which shares one account: the SDK, the terminal, the built-in ACP agent
 * and a person's own entry for the same program with other arguments.
 */
export function isCopilotAccountHarness(harness: string): boolean {
  return COPILOT_HARNESSES.has(builtinHarness(harness));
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
  | { kind: "passthrough" }
  | { kind: "credential-store" }
  | { kind: "environment"; variable: string }
  | { kind: "none" };

/** One GitHub account of a machine, however many places hold its sign-in. */
export interface CopilotAccount {
  /** `null` where no source records it, as for an environment token. */
  login: string | null;
  environment: boolean;
  /** Where its sign-ins are, the one the Copilot program reads first. */
  sources: string[];
}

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
  const ids = providers.map((provider) => provider.id);
  if (PASSTHROUGH_FILES.some((file) => ids.includes(`${GITHUB_PREFIX}${file}`))) {
    return { kind: "passthrough" };
  }
  if (ids.some((id) => id.startsWith(`${GITHUB_PREFIX}credential-store:`))) {
    return { kind: "credential-store" };
  }
  const envPrefix = `${GITHUB_PREFIX}env:`;
  const environment = ids.find((id) => id.startsWith(envPrefix));
  if (environment) {
    return { kind: "environment", variable: environment.slice(envPrefix.length) };
  }
  return { kind: "none" };
}

// The Copilot program takes a token variable first, then its own `copilot login` entry in the
// credential store (the host lists the last used one first). It does not read the sign-in file.
function sourceOf(id: string): { rank: number; text: string } {
  const source = id.slice(GITHUB_PREFIX.length);
  if (source.startsWith("env:")) {
    return { rank: 0, text: `environment variable ${source.slice("env:".length)}` };
  }
  if (source.startsWith("credential-store:")) return { rank: 1, text: "credential store" };
  return { rank: 2, text: `Copilot's sign-in file ${source}` };
}

/** The machine's GitHub accounts, each once; the first is the one Copilot signs in with. */
export function copilotAccounts(providers: readonly HarnessAccountProvider[]): CopilotAccount[] {
  const signIns = providers
    .filter((provider) => provider.id.startsWith(GITHUB_PREFIX))
    .map((provider) => ({ login: loginOf(provider.label), ...sourceOf(provider.id) }))
    .sort((a, b) => a.rank - b.rank);
  const accounts: CopilotAccount[] = [];
  for (const { login, rank, text } of signIns) {
    const known = login === null ? undefined : accounts.find((account) => account.login === login);
    if (known) known.sources.push(text);
    else accounts.push({ login, environment: rank === 0, sources: [text] });
  }
  return accounts;
}

/** One account in the list of all of them, e.g. "octocat · credential store · used". */
export function copilotAccountText(account: CopilotAccount, used: boolean): string {
  const name = account.login ?? (account.environment ? "GitHub token" : "GitHub account");
  return `${name} · ${account.sources.join(", ")}${used ? " · used" : ""}`;
}

// The grid card's status line is one short label; a long login is cut to keep the title on one line.
const CARD_LOGIN_MAX = 32;

/**
 * The card's account line in parts: the account Copilot signs in with, all accounts, and the
 * number of models of its own. An environment token is named by its kind; the list names its
 * variable. `undefined` when the machine has no sign-in: the status line says so.
 */
export function copilotAccountLine(providers: readonly HarnessAccountProvider[]) {
  const accounts = copilotAccounts(providers);
  if (accounts.length === 0) return undefined;
  const [used] = accounts;
  let head = used.login ? `GitHub account ${shortLogin(used.login)}` : "GitHub account";
  if (used.environment) head = "GitHub token from the environment";
  const count = providers.filter((provider) => !provider.id.startsWith(GITHUB_PREFIX)).length;
  const models = count > 0 ? ` (${count} ${count === 1 ? "model" : "models"} of its own)` : "";
  return { head, accounts, models };
}

/** The account line as plain text, with "+N more" for the other accounts. */
export function copilotCardLabel(providers: readonly HarnessAccountProvider[]): string | undefined {
  const line = copilotAccountLine(providers);
  if (!line) return undefined;
  const more = line.accounts.length > 1 ? ` +${line.accounts.length - 1} more` : "";
  return `${line.head}${more}${line.models}`;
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

function signInSentence({ login, sources }: CopilotAccount): string {
  return `Signed in to GitHub${login ? ` as ${login}` : ""} (${sources.join(", ")}).`;
}

/**
 * The Copilot card: the GitHub sign-in in words, every account when there are several, and
 * Copilot's own models. A machine with no sign-in, or an older host that reports no `providers`
 * account, says so instead of "Configured".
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
  const accounts = copilotAccounts(providers);
  const signedIn = accounts.length > 0;
  const others =
    accounts.length > 1 ? accounts.map((item, index) => copilotAccountText(item, index === 0)) : [];
  const ownModels = copilotOwnModels(providers);
  return {
    label,
    description: signedIn
      ? signInSentence(accounts[0])
      : "Not signed in to GitHub. Sign-in is only needed for Copilot's GitHub models and connections that use your own sign-in. To sign in, run",
    ...(signedIn ? {} : { command: COPILOT_LOGIN_COMMAND }),
    details: ownModels === null ? others : [...others, ownModels],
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
