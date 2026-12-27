import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ComposerAgentIcon } from "./ComposerAgentIcon";
import { ComposerAgentIcon as NewChatAgentIcon } from "@/shell/NewChatDialog";
import { COPILOT_SDK_ROW, FORK_ACP_DISPLAY_NAMES } from "@/lib/forkHarnessRows";
import { buildAcpHarnessRows } from "@/lib/harnessRows";
import { PALETTES } from "@/lib/themePalette";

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
  expect(dot).toHaveClass("pointer-events-auto");
  // Under a row's link overlay, so a click there still opens the row.
  expect(dot.className).not.toMatch(/\bz-/);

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

const settingsRows = [
  COPILOT_SDK_ROW,
  ...buildAcpHarnessRows({
    hosts: [],
    builtinIds: new Set(),
    labels: {},
    displayNames: FORK_ACP_DISPLAY_NAMES,
    alwaysIds: ["acp:copilot-cli"],
  }),
];

it.each(settingsRows)(
  "reads the kind of the $harness Settings row once, from its name",
  ({ agentName, harness }) => {
    render(<ComposerAgentIcon agent={{ name: agentName, harness }} />);
    expect(mark()).toHaveAttribute("aria-hidden", "true");
  },
);

it("reads the kind of a person's own entry, whose name does not say it", async () => {
  const client = new QueryClient();
  client.setQueryData(["harness-labels"], {
    labels: { "acp:copilot-cli": "Work Copilot" },
    acpHarnesses: new Set(),
  });
  render(
    <QueryClientProvider client={client}>
      <ComposerAgentIcon agent={{ name: "acp:copilot-cli", harness: "acp:copilot-cli" }} />
    </QueryClientProvider>,
  );
  expect(mark()).not.toHaveAttribute("aria-hidden");
});

/** WCAG contrast of two sRGB colors. */
function contrast(first: number[], second: number[]): number {
  const luminance = (rgb: number[]) =>
    [0.2126, 0.7152, 0.0722].reduce((sum, weight, index) => {
      const channel = rgb[index]! / 255;
      return (
        sum + weight * (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4)
      );
    }, 0);
  const [high, low] = [luminance(first), luminance(second)].sort((a, b) => b - a);
  return (high! + 0.05) / (low! + 0.05);
}

const rgb = (hex: string) => [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));

it("writes the letters at 4.5:1 or more in every light palette", () => {
  render(<ComposerAgentIcon agent={{ name: "x", harness: "copilot" }} />);
  // The letters' share of the foreground in light mode; the rest is black.
  const mix = /color-mix\(in_srgb,var\(--foreground\)_(\d+)%,black\)/.exec(mark()!.className);
  const share = Number(mix?.[1] ?? 100) / 100;

  const failing = PALETTES.map(({ id, tokens }) => ({ id, ...tokens.light }))
    .filter((palette) => /^#[0-9a-f]{6}$/i.test(palette.foreground + "") && palette.background)
    .map(({ id, foreground, background }) => ({
      id,
      ratio: contrast(
        rgb(foreground).map((channel) => channel * share),
        rgb(background),
      ),
    }))
    .filter(({ ratio }) => ratio < 4.5);

  expect(failing).toEqual([]);
});
