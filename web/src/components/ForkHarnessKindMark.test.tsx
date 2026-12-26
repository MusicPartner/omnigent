import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ComposerAgentIcon } from "./ComposerAgentIcon";
import { ComposerAgentIcon as NewChatAgentIcon } from "@/shell/NewChatDialog";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const mark = () => screen.queryByTestId("harness-kind-mark");

describe.each([
  ["session composer", ComposerAgentIcon],
  ["new-session composer", NewChatAgentIcon],
] as const)("%s harness kind mark", (_surface, Icon) => {
  it.each([
    ["claude-native", null],
    ["copilot-native", null],
    ["codex", "SDK"],
    ["copilot", "SDK"],
    ["acp:copilot-cli", "ACP"],
    ["acp:copilot-cli--work", "ACP"],
    ["acp:my-agent", "ACP"],
    ["openapi", null],
  ])("marks %s with %s", (harness, expected) => {
    render(<Icon agent={{ name: "some-agent", harness }} />);
    expect(mark()?.getAttribute("data-mark") ?? null).toBe(expected);
  });

  it.each(["polly", "debby", "nessie"])("leaves the bundle agent %s unmarked", (name) => {
    render(<Icon agent={{ name, harness: "claude-sdk" }} />);
    expect(mark()).toBeNull();
  });
});

it.each([
  ["copilot-cli", "acp:copilot-cli", "true"],
  ["sdk-reviewer", "claude-sdk", null],
  ["SDK reviewer", "claude-sdk", "true"],
])(
  "hides the mark of %s from a screen reader only if the name says it",
  (name, harness, hidden) => {
    render(<ComposerAgentIcon agent={{ name, harness }} />);
    expect(mark()?.getAttribute("aria-hidden") ?? null).toBe(hidden);
  },
);

it.each(["size-4", "size-2.5"])(
  "names the kind of a %s icon without adding text a list searches",
  (className) => {
    render(
      <button type="button">
        <ComposerAgentIcon agent={{ name: "x", harness: "copilot" }} className={className} />
        Reviewer
      </button>,
    );
    const option = screen.getByRole("button", { name: /^SDK ?Reviewer$/ });
    expect(option.textContent).toBe("Reviewer");
  },
);

it("shows a dot with a tooltip on a small icon, hoverable where its place is not", async () => {
  render(<ComposerAgentIcon agent={{ name: "x", harness: "copilot" }} className="size-2.5" />);
  const dot = mark()!;
  expect(dot).toHaveClass("pointer-events-auto", "z-[1]");

  await userEvent.hover(dot);

  expect(await screen.findByRole("tooltip")).toHaveTextContent("SDK");
});

it("asks the harness catalog only for an id it does not know itself", async () => {
  const fetch = vi.fn(async () =>
    Response.json({
      data: [
        { id: "hermes", label: "Hermes" },
        { id: "jcode", label: "JCode", capabilities: { integration_mode: "acp-subprocess" } },
      ],
    }),
  );
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ComposerAgentIcon agent={{ name: "c", harness: "copilot" }} />
    </QueryClientProvider>,
  );
  expect(fetch).not.toHaveBeenCalled();
  cleanup();

  render(
    <QueryClientProvider client={new QueryClient()}>
      <ComposerAgentIcon agent={{ name: "a", harness: "hermes" }} />
      <ComposerAgentIcon agent={{ name: "b", harness: "jcode" }} />
    </QueryClientProvider>,
  );

  await vi.waitFor(() =>
    expect(screen.getAllByTestId("harness-kind-mark").map((m) => m.dataset.mark)).toEqual([
      "SDK",
      "ACP",
    ]),
  );
});
