import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AcpPolicyState } from "@/hooks/useAcpPolicy";
import { AcpPolicySettings } from "./AcpPolicySettings";

const mocks = vi.hoisted(() => ({ state: undefined as unknown }));
vi.mock("@/hooks/useAcpPolicy", () => ({
  useAcpPolicy: () => ({ data: mocks.state }),
}));

function renderSection(state: AcpPolicyState | undefined) {
  mocks.state = state;
  return render(<AcpPolicySettings />);
}

afterEach(cleanup);

describe("AcpPolicySettings", () => {
  it("shows the effective value while the feature is on", () => {
    renderSection({ enabled: true, effective: true });
    expect(screen.getByTestId("acp-policy-effective")).toHaveTextContent("on");
    cleanup();
    renderSection({ enabled: true, effective: false });
    expect(screen.getByTestId("acp-policy-effective")).toHaveTextContent("off");
  });

  it("says each host decides when the server config does not set the key", () => {
    renderSection({ enabled: true, effective: false, source: "hosts" });
    expect(screen.getByTestId("acp-policy-effective")).toHaveTextContent("Each host");
  });

  it("renders nothing while the feature is off or the state is not loaded", () => {
    renderSection({ enabled: false, effective: false });
    expect(screen.queryByTestId("settings-group-acp-policy")).toBeNull();
    cleanup();
    renderSection(undefined);
    expect(screen.queryByTestId("settings-group-acp-policy")).toBeNull();
  });
});
