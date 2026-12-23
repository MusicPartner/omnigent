import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ConnectionsNavLink,
  ConnectionsNavSlot,
  useIsConnectionsRoute,
  withConnectionsNav,
} from "./connectionsSettingsNav";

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

describe("ConnectionsNavSlot placement", () => {
  const general = { items: [{ id: "general" }, { id: "harnesses" }, { id: "git" }] };
  const customize = { items: [{ id: "custom-agents" }] };

  it("follows the Harnesses row inside its group", () => {
    state.features = { project_connections: true };
    render(
      <MemoryRouter>
        <ConnectionsNavSlot itemId="harnesses" groups={[general]} onNavClick={() => {}} />
        <ConnectionsNavSlot itemId="git" groups={[general]} onNavClick={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.getAllByTestId("settings-nav-connections")).toHaveLength(1);
  });

  it("adds the row after the Harnesses item it wraps", () => {
    state.features = { project_connections: true };
    render(
      <MemoryRouter>
        {withConnectionsNav(<span data-testid="harnesses-row" />, {
          itemId: "harnesses",
          groups: [general],
          onNavClick: () => {},
        })}
      </MemoryRouter>,
    );
    expect(screen.getByTestId("harnesses-row").nextElementSibling).toBe(
      screen.getByTestId("settings-nav-connections"),
    );
  });

  it("closes the first group when no group has Harnesses", () => {
    state.features = { project_connections: true };
    const noHarnesses = { items: [{ id: "general" }] };
    render(
      <MemoryRouter>
        <ConnectionsNavSlot
          group={noHarnesses}
          groups={[noHarnesses, customize]}
          onNavClick={() => {}}
        />
        <ConnectionsNavSlot
          group={customize}
          groups={[noHarnesses, customize]}
          onNavClick={() => {}}
        />
      </MemoryRouter>,
    );
    expect(screen.getAllByTestId("settings-nav-connections")).toHaveLength(1);
  });

  it("renders nothing after a group that has Harnesses", () => {
    state.features = { project_connections: true };
    render(
      <MemoryRouter>
        <ConnectionsNavSlot group={general} groups={[general]} onNavClick={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("settings-nav-connections")).toBeNull();
  });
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
