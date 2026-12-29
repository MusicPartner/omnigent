import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";

import {
  ConnectionsNavLink,
  ConnectionsNavSlot,
  useIsConnectionsRoute,
  withConnectionsNav,
} from "./connectionsSettingsNav";
import { SettingsSidebarBody } from "./settingsNav";

const state = vi.hoisted(() => ({
  agentInstall: false,
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    agent_install: state.agentInstall,
    login_url: null,
  }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => false }));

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

function renderBody(harnessesOffered?: boolean) {
  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={["/settings/appearance"]}>
        <SettingsSidebarBody onNavClick={vi.fn()} harnessesOffered={harnessesOffered} />
      </MemoryRouter>
    </TooltipProvider>,
  );
}

afterEach(() => {
  cleanup();
  state.agentInstall = false;
});

describe("SettingsSidebarBody", () => {
  it("places Connections directly after Harnesses, in the Customize group", () => {
    state.agentInstall = true;
    renderBody();
    const harnesses = screen.getByTestId("settings-nav-harnesses");
    const connections = screen.getByTestId("settings-nav-connections");
    const rows = harnesses.parentElement as HTMLElement;
    expect(connections.parentElement).toBe(rows);
    expect(rows.previousElementSibling).toHaveTextContent("Customize");
    expect(Array.from(rows.children).indexOf(connections)).toBe(
      Array.from(rows.children).indexOf(harnesses) + 1,
    );
    expect(screen.queryByText("Models")).toBeNull();
  });

  it("falls back to the first group when no Harnesses row is offered", () => {
    renderBody(false);
    expect(
      screen.getByTestId("settings-nav-connections").parentElement?.previousElementSibling,
    ).toHaveTextContent("General");
  });
});

describe("ConnectionsNavSlot placement", () => {
  const general = { items: [{ id: "general" }, { id: "harnesses" }, { id: "git" }] };
  const customize = { items: [{ id: "custom-agents" }] };

  it("follows the Harnesses row inside its group", () => {
    render(
      <MemoryRouter>
        <ConnectionsNavSlot itemId="harnesses" groups={[general]} onNavClick={() => {}} />
        <ConnectionsNavSlot itemId="git" groups={[general]} onNavClick={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.getAllByTestId("settings-nav-connections")).toHaveLength(1);
  });

  it("adds the row after the Harnesses item it wraps", () => {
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
    render(
      <MemoryRouter>
        <ConnectionsNavSlot group={general} groups={[general]} onNavClick={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("settings-nav-connections")).toBeNull();
  });
});

describe("Model connections settings navigation", () => {
  it("links to the page and selects it on its route", () => {
    renderAt("/settings/connections");
    expect(screen.getByTestId("settings-nav-connections")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("probe")).toHaveTextContent("true");
  });

  it("is not the route for another settings section", () => {
    renderAt("/settings/general");
    expect(screen.getByTestId("settings-nav-connections")).not.toHaveAttribute("aria-current");
    expect(screen.getByTestId("probe")).toHaveTextContent("false");
  });
});
