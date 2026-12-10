import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConnectionsNavLink, useIsConnectionsRoute } from "./connectionsSettingsNav";

const state = vi.hoisted(() => ({ features: {} as Record<string, boolean> }));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ features: state.features }),
}));

function Probe() {
  return <span data-testid="probe">{String(useIsConnectionsRoute())}</span>;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <ConnectionsNavLink onNavClick={() => {}} />
      <Probe />
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  state.features = {};
});

describe("Model connections settings navigation", () => {
  it("hides the link and the route while the flag is off", () => {
    renderAt("/settings/connections");
    expect(screen.queryByTestId("settings-nav-connections")).toBeNull();
    expect(screen.getByTestId("probe")).toHaveTextContent("false");
  });

  it("links to the page and selects it on its route while the flag is on", () => {
    state.features = { project_connections: true };
    renderAt("/settings/connections");
    expect(screen.getByTestId("settings-nav-connections")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("probe")).toHaveTextContent("true");
  });

  it("is not the route for another settings section", () => {
    state.features = { project_connections: true };
    renderAt("/settings/general");
    expect(screen.getByTestId("settings-nav-connections")).not.toHaveAttribute("aria-current");
    expect(screen.getByTestId("probe")).toHaveTextContent("false");
  });
});
