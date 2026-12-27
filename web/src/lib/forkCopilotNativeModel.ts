/**
 * What a running GitHub Copilot terminal does with its model and effort picks: a model goes
 * with the next message, an effort is read when the terminal next starts.
 */
import { toast } from "sonner";
import { codexEffortLevelsForModel } from "@/lib/codexNativeModels";
import type { NativeModelPickerKind } from "@/lib/composerCapabilities";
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

/** The effort menu's title in a running session. */
export function effortHeader(kind: NativeModelPickerKind | null): string {
  return kind === "copilot" ? "Effort (when the terminal next starts)" : "Effort";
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
 * Save session settings.For GitHub Copilot, also say when a new model or effort applies, and
 * drop a saved effort that a newly picked model does not offer.
 */
export async function updateSession(...args: Parameters<typeof saveSession>) {
  const [sessionId, changes] = args;
  if (changes.modelOverride !== undefined) latestModelPick.set(sessionId, changes);
  const session = await saveSession(...args);
  if (session.harness !== HARNESS) return session;
  if (changes.modelOverride && session.modelOverride) {
    toast.info(
      `GitHub Copilot gets ${session.modelOverride} with your next message, or asks you to restart the session first.`,
    );
  }
  if (changes.reasoningEffort) {
    toast.info(
      session.terminalLaunchArgs?.some((arg) => OWN_EFFORT.test(arg))
        ? "This session was started with its own effort setting, which its terminal keeps using."
        : `GitHub Copilot will use ${changes.reasoningEffort} effort when its terminal next starts.`,
    );
  }
  if (latestModelPick.get(sessionId) === changes) {
    const isLatest = () => latestModelPick.get(sessionId) === changes;
    await clearUnofferedEffort(sessionId, session, isLatest).catch(() => {
      toast.error("The saved effort could not be cleared for this model.");
    });
  }
  return session;
}

async function clearUnofferedEffort(
  sessionId: string,
  session: Session,
  isLatestModelPick: () => boolean,
): Promise<void> {
  const effort = session.reasoningEffort;
  if (!effort) return;
  const options = await modelOptionsOf(session);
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
