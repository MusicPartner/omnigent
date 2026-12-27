import { afterEach, expect, it, vi } from "vitest";

import { nameWithKind } from "@/components/ForkHarnessKindMark";
import { composerHarnessLabel } from "@/components/composer/sessionPickerInputs";
import { fetchHarnessCatalog } from "@/lib/agentLabels";
import { harnessTextName } from "@/lib/forkHarnessNames";
import { NATIVE_CODING_AGENTS } from "@/lib/nativeCodingAgents";

afterEach(() => vi.unstubAllGlobals());

it.each([
  ["copilot-native", "GitHub Copilot"],
  ["copilot", "GitHub Copilot (SDK)"],
  ["acp:copilot-cli", "Copilot ACP"],
] as const)("names %s %s where only text shows", (harness, name) => {
  expect(harnessTextName(harness)).toBe(name);
});

it("tells the headless Copilot apart in text with the words of its mark", () => {
  expect(harnessTextName("copilot")).toBe(nameWithKind("GitHub Copilot", "SDK"));
});

it("puts an own agent's bracketed harness label in one pair of brackets", () => {
  const labels = { copilot: harnessTextName("copilot"), codex: "Codex" };

  expect(composerHarnessLabel(null, "Reviewer", "copilot", labels)).toBe(
    "Reviewer (GitHub Copilot, SDK)",
  );
  expect(composerHarnessLabel(null, "Reviewer", "codex", labels)).toBe("Reviewer (Codex)");
  expect(composerHarnessLabel(null, "Reviewer", "kilo", { kilo: "Kilo (work) (beta)" })).toBe(
    "Reviewer (Kilo, work, beta)",
  );
});

it("names the terminal Copilot as the native registry does", () => {
  const registry = NATIVE_CODING_AGENTS.find((agent) => agent.harness === "copilot-native");
  expect(registry?.displayName).toBe(harnessTextName("copilot-native"));
});

it.each(["CoPilot ACP", "Copilot-ACP", "copilot acp"])(
  "writes the built-in entry %s as Copilot ACP",
  async (label) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ data: [{ id: "acp:copilot-cli", label }] })),
    );
    expect((await fetchHarnessCatalog()).labels["acp:copilot-cli"]).toBe("Copilot ACP");
  },
);

it("replaces the catalog label of the headless Copilot and keeps a person's own entry name", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      Response.json({
        data: [
          { id: "copilot", label: "Copilot" },
          { id: "acp:copilot-cli", label: "My Copilot" },
          { id: "codex", label: "Codex" },
        ],
      }),
    ),
  );

  const { labels } = await fetchHarnessCatalog();

  expect(labels).toMatchObject({
    copilot: "GitHub Copilot (SDK)",
    "acp:copilot-cli": "My Copilot",
    codex: "Codex",
  });
});
