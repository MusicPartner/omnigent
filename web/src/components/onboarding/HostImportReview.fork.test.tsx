import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { CapabilitiesContext } from "@/lib/CapabilitiesContext";
import { clearImportReviewRequest, requestImportReview } from "@/lib/importReviewState";
import { LocalIntroStep } from "@/pages/onboarding/LocalIntroStep";

const authenticatedFetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/identity", () => ({ authenticatedFetch: authenticatedFetchMock }));

import { ImportReviewGate } from "./HostImportReview";

const IMPORT_REVIEW_ON = { ...FALLBACK_SERVER_INFO, features: { import_review: true } };

afterEach(() => {
  cleanup();
  clearImportReviewRequest();
});

it("shows what a host with only GitHub Copilot brings along", async () => {
  const host = {
    host_id: "laptop",
    name: "laptop",
    owner: "me",
    status: "online",
    configured_harnesses: { "copilot-native": true },
  };
  authenticatedFetchMock.mockImplementation(async (url: string) => {
    const { pathname, searchParams } = new URL(url, "http://test");
    if (pathname.endsWith("/mcp-servers")) {
      // A host lists Copilot's servers only for a client that names the family.
      const rows = searchParams.get("families") === "copilot" ? ["docs"] : [];
      return Response.json({
        mcp_servers: rows.map((name) => ({
          name,
          harness: "copilot",
          transport: "http",
          scope: "user",
        })),
      });
    }
    if (pathname === "/v1/skills") return Response.json({ skills: [{ name: "triage" }] });
    return Response.json({ hosts: [host] });
  });
  requestImportReview({ hostId: "laptop" });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CapabilitiesContext.Provider value={IMPORT_REVIEW_ON}>
        <MemoryRouter>
          <ImportReviewGate />
        </MemoryRouter>
      </CapabilitiesContext.Provider>
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("tab", { name: "GitHub Copilot" })).toBeInTheDocument();
  expect(screen.getByText("docs")).toBeInTheDocument();
});

it("names GitHub Copilot in the introduction", () => {
  render(<LocalIntroStep onBack={vi.fn()} onInstall={vi.fn()} />);
  expect(screen.getByText(/Codex, Cursor, GitHub Copilot, and other/)).toBeInTheDocument();
});
