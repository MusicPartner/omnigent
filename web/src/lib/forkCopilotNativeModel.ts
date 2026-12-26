/**
 * What a running GitHub Copilot terminal says about its model and effort picks: a model goes
 * with the next message, an effort is read when the terminal next starts.
 */
import { toast } from "sonner";
import type { NativeModelPickerKind } from "@/lib/composerCapabilities";
import { updateSession } from "@/lib/sessionsApi";

/** The effort menu's title in a running session. */
export function effortHeader(kind: NativeModelPickerKind | null): string {
  return kind === "copilot" ? "Effort (when the terminal next starts)" : "Effort";
}

/** Save session settings and, for GitHub Copilot, say when a new model or effort applies. */
export async function updateSessionWithNotice(...args: Parameters<typeof updateSession>) {
  const session = await updateSession(...args);
  const [, changes] = args;
  if (session.harness !== "copilot-native") return session;
  if (changes.modelOverride && session.modelOverride) {
    toast.info(
      `GitHub Copilot will be asked to use ${session.modelOverride} with your next message.`,
    );
  }
  if (changes.reasoningEffort) {
    toast.info(
      `GitHub Copilot will use ${changes.reasoningEffort} effort when its terminal next starts.`,
    );
  }
  return session;
}
