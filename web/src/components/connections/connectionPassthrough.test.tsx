// The harness and passthrough choices of the connection form: which key rows show, what each
// needs on save, how the choices affect each other, and what the list row and Models say.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Host } from "@/hooks/useHosts";
import type { ManagedConnection } from "@/lib/connectionsApi";
import { ManagedConnectionsSettings } from "./ManagedConnectionsSettings";

const state = vi.hoisted(() => ({ isAdmin: true }));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ single_user: false }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => state.isAdmin }));
let hosts: Host[] = [];
vi.mock("@/hooks/useHosts", () => ({
  useHosts: ({ enabled }: { enabled: boolean }) => ({ data: enabled ? hosts : undefined }),
}));

const api = vi.hoisted(() => ({
  listManagedConnections: vi.fn(),
  createManagedConnection: vi.fn(),
  updateManagedConnection: vi.fn(),
  discoverManagedConnectionModels: vi.fn(),
  testManagedConnectionModel: vi.fn(),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  ...api,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const MIXED: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "personal",
  gateway_url: "https://gateway.example.com",
  backend: "archestra",
  route: "",
  models: [{ id: "claude-opus-5", harnesses: ["claude"] }],
  harnesses: ["claude", "codex", "copilot"],
  passthrough_families: ["claude", "codex"],
  api_key: "****abcd",
  passthrough_key: "****1111",
  budget_key: null,
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ManagedConnectionsSettings />
    </QueryClientProvider>,
    { wrapper: MemoryRouter },
  );
}

async function openForm(connection: ManagedConnection | null) {
  api.listManagedConnections.mockResolvedValue(connection ? [connection] : []);
  renderPage();
  if (connection) fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  else fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
}

/** Opens a checkbox dropdown, clicks each named item and closes it again. */
async function toggle(trigger: HTMLElement, names: string[]) {
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false });
  const items = await screen.findAllByRole("menuitemcheckbox");
  for (const item of items) {
    if (names.includes(item.textContent ?? "")) fireEvent.click(item);
  }
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("menuitemcheckbox")).toBeNull());
}

const harnessesButton = () => document.querySelector("#mc-harnesses") as HTMLElement;
const passthroughButton = () => document.querySelector("#mc-passthrough-families") as HTMLElement;
const passthroughRow = () => document.querySelector("#mc-passthrough-key");
const inferenceRow = () => document.querySelector("#mc-api-key");

/** Picks a backend by its display name, as the Backend select lists it. */
function setBackend(backendLabel: string) {
  fireEvent.click(screen.getByRole("combobox", { name: "Backend" }));
  return screen
    .findByRole("option", { name: backendLabel })
    .then((option) => fireEvent.click(option));
}

beforeEach(() => {
  state.isAdmin = true;
  hosts = [];
  for (const fn of Object.values(api)) fn.mockReset();
});
afterEach(cleanup);

describe("the Harnesses dropdown", () => {
  it("shows the chosen names closed, and ticks harnesses without closing", async () => {
    await openForm(null);
    expect(harnessesButton()).toHaveTextContent("Claude, Codex");
    fireEvent.pointerDown(harnessesButton(), { button: 0, ctrlKey: false });
    const copilot = await screen.findByRole("menuitemcheckbox", { name: "Copilot" });
    fireEvent.click(copilot);
    expect(screen.getByRole("menuitemcheckbox", { name: "Claude" })).toBeChecked();
    expect(screen.getByRole("menuitemcheckbox", { name: "Copilot" })).toBeChecked();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(harnessesButton()).toHaveTextContent("Claude, Codex, Copilot"));
  });

  it("needs at least one harness to save", async () => {
    await openForm(null);
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Team" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    await toggle(harnessesButton(), ["Claude", "Codex"]);
    expect(harnessesButton()).toHaveTextContent("Pick at least one");
    expect(screen.getByText("Pick at least one harness.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create connection" })).toBeDisabled();
  });
});

describe("the passthrough dropdown", () => {
  it("shows only for a personal Archestra connection with a harness", async () => {
    await openForm(null);
    expect(passthroughButton()).toBeNull();
    await setBackend("Archestra");
    expect(passthroughButton()).not.toBeNull();
    fireEvent.click(screen.getByRole("switch", { name: "Shared with everyone" }));
    expect(passthroughButton()).toBeNull();
    fireEvent.click(screen.getByRole("switch", { name: "Shared with everyone" }));
    expect(passthroughButton()).not.toBeNull();
    await toggle(harnessesButton(), ["Claude", "Codex"]);
    expect(passthroughButton()).toBeNull();
  });

  it("lists only the selected harnesses", async () => {
    await openForm(null);
    await setBackend("Archestra");
    fireEvent.pointerDown(passthroughButton(), { button: 0, ctrlKey: false });
    const items = await screen.findAllByRole("menuitemcheckbox");
    expect(items.map((item) => item.textContent)).toEqual(["Claude", "Codex"]);
  });

  it("drops an unselected harness from passthrough", async () => {
    await openForm(MIXED);
    expect(passthroughButton()).toHaveTextContent("Claude, Codex");
    await toggle(harnessesButton(), ["Claude"]);
    expect(passthroughButton()).toHaveTextContent("Codex");
  });

  it("clears passthrough when the backend is no longer Archestra", async () => {
    await openForm(MIXED);
    await setBackend("Generic");
    expect(passthroughButton()).toBeNull();
    expect(passthroughRow()).toBeNull();
    expect(inferenceRow()).toBeNull();
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
  });
});

it("warns only on the Copilot passthrough entry for online hosts with unreadable sign-ins", async () => {
  const stored = "github:credential-store:example-user";
  const env = "github:env:GH_TOKEN";
  const reports = [
    { name: "Store host", sources: [stored] },
    { name: "Environment host", sources: [env] },
    { name: "File host", sources: [stored, "github:hosts.json"] },
    { name: "Unsigned host", sources: [] },
    { name: "Unreported host" },
    { name: "Offline host", status: "offline", sources: [stored] },
  ] as const;
  hosts = reports.map((report) => ({
    host_id: report.name,
    name: report.name,
    owner: "me",
    status: "status" in report ? report.status : "online",
    harness_accounts:
      "sources" in report
        ? {
            copilot: {
              kind: "providers",
              providers: report.sources.map((id) => ({
                id,
                label: "GitHub sign-in",
                auth_type: "",
              })),
            },
          }
        : undefined,
  }));
  api.listManagedConnections.mockResolvedValue([
    MIXED,
    { ...MIXED, id: "passthrough", passthrough_families: ["copilot"] },
  ]);
  renderPage();

  const row = within(await screen.findByTestId("managed-connection-passthrough"));
  const warnings = row.getAllByText(/Passthrough can't use the GitHub sign-in/);
  expect(warnings).toHaveLength(2);
  expect(warnings[0]).toHaveTextContent(/Store host.*credential store.*inference API key/);
  expect(warnings[1]).toHaveTextContent(
    /Environment host.*GH_TOKEN environment variable.*inference API key/,
  );
  expect(
    within(screen.getByTestId("managed-connection-c1")).queryByText(
      /Passthrough can't use the GitHub sign-in/,
    ),
  ).toBeNull();
});

describe("the key rows", () => {
  it("shows the passthrough key beside the inference key, each naming its harnesses", async () => {
    await openForm(MIXED);
    const keys = screen.getByTestId("mc-keys");
    expect(keys).toHaveTextContent(
      "Used by Claude, Codex, which keep your own sign-in. The key only tells Archestra who you are.",
    );
    expect(keys).toHaveTextContent("Used by Copilot");
    expect(keys).toHaveTextContent(
      "These harnesses keep your own sign-in. The passthrough key only tells the gateway who you are.",
    );
    expect(screen.getByTestId("mc-passthrough-key-masked")).toHaveTextContent("****1111");
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
  });

  it("keeps a stored inference key visible once every harness is on passthrough", async () => {
    api.updateManagedConnection.mockResolvedValue(MIXED);
    await openForm(MIXED);
    await toggle(passthroughButton(), ["Copilot"]);
    expect(passthroughButton()).toHaveTextContent("Claude, Codex, Copilot");
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
    expect(screen.getByTestId("mc-keys")).toHaveTextContent(
      "Not used: every harness uses the passthrough key.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    const body = api.updateManagedConnection.mock.calls[0][1];
    expect(body).toMatchObject({ passthrough_families: ["claude", "codex", "copilot"] });
    expect(body).not.toHaveProperty("api_key");
    expect(body).not.toHaveProperty("passthrough_key");
  });

  it("removes a stored inference key that no harness uses", async () => {
    const unused: ManagedConnection = {
      ...MIXED,
      harnesses: ["claude"],
      passthrough_families: ["claude"],
    };
    api.updateManagedConnection.mockResolvedValue(unused);
    await openForm(unused);
    expect(screen.getByText(/^Used by Claude, which keeps your own sign-in\./)).toBeInTheDocument();
    const removeKey = screen.getByRole("button", { name: "Remove key" });
    expect(removeKey).toHaveClass("border-border");
    fireEvent.click(removeKey);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1]).toMatchObject({ api_key: null });
  });

  it("offers no removal for an inference key a harness uses", async () => {
    await openForm(MIXED);
    expect(screen.queryByRole("button", { name: "Remove key" })).toBeNull();
  });

  it("hides the passthrough key row when no harness is on passthrough", async () => {
    await openForm(null);
    await setBackend("Archestra");
    expect(passthroughRow()).toBeNull();
    expect(inferenceRow()).not.toBeNull();
    await toggle(passthroughButton(), ["Claude", "Codex"]);
    expect(passthroughRow()).not.toBeNull();
    expect(inferenceRow()).toBeNull();
  });

  it("requires a key for each row shown, unless one is stored", async () => {
    await openForm(null);
    await setBackend("Archestra");
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Team" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    await toggle(passthroughButton(), ["Claude"]);
    expect(screen.getByText("Enter the passthrough key.")).toBeInTheDocument();
    fireEvent.change(passthroughRow() as HTMLInputElement, { target: { value: "pk-1" } });
    expect(screen.getByText("Enter the inference API key.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create connection" })).toBeDisabled();
    fireEvent.change(inferenceRow() as HTMLInputElement, { target: { value: "sk-1" } });
    expect(screen.getByRole("button", { name: "Create connection" })).toBeEnabled();
    api.createManagedConnection.mockResolvedValue(MIXED);
    fireEvent.click(screen.getByRole("button", { name: "Create connection" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0]).toMatchObject({
      backend: "archestra",
      harnesses: ["claude", "codex"],
      passthrough_families: ["claude"],
      passthrough_key: "pk-1",
      api_key: "sk-1",
    });
  });

  it("does not ask again for a stored key on edit", async () => {
    await openForm(MIXED);
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    expect(screen.queryByText(/^Enter the/)).toBeNull();
  });

  it("shows a server validation message next to the actions", async () => {
    api.updateManagedConnection.mockRejectedValue(
      new Error("passthrough_key is required: Claude, Codex use the passthrough key"),
    );
    await openForm(MIXED);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByTestId("mc-save-error")).toHaveTextContent(
      "passthrough_key is required",
    );
  });
});

describe("reporting key", () => {
  it("is collapsed and optional on Archestra, and only removable on LiteLLM", async () => {
    await openForm({ ...MIXED, budget_key: "****wxyz" });
    const reporting = screen.getByTestId("mc-reporting");
    expect(reporting).not.toHaveAttribute("open");
    expect(reporting).toHaveTextContent("Reporting API key (optional)");
    expect(reporting).toHaveTextContent("****wxyz");
    expect(reporting).toHaveTextContent("Replace key");
    await setBackend("LiteLLM");
    expect(reporting).toHaveTextContent("Not used with LiteLLM");
    expect(reporting).toHaveTextContent("Remove key");
    expect(reporting).not.toHaveTextContent("Replace key");
    await setBackend("Generic");
    expect(screen.queryByTestId("mc-reporting")).toBeNull();
  });

  it("is not offered when every harness is on passthrough", async () => {
    await openForm({ ...MIXED, passthrough_families: ["claude", "codex", "copilot"] });
    expect(screen.queryByTestId("mc-reporting")).toBeNull();
  });

  it("still shows a stored reporting key when every harness is on passthrough", async () => {
    await openForm({
      ...MIXED,
      passthrough_families: ["claude", "codex", "copilot"],
      budget_key: "****wxyz",
    });
    const reporting = screen.getByTestId("mc-reporting");
    expect(reporting).toHaveTextContent("****wxyz");
    expect(reporting).toHaveTextContent("Not used: every harness uses the passthrough key.");
  });
});

describe("models and test", () => {
  it("says a passthrough harness uses its own model list and keeps Discover for the others", async () => {
    await openForm(MIXED);
    expect(screen.getByTestId("mc-passthrough-models")).toHaveTextContent(
      "Claude and Codex use their own model list",
    );
    expect(screen.getByRole("button", { name: "Discover models" })).toBeEnabled();
    expect(screen.getByTestId("mc-test-group")).toBeInTheDocument();
  });

  it("says Copilot on passthrough needs a model name", async () => {
    await openForm({ ...MIXED, passthrough_families: ["claude", "copilot"] });
    const note = screen.getByTestId("mc-passthrough-models");
    expect(note).toHaveTextContent("Claude uses its own model list");
    expect(note).toHaveTextContent("For Copilot, add at least one model name below");
  });

  it("hides Discover and Test when no harness uses the inference key", async () => {
    await openForm({ ...MIXED, passthrough_families: ["claude", "codex", "copilot"] });
    expect(screen.queryByRole("button", { name: "Discover models" })).toBeNull();
    expect(screen.queryByText(/Discover lists what the gateway serves/)).toBeNull();
    expect(screen.queryByTestId("mc-test-group")).toBeNull();
    expect(screen.getByTestId("mc-discover-unavailable")).toBeInTheDocument();
    // Models are still added by hand.
    expect(screen.getByRole("textbox", { name: "Model ID" })).toBeInTheDocument();
  });

  it("tests with the inference key only, never naming a harness", async () => {
    api.testManagedConnectionModel.mockResolvedValue({
      ok: true,
      api: "chat",
      model: "gpt-6-luna",
      path: "/v1/model-router/chat/completions",
      status: 200,
      reason: "ok",
      output: "hi",
    });
    await openForm({ ...MIXED, models: [{ id: "gpt-6-luna", harnesses: ["copilot"] }] });
    fireEvent.click(screen.getByRole("combobox", { name: "Model to test" }));
    fireEvent.click(await screen.findByRole("option", { name: "gpt-6-luna" }));
    fireEvent.click(screen.getByRole("button", { name: "Send test" }));
    await waitFor(() =>
      expect(api.testManagedConnectionModel).toHaveBeenCalledWith("c1", "gpt-6-luna", "chat"),
    );
  });

  it("offers a test only the models an inference harness uses", async () => {
    await openForm({
      ...MIXED,
      models: [
        { id: "claude-opus-5", harnesses: ["claude"] },
        { id: "gpt-6-luna", harnesses: ["copilot"] },
      ],
    });
    fireEvent.click(screen.getByRole("combobox", { name: "Model to test" }));
    const names = (await screen.findAllByRole("option")).map((option) => option.textContent);
    expect(names).toEqual(["gpt-6-luna"]);
  });

  it("hides reserved gpt-5.6-luna from saved passthrough models and refuses adding it", async () => {
    await openForm({
      ...MIXED,
      passthrough_families: ["claude", "codex", "copilot"],
      models: [
        { id: "openai:gpt-5.6-luna", harnesses: ["copilot"] },
        { id: "openai:GPT-5.6-LUNA", harnesses: ["copilot"] },
        { id: "openai:gpt-5-6-luna", harnesses: ["copilot"] },
        { id: "gpt-6-luna", harnesses: ["copilot"] },
      ],
    });
    expect(screen.getByText("gpt-6-luna")).toBeInTheDocument();
    expect(screen.queryByText("openai:gpt-5.6-luna")).toBeNull();
    expect(screen.queryByText("openai:GPT-5.6-LUNA")).toBeNull();
    expect(screen.queryByText("openai:gpt-5-6-luna")).toBeNull();

    for (const candidate of ["gpt-5.6-luna", "GPT-5-6-LUNA"]) {
      fireEvent.change(screen.getByRole("textbox", { name: "Model ID" }), {
        target: { value: candidate },
      });
      fireEvent.click(screen.getByRole("button", { name: "Add model" }));
      expect(screen.queryByText(candidate)).toBeNull();
    }
  });
});

describe("the connection list", () => {
  it("shows each key's harnesses on one line and the model count, without the key masks", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...MIXED,
        models: [{ id: "claude-opus-5", harnesses: ["claude"] }],
        budget_key: "****wxyz",
      },
    ]);
    renderPage();
    expect(await screen.findByTestId("mc-row-access")).toHaveTextContent(
      "Claude, Codex: your own sign-in · Copilot: Inference API key",
    );
    expect(screen.getByTestId("mc-row-models")).toHaveTextContent(/^1 model added$/);
    expect(screen.queryByText("****1111")).toBeNull();
    expect(screen.queryByText("****wxyz")).toBeNull();
  });

  it("says once that a connection uses the person's own sign-in, and counts no models", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...MIXED, models: [], passthrough_families: ["claude", "codex", "copilot"] },
    ]);
    renderPage();
    expect(await screen.findAllByText(/your own sign-in/)).toHaveLength(1);
    expect(screen.queryByTestId("mc-row-models")).toBeNull();
  });

  it("keeps the model count for a passthrough-only connection that lists models", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...MIXED,
        models: [{ id: "claude-opus-5", harnesses: ["claude"] }],
        passthrough_families: ["claude", "codex", "copilot"],
      },
    ]);
    renderPage();
    expect(await screen.findByTestId("mc-row-models")).toHaveTextContent(/^1 model added$/);
  });
});

describe("a narrow settings page", () => {
  it("lets the dropdowns fill the column and shorten a long choice", async () => {
    const width = window.innerWidth;
    window.innerWidth = 820;
    try {
      await openForm(MIXED);
      for (const button of [harnessesButton(), passthroughButton()]) {
        expect(button).toHaveClass("w-full");
        expect(button.querySelector("span")).toHaveClass("truncate");
      }
      expect(screen.getByTestId("mc-actions").lastElementChild).toHaveTextContent("Save changes");
    } finally {
      window.innerWidth = width;
    }
  });
});
