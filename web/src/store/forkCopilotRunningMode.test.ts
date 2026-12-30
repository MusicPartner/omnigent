// The mode of a running GitHub Copilot chat, in each of its forms: opened, picked and refused.
import type * as IdentityModule from "@/lib/identity";
import { expect, it, vi } from "vitest";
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

const ID = "conv_copilot";
const mode = () => useChatStore.getState().claudePermissionMode;

function labels(form: string, permission: string, execution = "agent") {
  return {
    "omnigent.unattended_harness": form,
    "omnigent.copilot_permission_mode": permission,
    "omnigent.copilot_execution_mode": execution,
  };
}

it.each(["copilot", "acp:copilot-cli", "copilot-native"])(
  "changes the mode of %s and keeps the old one when it is refused",
  async (form) => {
    seedSession(ID);
    sessionLabels.set(ID, labels(form, "assisted"));
    let refuse = false;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method !== "PATCH") return defaultFetchHandler(input, init);
      if (refuse)
        return mockResponse(
          { error: { message: "GitHub Copilot is working." } },
          { ok: false, status: 409 },
        );
      sessionLabels.set(ID, labels(form, "manual", "plan"));
      return defaultFetchHandler(input, { method: "GET" });
    });

    await useChatStore.getState().switchTo(ID);
    expect(mode()).toBe("assisted");

    await useChatStore.getState().setClaudePermissionMode("plan");
    expect(mode()).toBe("plan");
    const sent = fetchMock.mock.calls.find(([, init]) => init?.method === "PATCH");
    expect(JSON.parse(sent![1]!.body as string)).toEqual({ permission_mode: "plan" });

    refuse = true;
    await expect(useChatStore.getState().setClaudePermissionMode("manual")).rejects.toThrow(
      "GitHub Copilot is working.",
    );
    expect(mode()).toBe("plan");
  },
);
