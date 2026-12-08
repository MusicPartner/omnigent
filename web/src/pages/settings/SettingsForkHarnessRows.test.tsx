import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Host } from "@/hooks/useHosts";
import { SettingsForkHarnessRows } from "./SettingsForkHarnessRows";

// The real ComposerAgentIcon pulls in the whole composer.
vi.mock("@/shell/NewChatDialog", () => ({
  ComposerAgentIcon: () => <span data-testid="agent-icon" />,
}));

afterEach(cleanup);

const HOST: Host = {
  host_id: "h1",
  name: "Workstation",
  owner: "u",
  status: "online",
  configured_harnesses: {
    copilot: "needs-auth",
    "acp:kilocode": true,
    "acp:zed": "binary-missing",
  },
};

function renderRows(props: Partial<Parameters<typeof SettingsForkHarnessRows>[0]> = {}) {
  return render(
    <SettingsForkHarnessRows
      hosts={[HOST]}
      host={HOST}
      query=""
      configuredOnly={false}
      curatedOut={new Set()}
      {...props}
    />,
  );
}

describe("SettingsForkHarnessRows", () => {
  it("shows Copilot and each ACP agent with its readiness and hint", () => {
    renderRows();
    const copilot = screen.getByTestId("harness-card-copilot");
    expect(within(copilot).getByText("Needs setup")).toBeTruthy();
    expect(screen.getByTestId("harness-hint-copilot").textContent).toContain("copilot login");
    const kilo = screen.getByTestId("harness-card-acp:kilocode");
    expect(within(kilo).getByText("Configured")).toBeTruthy();
    expect(screen.queryByTestId("harness-hint-acp:kilocode")).toBeNull();
    expect(screen.getByTestId("harness-hint-acp:zed").textContent).toBe(
      "Install Zed on Workstation.",
    );
  });

  it("offers no action buttons", () => {
    renderRows();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("link")).toHaveLength(0);
  });

  it("says a row is not reported when the host has no entry for it", () => {
    const quiet = { ...HOST, configured_harnesses: { "acp:kilocode": true } };
    renderRows({ host: quiet, hosts: [quiet] });
    expect(
      within(screen.getByTestId("harness-card-copilot")).getByText("Not reported by this host"),
    ).toBeTruthy();
  });

  it("filters by search, Configured-only and curated-out ids", () => {
    renderRows({ query: "kilo" });
    expect(screen.queryByTestId("harness-card-copilot")).toBeNull();
    expect(screen.getByTestId("harness-card-acp:kilocode")).toBeTruthy();
    cleanup();

    renderRows({ configuredOnly: true });
    expect(screen.getAllByTestId(/harness-card-/)).toHaveLength(1);
    cleanup();

    renderRows({ curatedOut: new Set(["copilot"]) });
    expect(screen.queryByTestId("harness-card-copilot")).toBeNull();
  });

  it("renders nothing when no row matches", () => {
    renderRows({ query: "no such agent" });
    expect(screen.queryByTestId("harness-fork-rows")).toBeNull();
  });
});
