// A goal in a running GitHub Copilot chat, in each of its forms: the mode first, then the message.
import type * as IdentityModule from "@/lib/identity";
import { toast } from "sonner";
import { expect, it, vi } from "vitest";
import { startCopilotGoal } from "@/lib/forkCopilotCommandsGoal";
import { useChatStore } from "./chatStore";
import {
  defaultFetchHandler,
  fetchMock,
  mockResponse,
  seedSession,
  sessionLabels,
} from "./chatStore.testHarness";

vi.mock("@/lib/identity", async (importOriginal) => {
  const actual = await importOriginal<typeof IdentityModule>();
  return {
    ...actual,
    getCurrentAuthorId: vi.fn<() => string | null>(() => null),
    getCurrentUserId: vi.fn<() => string | null>(() => null),
    subscribeIdentity: vi.fn(actual.subscribeIdentity),
  };
});

const GOAL = "Keep working until this goal is met:\n\nAll tests pass";
const mode = () => useChatStore.getState().claudePermissionMode;

/** Opens a chat on `form`; `patch` answers each change of its mode. Returns the changes. */
async function open(
  id: string,
  form: string,
  execution: string,
  patch: () => ReturnType<typeof mockResponse> | undefined = () => undefined,
) {
  const labels = (running: string) => ({
    "omnigent.unattended_harness": form,
    "omnigent.copilot_permission_mode": "assisted",
    "omnigent.copilot_execution_mode": running,
  });
  seedSession(id);
  sessionLabels.set(id, labels(execution));
  const changes: unknown[] = [];
  fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== "PATCH") return defaultFetchHandler(input, init);
    changes.push(JSON.parse(init.body as string));
    const refused = patch();
    if (refused) return refused;
    sessionLabels.set(id, labels("autopilot"));
    return defaultFetchHandler(input, { method: "GET" });
  });
  await useChatStore.getState().switchTo(id);
  return changes;
}

it.each(["copilot", "acp:copilot-cli", "copilot-native"])(
  "changes %s to Autopilot and sends the goal once",
  async (form) => {
    const changes = await open("conv_goal", form, "agent");
    const send = vi.fn(() => expect(mode()).toBe("assisted+autopilot"));

    const [first, second] = await Promise.all([
      startCopilotGoal("All tests pass", send),
      startCopilotGoal("All tests pass", send),
    ]);

    expect([first, second]).toEqual([null, "The goal is being started."]);
    expect(changes).toEqual([{ permission_mode: "autopilot" }]);
    expect(send.mock.calls).toEqual([[GOAL]]);
  },
);

it("sends the goal at once where Autopilot is on", async () => {
  const changes = await open("conv_on", "copilot", "autopilot");
  const send = vi.fn();
  expect(await startCopilotGoal("All tests pass", send)).toBeNull();
  expect(changes).toEqual([]);
  expect(send.mock.calls).toEqual([[GOAL]]);
});

it("sends nothing and says why when the mode is refused", async () => {
  await open("conv_no", "copilot", "agent", () =>
    mockResponse({ error: { message: "GitHub Copilot is working." } }, { ok: false, status: 409 }),
  );
  const send = vi.fn();
  expect(await startCopilotGoal("All tests pass", send)).toBe("GitHub Copilot is working.");
  expect(mode()).toBe("assisted");
  expect(send).not.toHaveBeenCalled();
});

it("sends nothing into another chat that was opened meanwhile", async () => {
  await open("conv_left", "copilot", "agent", () => {
    useChatStore.setState({ conversationId: "conv_other" });
    return undefined;
  });
  const said = vi.spyOn(toast, "error").mockReturnValue(1);
  const send = vi.fn();
  expect(await startCopilotGoal("All tests pass", send)).toBeNull();
  expect(send).not.toHaveBeenCalled();
  expect(said).toHaveBeenCalledWith(expect.stringContaining("you left the chat"));
});
