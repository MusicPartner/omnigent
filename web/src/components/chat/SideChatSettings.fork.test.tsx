import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import * as identity from "@/lib/identity";
import type { Session } from "@/lib/types";
import { SideChatSettings } from "./SideChatSettings";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("offers the host's models in a Copilot side chat that has no list of its own yet", async () => {
  const fetch = vi
    .spyOn(identity, "authenticatedFetch")
    .mockImplementation(async (url) =>
      Response.json(
        String(url).endsWith("/harnesses/copilot-native/model-options")
          ? { models: [{ id: "model-a", displayName: "Model A" }] }
          : {},
      ),
    );
  const session = {
    id: "side",
    agentId: "agent",
    agentName: "GitHub Copilot",
    harness: "copilot-native",
    hostId: "host_1",
    status: "idle",
    permissionLevel: 4,
    modelOverride: "model-a",
    labels: { "omnigent.wrapper": "copilot-native-ui", "omnigent.side_chat": "1" },
  } as unknown as Session;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SideChatSettings session={session} />
    </QueryClientProvider>,
  );
  expect(
    await screen.findByRole("button", { name: "Side chat model and effort" }),
  ).toHaveTextContent("Model A");
  expect(fetch.mock.calls.map(([url]) => String(url))).toContain(
    "/v1/hosts/host_1/harnesses/copilot-native/model-options",
  );
});
