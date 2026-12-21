import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AdminGeneralPage } from "./AdminGeneralPage";

const mocks = vi.hoisted(() => ({
  nestedAgents: false,
  features: {} as Record<string, boolean>,
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => true }));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    single_user: false,
    sibling_sessions: mocks.nestedAgents,
    features: mocks.features,
  }),
}));
vi.mock("@/components/ForkCentralSettings", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ForkCentralSettings: () => <div data-testid="central-settings-section" />,
}));
vi.mock("@/hooks/useSharing", () => ({
  useSharing: () => ({ data: undefined, isLoading: false, error: null }),
  useSetSharing: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock("@/hooks/useProactiveAgentSettings", () => ({
  useProactiveAgentSettings: () => ({ available: false, settings: undefined }),
}));

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AdminGeneralPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.nestedAgents = false;
  mocks.features = {};
});
afterEach(cleanup);

describe("AdminGeneralPage with central settings", () => {
  it("shows the Central settings section, and the page, while its flag is on", () => {
    mocks.features = { central_settings: true };
    renderPage();
    expect(screen.getByRole("heading", { name: "Admin settings" })).toBeInTheDocument();
    expect(screen.getByTestId("central-settings-section")).toBeInTheDocument();
  });

  it("renders nothing when no admin setting and no central setting is on", () => {
    const { container } = renderPage();
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByTestId("central-settings-section")).toBeNull();
  });

  it("omits the section while its flag is off, even with nested agents on", () => {
    mocks.nestedAgents = true;
    mocks.features = { central_settings: false };
    renderPage();
    expect(screen.getByRole("heading", { name: "Admin settings" })).toBeInTheDocument();
    expect(screen.queryByTestId("central-settings-section")).toBeNull();
  });
});
