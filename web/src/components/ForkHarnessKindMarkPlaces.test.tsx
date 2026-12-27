// The places whose own text or name hides the mark on the icon, so they have to say the kind.

import { useRef, useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ComposerAgentIcon } from "@/components/ComposerAgentIcon";
import { FactoryTeamCardView } from "@/components/blocks/FactoryTeamCard";
import { HarnessPicker, HarnessPickerEntry } from "@/components/composer/HarnessPicker";
import { TooltipProvider } from "@/components/ui/tooltip";
import { sessionQueryOptions } from "@/hooks/useSession";
import { factoryKeys } from "@/lib/factoryApi";
import { LEVEL_MANAGE } from "@/lib/permissionsApi";
import { FactoryProjectToolsRail } from "@/projectHome/FactoryProjectToolsRail";
import { FactoryLeadPortrait } from "@/projectHome/FactorySessionIdentity";

beforeEach(() => vi.stubGlobal("fetch", async () => Response.json({}, { status: 404 })));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const freshClient = () =>
  new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });

it.each([
  ["codex", "Edit role (SDK)"],
  ["acp:my-agent", "Edit role (ACP)"],
  ["codex-native", "Edit role"],
])("says the kind of a %s role in its team card row's tooltip", (harness, title) => {
  const client = freshClient();
  client.setQueryData(factoryKeys.identities("p"), {
    data: [{ id: "r1", name: "Reviewer", active_session_id: "s1", retired: null }],
    next_cursor: null,
  });
  client.setQueryData(["session", "s1"], { id: "s1", harness });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <FactoryTeamCardView
          fence={{ title: "Team", roles: [{ id: "r1", summary: "Reviews" }] }}
          project={{ projectId: "p", projectName: "Example", canManage: true }}
          fallback={null}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(screen.getByRole("link", { name: "Edit Reviewer" })).toHaveAttribute("title", title);
});

function Rail() {
  const boardAndTicketRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const tabsRef = useRef<HTMLDivElement>(null);
  return (
    <FactoryProjectToolsRail
      boardAndTicketRef={boardAndTicketRef}
      innerRef={innerRef}
      tabsRef={tabsRef}
      selectedTool={null}
      onSelectTool={() => {}}
      ticketPanelWidthPx={undefined}
      attention={{}}
      renderTool={() => null}
    >
      <p>Board</p>
    </FactoryProjectToolsRail>
  );
}

it("says the Lead's kind in the rail button's tooltip", async () => {
  const user = userEvent.setup();
  const client = freshClient();
  client.setQueryData(["projects"], [{ id: "p", name: "Example", permission_level: LEVEL_MANAGE }]);
  client.setQueryData(factoryKeys.identities("p"), {
    data: [{ id: "lead", name: "Lead", is_lead: true, active_session_id: "s1" }],
  });
  client.setQueryData(sessionQueryOptions("s1").queryKey, { harness: "codex" } as never);
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider delayDuration={0}>
        <MemoryRouter initialEntries={["/projects/Example"]}>
          <Routes>
            <Route path="/projects/:projectName" element={<Rail />} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>,
  );

  await user.hover(screen.getByRole("button", { name: "Lead chat" }));

  expect(await screen.findByRole("tooltip")).toHaveTextContent("Lead chat (SDK)");
});

it("describes the Lead portrait with the kind", () => {
  render(<FactoryLeadPortrait name="Otto" harness="copilot" />);

  expect(screen.getByRole("img", { name: "Otto agent" })).toHaveAttribute(
    "aria-description",
    "SDK",
  );
});

function Rows({ rows }: { rows: readonly (readonly [string, string, string])[] }) {
  const [open, setOpen] = useState(false);
  return (
    <HarnessPicker open={open} onOpenChange={setOpen} trigger={{ label: "Harness", model: "-" }}>
      {rows.map(([label, name, harness]) => (
        <HarnessPickerEntry
          key={label}
          icon={<ComposerAgentIcon agent={{ name, harness }} />}
          label={label}
          summary="Default"
          active={false}
          editable={false}
          open={false}
          onOpenChange={() => {}}
          testId={`row-${label}`}
        />
      ))}
    </HarnessPicker>
  );
}

it("names a picker row with the kind its icon shows", async () => {
  const client = freshClient();
  client.setQueryData(["harness-labels"], {
    labels: { hermes: "Hermes" },
    acpHarnesses: new Set(),
  });
  render(
    <QueryClientProvider client={client}>
      <Rows
        rows={[
          ["Reviewer", "reviewer", "claude-sdk"],
          ["My Agent", "my-agent", "acp:my-agent"],
          ["Plugin Agent", "plugin-agent", "hermes"],
          ["Copilot ACP", "copilot-cli", "acp:copilot-cli"],
          ["Claude Code", "claude-native-ui", "claude-native"],
          ["Polly", "polly", "claude-sdk"],
          ["Genie", "genie", "genie"],
        ]}
      />
    </QueryClientProvider>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Harness" }));

  const row = (label: string) => within(screen.getByRole("menu")).getByTestId(`row-${label}`);
  expect(row("Reviewer")).toHaveAccessibleName("Reviewer (SDK)");
  expect(row("My Agent")).toHaveAccessibleName("My Agent (ACP)");
  expect(row("Plugin Agent")).toHaveAccessibleName("Plugin Agent (SDK)");
  expect(row("Copilot ACP")).toHaveAccessibleName("Copilot ACP");
  expect(row("Claude Code")).toHaveAccessibleName("Claude Code");
  expect(row("Polly")).toHaveAccessibleName("Polly");
  expect(row("Genie")).toHaveAccessibleName("Genie");
});
