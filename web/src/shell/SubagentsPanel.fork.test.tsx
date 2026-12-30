import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type * as UseChildSessionsModule from "@/hooks/useChildSessions";
import type * as UseSessionDescendantsModule from "@/hooks/useSessionDescendants";
import type * as UseSessionModule from "@/hooks/useSession";
import type * as UseAgentCostsModule from "@/hooks/useAgentCosts";
import { SubagentsPanel } from "./SubagentsPanel";

const root = vi.hoisted(() => ({ harness: "" }));

vi.mock("@/components/icons/CopilotIcon", () => ({
  CopilotIcon: () => <svg data-icon="copilot" />,
}));
vi.mock("@/hooks/useChildSessions", async (importOriginal) => {
  const child = (id: string, labels: Record<string, string>) => ({
    id,
    title: `Explore:${id}`,
    tool: "Explore",
    session_name: id,
    pending_elicitations_count: 0,
    labels,
  });
  const tree: Record<string, unknown[]> = {
    conv_root: [
      child("conv_mirror", { "omnigent.acp.subagent_id": "a1" }),
      child("conv_other", {}),
    ],
    conv_mirror: [child("conv_nested", { "omnigent.acp.subagent_id": "a2" })],
  };
  return {
    ...(await importOriginal<typeof UseChildSessionsModule>()),
    useChildSessions: (id: string | null) => ({
      children: tree[id ?? ""] ?? [],
      isLoading: false,
      error: null,
    }),
  };
});
vi.mock("@/hooks/useSessionDescendants", async (importOriginal) => ({
  ...(await importOriginal<typeof UseSessionDescendantsModule>()),
  useSubAgentParents: () => ({ ids: new Set(), incomplete: false }),
}));
vi.mock("@/hooks/useAgentCosts", async (importOriginal) => ({
  ...(await importOriginal<typeof UseAgentCostsModule>()),
  useAgentCosts: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useSession", async (importOriginal) => ({
  ...(await importOriginal<typeof UseSessionModule>()),
  useSession: () => ({ session: { agentName: "polly", labels: {}, ...root } }),
}));

it.each(["copilot-native", "copilot", "acp:copilot-cli"])(
  "gives the sub-agents that run inside %s its icon at every level",
  (harness) => {
    root.harness = harness;
    const { container } = render(
      <MemoryRouter>
        <SubagentsPanel conversationId="conv_root" rootSessionId="conv_root" />
      </MemoryRouter>,
    );
    const icon = (id: string) =>
      container.querySelector(`a[href="/c/${id}"] [data-testid="subagent-agent-avatar"]`)
        ?.innerHTML;
    expect(icon("conv_mirror")).toContain('data-icon="copilot"');
    expect(icon("conv_nested")).toBe(icon("conv_mirror"));
    expect(icon("conv_other")).toContain("lucide-search");
  },
);
