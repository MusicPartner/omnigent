import { afterEach, expect, it, vi } from "vitest";

import { nameWithKind } from "@/components/ForkHarnessKindMark";
import { composerHarnessLabel } from "@/components/composer/sessionPickerInputs";
import { capitalizeAgentName, fetchHarnessCatalog } from "@/lib/agentLabels";
import { forkHarnessLabel, harnessTextName, mixedListLabel } from "@/lib/forkHarnessNames";
import { NATIVE_CODING_AGENTS } from "@/lib/nativeCodingAgents";

afterEach(() => vi.unstubAllGlobals());

it.each([
  ["copilot-native", "GitHub Copilot in the terminal"],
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

// Every shared function that answers a shown name, with what older configs and hosts send.
it("shows no old spelling of a Copilot name", () => {
  const sent = ["CoPilot ACP", "CoPilot-ACP", "copilot acp", "Copilot CLI", "Github Copilot CLI"];
  const ids = ["acp:copilot-cli", "acp:copilot-acp"];
  const rows = ids.flatMap((id) => sent.map((label) => ({ id, label })));
  const labels = [...rows, { id: "copilot", label: "Github Copilot" }].flatMap(({ id, label }) => {
    const shown = forkHarnessLabel(id, label);
    return [shown, mixedListLabel(id, { [id]: shown })!];
  });
  const slugs = ["copilot-cli", "copilot-acp"];
  // An entry with its own settings does not read as the built-in.
  expect(capitalizeAgentName("copilot-cli--copilot-acp")).toBe("Copilot-acp");
  const shown = [...labels, ...slugs.map(capitalizeAgentName)];

  expect(shown.filter((name) => /CoPilot|Github Copilot|Copilot CLI/.test(name))).toEqual([]);
  expect(new Set(shown)).toEqual(
    new Set(["Copilot ACP", "GitHub Copilot", "GitHub Copilot (SDK)"]),
  );
});

it("says (SDK) only where the terminal version can stand beside it", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ data: [{ id: "copilot", label: "GitHub Copilot" }] })),
  );
  const { labels } = await fetchHarnessCatalog();

  expect(labels.copilot).toBe("GitHub Copilot");
  expect(mixedListLabel("copilot", labels)).toBe("GitHub Copilot (SDK)");
});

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
    copilot: "GitHub Copilot",
    "acp:copilot-cli": "My Copilot",
    codex: "Codex",
  });
});
