// Fork-only coverage: the first send waits for the live-tail stream-ready event.
import type * as IdentityModule from "@/lib/identity";
import { describe, expect, it, vi } from "vitest";
import { useChatStore } from "./chatStore";
import {
  defaultFetchHandler,
  fetchMock,
  mockResponse,
  pushableStream,
  seedSession,
  sse,
  tick,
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

describe("chatStore — fork stream-ready handshake", () => {
  it("waits for the stream-ready event before posting an image-only first turn", async () => {
    seedSession("conv_ready");
    const stream = pushableStream({ ready: false });
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.split("?")[0]!.endsWith("/v1/sessions/conv_ready/stream")) {
        return mockResponse(null, { bodyStream: stream.stream });
      }
      if (url.endsWith("/v1/sessions/conv_ready/resources/files")) {
        return mockResponse({
          id: "file_ready_image",
          name: "diagram.png",
          metadata: { filename: "diagram.png", bytes: 10, created_at: 0 },
        });
      }
      return defaultFetchHandler(input, init);
    });

    await useChatStore.getState().switchTo("conv_ready");
    const file = new File(["bytes"], "diagram.png", { type: "image/png" });
    const sending = useChatStore.getState().send("", "agent_xyz", [file]);
    await tick();

    // The optimistic bubble is present, but the upload and event POST wait
    // behind the live-tail subscription handshake.
    expect(useChatStore.getState().pendingUserMessages).toHaveLength(1);
    expect(
      fetchMock.mock.calls.some(
        ([url, request]) =>
          String(url).endsWith("/v1/sessions/conv_ready/events") &&
          (request as RequestInit | undefined)?.method === "POST",
      ),
    ).toBe(false);

    stream.push(sse("session.heartbeat", {}));
    await sending;

    const eventCall = fetchMock.mock.calls.find(
      ([url, request]) =>
        String(url).endsWith("/v1/sessions/conv_ready/events") &&
        (request as RequestInit | undefined)?.method === "POST",
    );
    expect(eventCall).toBeDefined();
    expect(JSON.parse((eventCall![1] as RequestInit).body as string)).toMatchObject({
      type: "message",
      data: {
        role: "user",
        content: [{ type: "input_image", file_id: "file_ready_image", filename: "diagram.png" }],
      },
    });

    stream.push("data: [DONE]\n\n");
    stream.close();
  });
});
