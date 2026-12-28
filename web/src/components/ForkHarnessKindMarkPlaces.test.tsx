// The places whose own text or name hides the mark on the icon, so they have to say the kind.

import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ComposerAgentIcon } from "@/components/ComposerAgentIcon";
import { HarnessPicker, HarnessPickerEntry } from "@/components/composer/HarnessPicker";

beforeEach(() => vi.stubGlobal("fetch", async () => Response.json({}, { status: 404 })));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const freshClient = () =>
  new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });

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
