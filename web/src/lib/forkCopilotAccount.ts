/**
 * Credential and model-connection copy for the Copilot and ACP harness pages (fork feature).
 *
 * A host reports the Copilot family as a `providers` account: one row per GitHub sign-in the
 * probe finds. An older host also sends rows for Copilot's own models; they are ignored.
 * Passthrough reads only a GitHub sign-in in apps.json or hosts.json, so only that row means
 * passthrough can use the machine's sign-in.
 */
import type { HarnessAccount, HarnessAccountProvider } from "@/hooks/useHosts";
import { harnessInventoryFamily } from "@/hooks/forkHarnessInventory";
import type { HarnessRow } from "@/lib/harnessRows";

/**
 * The Copilot family, which shares one account: the SDK, the terminal, the built-in ACP agent
 * and a person's own entry for the same program with other arguments.
 */
export function isCopilotAccountHarness(harness: string): boolean {
  return harnessInventoryFamily(harness) === "copilot";
}

const PASSTHROUGH_FILES = ["apps.json", "hosts.json"] as const;
const GITHUB_PREFIX = "github:";
const GITHUB_ACCOUNT_LABEL = "GitHub account ";
export const COPILOT_LOGIN_COMMAND = "copilot login";
// The host's mark, in `auth_type`, on the row its sessions sign in with.
const USED_BY_SESSIONS = "used by sessions";
// A token `omnigent setup` stored: sessions take it first.
const SETUP_TOKEN_ID = "github:setup-token";
// The sign-in of the GitHub CLI: sessions take it while Copilot has none of its own.
const GITHUB_CLI_ID = "github:gh-cli";
// The host's note on a marked row that sessions without a terminal don't take.
const NOT_WITHOUT_TERMINAL = "not without a terminal";
// The host's note on a marked token that GitHub lately refused.
const REFUSED = "refused by GitHub";

/** The GitHub sign-in a host reports, by whether passthrough can use it. */
export type GitHubSignIn =
  | { kind: "passthrough" }
  | { kind: "credential-store" }
  | { kind: "environment"; variable: string }
  | { kind: "none" };

/** One GitHub account of a machine, however many places hold its sign-in. */
export interface CopilotAccount {
  /** `null` where no source records it, as for a token. */
  login: string | null;
  token: "environment" | "setup" | null;
  /** The host's name for a sign-in without a login that is not from the environment. */
  title?: string;
  /** The host marked it as the one its sessions sign in with. */
  used: boolean;
  /** Passthrough's sign-in file holds it, so a connection that passes the login through sends it. */
  signInFile: boolean;
  /** GitHub refused this token, so no session of the machine can use its own account. */
  refused?: boolean;
  /** A connection sends another sign-in than this used one. */
  usedWithoutConnectionOnly?: boolean;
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

function isUsed(provider: HarnessAccountProvider): boolean {
  return provider.auth_type.split(", ").includes(USED_BY_SESSIONS);
}

function isRefused(provider: HarnessAccountProvider): boolean {
  return provider.auth_type.split(", ").includes(REFUSED);
}

/**
 * The rows as sessions of *harness* see them. The harness without a terminal may not take the
 * sign-in the host marked. An older host leaves a token from omnigent's settings unmarked: there
 * only the harness without a terminal takes it, in place of the marked one.
 */
function rowsFor(
  providers: readonly HarnessAccountProvider[],
  harness: string | undefined,
): HarnessAccountProvider[] {
  const setup = providers.find((provider) => provider.id === SETUP_TOKEN_ID);
  const older = setup !== undefined && !isUsed(setup);
  const listed = older ? providers.filter((provider) => provider !== setup) : [...providers];
  if (harness !== "copilot") return listed;
  const rows = listed.map((provider) => {
    const parts = provider.auth_type.split(", ");
    if (!older && !parts.includes(NOT_WITHOUT_TERMINAL)) return provider;
    const kept = parts.filter((part) => part !== USED_BY_SESSIONS && part !== REFUSED);
    return { ...provider, auth_type: kept.join(", ") };
  });
  if (!older) return rows;
  return [{ ...setup, auth_type: `${setup.auth_type}, ${USED_BY_SESSIONS}` }, ...rows];
}

/**
 * The provider rows of a `providers` account as *harness* uses them; `null` when the host
 * reports no such account.
 */
export function copilotProviders(
  account: HarnessAccount | undefined,
  harness?: string,
): HarnessAccountProvider[] | null {
  if (account?.kind !== "providers") return null;
  return rowsFor(account.providers ?? [], harness);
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

// The order for rows without the host's mark. An older host sends none and reads token variables
// from its own environment, which its sessions don't get by default, so the credential store
// comes first. The Copilot program does not read the sign-in file.
function signInOf(provider: HarnessAccountProvider) {
  const source = provider.id.slice(GITHUB_PREFIX.length);
  const signIn = {
    login: loginOf(provider.label),
    used: isUsed(provider),
    refused: isRefused(provider),
    token: null as CopilotAccount["token"],
    title: undefined as string | undefined,
    signInFile: false,
  };
  if (provider.id === SETUP_TOKEN_ID) {
    return { ...signIn, token: "setup" as const, title: provider.label, rank: 0 };
  }
  if (provider.id === GITHUB_CLI_ID) return { ...signIn, title: provider.label, rank: 2 };
  if (source.startsWith("credential-store:")) return { ...signIn, rank: 0 };
  if (source.startsWith("env:")) return { ...signIn, token: "environment" as const, rank: 1 };
  return { ...signIn, signInFile: true, rank: 2 };
}

/** The machine's GitHub accounts, each once; the first is the one the card names. */
export function copilotAccounts(providers: readonly HarnessAccountProvider[]): CopilotAccount[] {
  const signIns = providers
    .filter((provider) => provider.id.startsWith(GITHUB_PREFIX))
    .map(signInOf)
    .sort((a, b) => Number(b.used) - Number(a.used) || a.rank - b.rank);
  const accounts: CopilotAccount[] = [];
  // GitHub logins ignore case. Sign-ins without one that read the same are one row.
  const keyOf = ({ login, token, title }: Pick<CopilotAccount, "login" | "token" | "title">) =>
    login?.toLowerCase() ?? ` ${token ?? title}`;
  for (const { login, used, refused, token, title, signInFile } of signIns) {
    const key = keyOf({ login, token, title });
    const known = accounts.find((account) => keyOf(account) === key);
    if (known) known.signInFile ||= signInFile;
    else accounts.push({ login, token, title, used, signInFile, ...(refused && { refused }) });
  }
  // With a connection that passes the login through, sessions get the sign-in file's token.
  if (accounts.some((account) => account.signInFile)) {
    for (const account of accounts) {
      account.usedWithoutConnectionOnly = account.used && !account.signInFile;
    }
  }
  // A sign-in file without a login is not one more account beside the others.
  const identified = accounts.filter(({ login, token, title }) => login ?? token ?? title);
  return identified.length > 0 ? identified : accounts;
}

/** The account's name on its own, e.g. "octocat". */
function accountName({ login, title, token }: CopilotAccount): string {
  const unnamed = token === "environment" ? "GitHub token from the environment" : "GitHub account";
  return login ?? title ?? unnamed;
}

/** The account that *harness* signs in with; `null` when the host reports none, or a token. */
export function usedCopilotAccount(
  account: HarnessAccount | undefined,
  harness: string,
): string | null {
  const [used] = copilotAccounts(copilotProviders(account, harness) ?? []);
  return used && used.token === null ? accountName(used) : null;
}

/** *account* as a finished sign-in names it: for Copilot, the login that *harness* signs in with. */
export function signedInAccount(
  account: HarnessAccount | undefined,
  harness: string,
): Pick<HarnessAccount, "email" | "plan"> | undefined {
  if (!isCopilotAccountHarness(harness)) return account;
  return { email: usedCopilotAccount(account, harness) ?? undefined };
}

/** What a sign-in is, for a person who wants to remove it: a token by where it comes from. */
function sourceName(account: CopilotAccount, providers: readonly HarnessAccountProvider[]): string {
  if (account.token !== "environment") return accountName(account);
  const envPrefix = `${GITHUB_PREFIX}env:`;
  const variable = providers.find(({ id }) => id.startsWith(envPrefix))?.id.slice(envPrefix.length);
  return `${variable} environment variable`;
}

/** The token that goes before Copilot's own login for *harness*; `null` when none does. */
export function copilotTokenBeforeLogin(
  account: HarnessAccount | undefined,
  harness: string,
): string | null {
  const providers = copilotProviders(account, harness) ?? [];
  const [used] = copilotAccounts(providers);
  return used?.token ? sourceName(used, providers) : null;
}

/** The sign-ins that a sign-out of the one *harness* uses leaves; `null` for none. */
export function copilotOtherSignIns(
  account: HarnessAccount | undefined,
  harness: string,
): string | null {
  const providers = copilotProviders(account, harness) ?? [];
  const others = copilotAccounts(providers).slice(1);
  return others.map((other) => sourceName(other, providers)).join(", ") || null;
}

/**
 * Whether Copilot has no sign-in of its own and no token, or a token that GitHub refused. The
 * Copilot program does not read the sign-in file, so an account in it cannot be signed out.
 */
export function copilotNeedsSignIn(account: HarnessAccount | undefined, harness: string): boolean {
  const providers = copilotProviders(account, harness);
  if (providers === null) return false;
  const [used] = copilotAccounts(providers);
  if (!used || used.refused) return true;
  const own = `${GITHUB_PREFIX}credential-store:`;
  return used.token === null && !providers.some(({ id }) => id.startsWith(own));
}

/** One account in the list of all of them, e.g. "octocat · in use". */
export function copilotAccountText(account: CopilotAccount): string {
  const name = accountName(account);
  if (!account.used) return name;
  const refused = account.refused ? " · refused by GitHub" : "";
  return account.usedWithoutConnectionOnly
    ? `${name} · in use without a model connection${refused}`
    : `${name} · in use${refused}`;
}

// The grid card's status line is one short label; a long login is cut to keep the title on one line.
const CARD_LOGIN_MAX = 32;

/**
 * The card's account line in parts: the account it names and all accounts. A token is named by
 * its kind; the list names its variable or how it is stored. `undefined` when the machine has no sign-in: the status line says so.
 */
export function copilotAccountLine(providers: readonly HarnessAccountProvider[]) {
  const accounts = copilotAccounts(providers);
  if (accounts.length === 0) return undefined;
  const [named] = accounts;
  let head = named.login ? `GitHub account ${shortLogin(named.login)}` : "GitHub account";
  if (named.token === "environment") head = "GitHub token from the environment";
  if (named.title) head = named.title;
  return { head, accounts };
}

/** The account line as plain text, with "+N more" for the other accounts. */
export function copilotCardLabel(
  providers: readonly HarnessAccountProvider[],
  harness?: string,
): string | undefined {
  const line = copilotAccountLine(rowsFor(providers, harness));
  if (!line) return undefined;
  const more = line.accounts.length > 1 ? ` +${line.accounts.length - 1} more` : "";
  return `${line.head}${more}`;
}

function shortLogin(login: string): string {
  return login.length <= CARD_LOGIN_MAX ? login : `${login.slice(0, CARD_LOGIN_MAX - 3)}...`;
}

/** Whether Copilot's own login decides the account, and else what goes before it. */
export interface CopilotSwitch {
  /** A token goes before the login: the button is there, but disabled. */
  blocked: boolean;
  /** What decides instead of the login; left out where the card already says it. */
  reason?: string;
  /** The token is the one Omnigent stored, so a new one can take its place. */
  replaceable?: boolean;
}

/**
 * What "Switch account" can do for *harness*; `null` when no account is signed in.
 *
 * @param connection The model connection, if any, whose sessions use the person's own sign-in.
 */
export function copilotSwitch(
  account: HarnessAccount | undefined,
  harness: string,
  connection?: string,
): CopilotSwitch | null {
  const providers = copilotProviders(account, harness) ?? [];
  const [used] = copilotAccounts(providers);
  if (!used) return null;
  if (used.token === null) {
    if (connection === undefined) return { blocked: false };
    return {
      blocked: false,
      reason: `Sessions on the model connection ${connection} use the sign-in in ${PASSTHROUGH_FILES.join(" or ")}, which \`${COPILOT_LOGIN_COMMAND}\` doesn't change.`,
    };
  }
  if (used.refused) return { blocked: true };
  return {
    blocked: true,
    reason: `The ${sourceName(used, providers)} goes before Copilot's own login. To switch accounts, remove it first.`,
    ...(used.token === "setup" && { replaceable: true }),
  };
}

function accountSignInStatus(
  account: HarnessAccount | undefined,
  harness: string | undefined,
): SignInStatus | null {
  const providers = copilotProviders(account, harness);
  if (providers === null) return { text: "Sign-in not reported", tone: "neutral" };
  if (providers.some(isRefused)) return { text: "GitHub refused the token", tone: "warning" };
  return null;
}

/** A Copilot harness's status when its host reports no accounts, or a refused token. */
export function copilotSignInStatus(
  harness: string,
  account: HarnessAccount | undefined,
): SignInStatus | null {
  return isCopilotAccountHarness(harness) ? accountSignInStatus(account, harness) : null;
}

// Several accounts are listed below the sentence, which then names none of them.
function signInSentence(accounts: readonly CopilotAccount[]): string {
  if (accounts.length > 1) return "Signed in to GitHub:";
  const [{ login, token, title }] = accounts;
  if (login) return `Signed in to GitHub as ${login}.`;
  if (token === "environment") return "Signed in to GitHub with a token from the environment.";
  if (token) return "Signed in to GitHub with a token.";
  return title ? "Signed in to GitHub with the GitHub CLI." : "Signed in to GitHub.";
}

// The page puts the command behind the sentence, then "on" and the machine.
function signInCopy(
  accounts: readonly CopilotAccount[],
): Pick<CredentialCopy, "description" | "command"> {
  if (accounts.length === 0) {
    return {
      description:
        "Sign-in is only needed for Copilot's GitHub models and connections that use your own sign-in. To sign in, run",
      command: COPILOT_LOGIN_COMMAND,
    };
  }
  if (accounts.some((account) => account.refused)) {
    return {
      description:
        "GitHub refused the token stored in Omnigent's settings, which goes before Copilot's own login. To replace or remove it, open GitHub Copilot (SDK) in",
      command: "omnigent setup",
    };
  }
  return { description: signInSentence(accounts) };
}

/**
 * The Copilot card: the GitHub sign-in in words, and every account when there are several. A
 * machine with no sign-in, or an older host that reports no `providers` account, says so instead
 * of "Configured".
 */
export function copilotCredentialCopy(
  account: HarnessAccount | undefined,
  machine: string,
  harness?: string,
): CredentialCopy {
  const label = "GitHub sign-in";
  const status = accountSignInStatus(account, harness) ?? undefined;
  const providers = copilotProviders(account, harness);
  if (providers === null) {
    return {
      label,
      description: `Not reported by ${machine}. Update Omnigent on ${machine} to see its GitHub sign-in.`,
      details: [],
      status,
    };
  }
  const accounts = copilotAccounts(providers);
  return {
    label,
    ...signInCopy(accounts),
    details: accounts.length > 1 ? accounts.map(copilotAccountText) : [],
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
    return copilotCredentialCopy(account, machine, harness);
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
  return `Passthrough can't use the GitHub sign-in on ${machine}, because it's stored in ${source}. Under Settings > Model connections, take Copilot out of "Use a passthrough key for" and add an inference API key.`;
}
