/**
 * What a running GitHub Copilot terminal does with its model and effort picks: a model goes
 * with the next message, or on a connection with the next start, as an effort always does.
 */
import { createElement, type ReactNode } from "react";
import { toast } from "sonner";
import { codexEffortLevelsForModel, findNativeModelOption } from "@/lib/codexNativeModels";
import type { NativeModelPickerKind } from "@/lib/composerCapabilities";
import { formatStatusEffortLabel } from "@/lib/composerModelLabel";
import { authenticatedFetch } from "@/lib/identity";
import { nativeCodingAgentForHarness as upstreamAgentForHarness } from "@/lib/nativeCodingAgents";
import { updateSession as saveSession } from "@/lib/sessionsApi";
import type { NativeModelOption, Session } from "@/lib/types";
import { conversationRegistry } from "@/store/conversationRegistry";

const HARNESS = "copilot-native";
const OWN_EFFORT = /^--(?:reasoning-)?effort(?:=|$)/;

// The latest model pick of each session: an earlier pick's save must not act after it.
const latestModelPick = new Map<string, object>();

/**
 * The native agent of *harness*, or undefined for GitHub Copilot: it declares an effort family,
 * so saving its effort waits for the harness catalog. Other native harnesses never do.
 */
export function nativeCodingAgentForHarness(harness: string | null | undefined) {
  return harness === HARNESS ? undefined : upstreamAgentForHarness(harness);
}

/** The picker's model and effort page on a phone, where the menu's usual cap hid the efforts. */
export const PHONE_PAGE_CLASS =
  "max-h-[min(70vh,var(--radix-dropdown-menu-content-available-height))]";

/** The line under the effort menu's title in a running session. */
export function effortNote(kind: NativeModelPickerKind | null): ReactNode {
  return kind === "copilot"
    ? createElement(
        "div",
        { className: "px-2 pb-1 text-xs whitespace-normal text-muted-foreground" },
        "Applies after you restart the session",
      )
    : undefined;
}

/** A Copilot chip names the model that answered, and the pick until one has. */
export function copilotShownModel(
  kind: NativeModelPickerKind | null,
  requested: string | null,
  reported: string | null,
): string | null {
  return kind === "copilot" ? reported || requested : null;
}

/**
 * Save session settings. For GitHub Copilot, also say when a new model or effort applies, and
 * drop a saved effort that a newly picked model does not offer.
 */
export async function updateSession(...args: Parameters<typeof saveSession>) {
  const [sessionId, changes] = args;
  if (changes.modelOverride !== undefined) latestModelPick.set(sessionId, changes);
  const session = await saveSession(...args);
  if (session.harness !== HARNESS) return session;
  if (changes.reasoningEffort) {
    const level = formatStatusEffortLabel(changes.reasoningEffort);
    toast.info(
      session.terminalLaunchArgs?.some((arg) => OWN_EFFORT.test(arg))
        ? "This session keeps the effort it was started with."
        : `GitHub Copilot uses ${level} effort after you restart the session.`,
    );
  }
  const isLatest = () => latestModelPick.get(sessionId) === changes;
  if (!isLatest()) return session;
  let lookup: Promise<readonly NativeModelOption[]> | undefined;
  const models = () => (lookup ??= modelOptionsOf(session));
  const model = changes.modelOverride ? session.modelOverride : undefined;
  if (model) {
    // Not awaited: the host's list names the model, and the save need not wait for it.
    void models()
      .catch(() => [])
      .then((options) => {
        if (isLatest()) sayWhenModelApplies(session, model, options);
      });
  }
  await clearUnofferedEffort(sessionId, session, models, isLatest).catch(() => {
    toast.error("The saved effort could not be cleared for this model.");
  });
  return session;
}

function sayWhenModelApplies(
  session: Session,
  model: string,
  options: readonly NativeModelOption[],
): void {
  const name = findNativeModelOption(options, model)?.displayName ?? model;
  // On a connection the terminal has no `/model`.
  const connection =
    session.labels?.["omnigent.project_connection"]?.startsWith("copilot") &&
    session.labels["omnigent.managed_connection"];
  const when = connection ? "after you restart the session" : "from your next message";
  toast.info(`GitHub Copilot uses ${name} ${when}.`);
}

async function clearUnofferedEffort(
  sessionId: string,
  session: Session,
  models: () => Promise<readonly NativeModelOption[]>,
  isLatestModelPick: () => boolean,
): Promise<void> {
  const effort = session.reasoningEffort;
  if (!effort) return;
  const options = await models();
  if (options.length === 0) return;
  if (codexEffortLevelsForModel(options, session.modelOverride).includes(effort)) return;
  // The lookup takes time: a newer model or effort pick decides instead.
  const conversation = conversationRegistry.peek(sessionId);
  if (!isLatestModelPick()) return;
  if (conversation && conversation.getState().sessionReasoningEffort !== effort) return;
  await saveSession(sessionId, { reasoningEffort: null });
  // No event reports this save, so write it to the conversation; keep a newer pick.
  conversationRegistry
    .peek(sessionId)
    ?.setState((state) =>
      state.sessionReasoningEffort === effort ? { sessionReasoningEffort: null } : {},
    );
}

/** The session's own model list, else the one its host offers before a terminal starts. */
async function modelOptionsOf(session: Session): Promise<readonly NativeModelOption[]> {
  const own = session.codexModelOptions ?? [];
  if (own.length > 0 || session.inferenceConfigured || !session.hostId) return own;
  const response = await authenticatedFetch(
    `/v1/hosts/${encodeURIComponent(session.hostId)}/harnesses/${HARNESS}/model-options`,
  );
  if (!response.ok) return [];
  return ((await response.json()) as { models?: NativeModelOption[] }).models ?? [];
}
