// The standalone Approve page shows a whole command, or says that it was cut.

import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import * as identity from "@/lib/identity";
import * as sessionsApi from "@/lib/sessionsApi";
import { ApprovePage } from "./ApprovePage";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof sessionsApi>()),
  getSessionSlim: vi.fn(),
}));

const COMMAND = `Write-Output ${"x".repeat(2000)}; Remove-Item build`;
const CUT = `Run it(${JSON.stringify({ command: COMMAND }).slice(0, 1000)})`;

function renderRequest(request: object) {
  vi.mocked(identity.authenticatedFetch).mockResolvedValue({
    ok: true,
    status: 200,
    json: async () => ({ status: "pending", message: "Run a command?", ...request }),
  } as unknown as Response);
  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={["/approve/sess_1/eli_1"]}>
        <Routes>
          <Route path="/approve/:sessionId/:elicitationId" element={<ApprovePage />} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  );
}

beforeEach(() => {
  vi.mocked(sessionsApi.getSessionSlim).mockResolvedValue({
    labels: {},
  } as unknown as Awaited<ReturnType<typeof sessionsApi.getSessionSlim>>);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("shows the whole command when the preview was cut", async () => {
  renderRequest({
    content_preview: CUT,
    tool_name: "Run it",
    tool_input: { command: COMMAND },
  });

  expect((await screen.findByTestId("approval-card-command")).textContent).toBe(COMMAND);
  expect(screen.queryByTestId("approval-card-preview-cut")).toBeNull();
  expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
});

it("says that the request was cut when the rest did not come along", async () => {
  renderRequest({ content_preview: CUT });

  expect(await screen.findByTestId("approval-card-preview-cut")).toHaveTextContent(
    "The request was cut off",
  );
  expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
});
