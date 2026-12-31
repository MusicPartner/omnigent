import { QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ManagedConnection } from "@/lib/connectionsApi";
import { describeTestResult } from "./ManagedConnectionModels";
import { ManagedConnectionsSettings } from "./ManagedConnectionsSettings";
import { ProjectConnectionsSection } from "./ProjectConnectionsSection";

const state = vi.hoisted(() => ({
  isAdmin: false,
  singleUser: false,
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ single_user: state.singleUser }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => state.isAdmin }));

const api = vi.hoisted(() => ({
  listManagedConnections: vi.fn(),
  hasGatewayList: vi.fn(),
  createManagedConnection: vi.fn(),
  updateManagedConnection: vi.fn(),
  deleteManagedConnection: vi.fn(),
  discoverManagedConnectionModels: vi.fn(),
  testManagedConnectionModel: vi.fn(),
  setProjectConnection: vi.fn(),
  clearProjectConnection: vi.fn(),
}));
vi.mock("@/lib/connectionsApi", async (importActual) => ({
  ...(await importActual<Record<string, unknown>>()),
  ...api,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const CONNECTION: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "personal",
  gateway_url: "https://gateway.example.com",
  backend: "generic",
  route: "",
  models: [],
  harnesses: ["claude", "codex"],
  passthrough_families: [],
  api_key: "****abcd",
  passthrough_key: null,
  budget_key: null,
};
const SHARED: ManagedConnection = { ...CONNECTION, id: "c2", name: "Org gateway", scope: "shared" };

function renderWithClient(ui: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>, {
    wrapper: MemoryRouter,
  });
}

beforeEach(() => {
  state.isAdmin = false;
  state.singleUser = false;
  for (const fn of Object.values(api)) fn.mockReset();
  api.listManagedConnections.mockResolvedValue([CONNECTION]);
  api.hasGatewayList.mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  localStorage.clear();
});

describe("ManagedConnectionsSettings", () => {
  it("explains that the operator must configure a cipher when the list route is absent", async () => {
    api.listManagedConnections.mockResolvedValue(null);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("connections-unavailable")).toHaveTextContent(
      /not set up on this server.*OMNIGENT_CREDENTIAL_CIPHER/,
    );
    expect(screen.queryByRole("button", { name: /new connection/i })).toBeNull();
  });

  it("shows an empty state, and the masked key of a listed connection", async () => {
    api.listManagedConnections.mockResolvedValueOnce([]);
    const empty = renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("connections-empty")).toBeInTheDocument();
    empty.unmount();

    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByText("Team gateway")).toBeInTheDocument();
    // Keys are masked on the edit form only, not on the list.
    expect(screen.queryByText("****abcd")).toBeNull();
  });

  it.each([
    [false, true],
    [true, false],
    [null, false],
  ])("says that sessions can use any gateway only without a list (%s)", async (list, said) => {
    api.hasGatewayList.mockResolvedValue(list);
    renderWithClient(<ManagedConnectionsSettings />);
    await screen.findByText("Team gateway");
    await waitFor(() => expect(api.hasGatewayList).toHaveBeenCalled());
    const sentence = "No gateway list is set: sessions can use any https gateway.";
    if (said) expect(await screen.findByText(sentence)).toBeInTheDocument();
    else expect(screen.queryByText(sentence)).toBeNull();
  });

  it("edits without echoing the key, and sends a key only after Replace key", async () => {
    api.updateManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));

    // The stored key is a mask with a Replace action, never an input holding a key.
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
    expect(document.querySelector("#mc-api-key")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1]).not.toHaveProperty("api_key");

    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Replace key" }));
    const input = document.querySelector<HTMLInputElement>("#mc-api-key");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input as HTMLInputElement, { target: { value: "sk-new-key" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(2));
    expect(api.updateManagedConnection.mock.calls[1][1]).toMatchObject({ api_key: "sk-new-key" });
  });

  it("does not limit legacy saved models until the harness switch is on", async () => {
    const legacy = { ...CONNECTION, models: [{ id: "claude-opus-5", harnesses: ["claude"] }] };
    api.listManagedConnections.mockResolvedValue([legacy]);
    api.updateManagedConnection.mockResolvedValue(legacy);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const claude = screen.getByRole("switch", { name: "Limit Claude to selected models" });
    expect(claude).not.toBeChecked();
    expect(
      screen.getByRole("switch", { name: "Limit Codex to selected models" }),
    ).not.toBeChecked();
    fireEvent.click(claude);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1]).toMatchObject({
      model_allowlists: ["claude"],
    });
  });

  it("offers the shared switch to admins only", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    expect(screen.queryByRole("switch", { name: "Shared with everyone" })).toBeNull();
    cleanup();

    state.isAdmin = true;
    api.createManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Org" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    fireEvent.change(document.querySelector("#mc-api-key") as HTMLInputElement, {
      target: { value: "sk-1" },
    });
    fireEvent.click(screen.getByRole("switch", { name: "Shared with everyone" }));
    fireEvent.click(screen.getByRole("button", { name: "Create connection" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0]).toMatchObject({
      shared: true,
      api_key: "sk-1",
    });
  });

  it("offers Copilot as a harness and says what a connection does for it", async () => {
    api.createManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    const harnesses = document.querySelector("#mc-harnesses") as HTMLElement;
    expect(harnesses).toHaveTextContent("Claude, Codex");
    expect(
      screen.getByText(/Copilot means GitHub Copilot, with or without a terminal, and Copilot ACP/),
    ).toBeVisible();
    fireEvent.pointerDown(harnesses, { button: 0, ctrlKey: false });
    fireEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Copilot" }));
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(harnesses).toHaveTextContent("Claude, Codex, Copilot"));
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Team" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    fireEvent.change(document.querySelector("#mc-api-key") as HTMLInputElement, {
      target: { value: "sk-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create connection" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0].harnesses).toContain("copilot");
  });

  it("lets only an admin change a shared connection", async () => {
    api.listManagedConnections.mockResolvedValue([CONNECTION, SHARED]);
    renderWithClient(<ManagedConnectionsSettings />);
    await screen.findByText("Org gateway");
    expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(1);
    cleanup();

    state.isAdmin = true;
    renderWithClient(<ManagedConnectionsSettings />);
    await screen.findByText("Org gateway");
    expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(2);
  });

  it("confirms in a dialog that names the connection before deleting", async () => {
    api.deleteManagedConnection.mockResolvedValue(undefined);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(api.deleteManagedConnection).not.toHaveBeenCalled();
    expect(await screen.findByRole("dialog")).toHaveTextContent("Delete Team gateway?");
    fireEvent.click(screen.getByRole("button", { name: "Delete connection" }));
    await waitFor(() => expect(api.deleteManagedConnection).toHaveBeenCalledWith("c1"));
  });

  it("does not delete when the dialog is cancelled", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.deleteManagedConnection).not.toHaveBeenCalled();
  });

  it("focuses the name of a new connection, and the button that opened the form after", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "New connection" }));
    expect(screen.getByLabelText(/^Name/)).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "New connection" })).toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Edit" })).toHaveFocus();
  });

  it.each([
    [false, "New connection"],
    [true, "Gateway connections"],
  ])("asks before Cancel drops typed text (%s)", async (discard, shown) => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(discard);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "New connection" }));
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: "Mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(confirm).toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: shown })).toBeInTheDocument();
    confirm.mockRestore();
  });

  it("gives focus back to Delete when the question is closed", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    const remove = await screen.findByRole("button", { name: "Delete" });
    fireEvent.click(remove);
    fireEvent.keyDown(await screen.findByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(remove).toHaveFocus());
  });

  it("titles the page and badges each connection's scope", async () => {
    api.listManagedConnections.mockResolvedValue([CONNECTION, SHARED]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(
      screen.getByRole("heading", { level: 1, name: "Model connections" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Gateways that projects can use for their models/)).toBeInTheDocument();
    await screen.findByText("Org gateway");
    expect(screen.getByText("Personal")).toBeInTheDocument();
    expect(screen.getByText("Shared")).toBeInTheDocument();
  });

  it("marks each harness's default model and the automatic picks", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        models: [
          { id: "claude-sonnet-5", harnesses: ["claude"] },
          { id: "claude-haiku-5", harnesses: ["claude"], default: true },
          { id: "gpt-6-luna", harnesses: ["codex"], default: true, auto: true },
        ],
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    expect(screen.getByRole("radio", { name: "Claude default claude-haiku-5" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Claude default claude-sonnet-5" })).not.toBeChecked();
    expect(screen.getByRole("radio", { name: "Codex default gpt-6-luna" })).toBeChecked();
    expect(screen.getByTestId("mc-model-gpt-6-luna")).toHaveTextContent("auto");
    expect(screen.getByTitle("Added automatically from the gateway")).toHaveTextContent("auto");
  });

  it("offers a default only in a harness that uses the model, and names the API", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        models: [
          { id: "claude-haiku-5", harnesses: ["claude"], wire_api: "chat" },
          { id: "gpt-6-luna", harnesses: ["codex"], wire_api: "responses" },
          { id: "unlabelled", harnesses: ["codex"] },
        ],
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    // Codex does not use claude-haiku-5, so it has no default radio for that row.
    expect(screen.queryByRole("radio", { name: "Codex default claude-haiku-5" })).toBeNull();
    expect(
      screen.getByRole("radio", { name: "Claude default claude-haiku-5" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(screen.getByTestId("mc-model-claude-haiku-5")).toHaveTextContent("Chat API");
    expect(screen.getByTestId("mc-model-gpt-6-luna")).toHaveTextContent("Responses API");
    expect(screen.getByTestId("mc-model-unlabelled")).toHaveTextContent("Not reported");
  });

  const openAndDiscover = async (saved: object[], listed: string[], limited: string[] = []) => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, models: saved, model_allowlists: limited },
    ]);
    api.discoverManagedConnectionModels.mockResolvedValue({
      models: listed.map((id) => ({ id, wire_api: "responses", harnesses: ["codex"] })),
      warnings: [],
      unlisted: [],
      suggested_defaults: {},
    });
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const discover = screen.getByRole("button", { name: "Discover models" });
    return async (press: number) => {
      fireEvent.click(discover);
      await waitFor(() => expect(api.discoverManagedConnectionModels).toHaveBeenCalledTimes(press));
      await screen.findByTestId(`mc-model-${listed.at(-1)}`);
      await waitFor(() => expect(discover).toBeEnabled());
    };
  };
  const rowIds = () =>
    screen.getAllByTestId(/^mc-model-(?!table)/).map((row) => row.dataset.testid?.slice(9));
  const summary = () => screen.getByRole("status").textContent || null;
  const remember = (ids: string[]) =>
    localStorage.setItem("omnigent.connectionListedModels.c1", JSON.stringify(ids));
  const codex = (id: string, extra = {}) => ({ id, harnesses: ["codex"], ...extra });

  it.each([
    [["a"], ["a", "b", "c"], "2 new models found, not selected.", ["b", "c"]],
    [["a", "b"], ["a", "b", "c"], "1 new model found, not selected.", ["c"]],
    [["a", "b", "c"], ["a", "b", "c"], null, []],
    [null, ["a", "b", "c"], "2 offered models are not selected.", []],
    [null, ["a", "b"], "1 offered model is not selected.", []],
  ])("marks what is new since %j, listed %j", async (memory, listed, text, marked) => {
    if (memory) remember(memory);
    const press = await openAndDiscover([codex("a")], listed);
    const marks = () =>
      rowIds().filter((id) => within(screen.getByTestId(`mc-model-${id}`)).queryByText("New"));
    await press(1);
    expect([summary(), marks()]).toEqual([text, marked]);
    // The marks stay, and a first time is over: the listing is remembered.
    await press(2);
    expect([summary(), marks()]).toEqual([memory ? text : null, marked]);
  });

  it("says nothing is new when the same unselected models are found on a later visit", async () => {
    const first = await openAndDiscover([codex("a")], ["a", "b"]);
    await first(1);
    cleanup();
    const again = await openAndDiscover([codex("a")], ["a", "b"]);
    await again(2);
    expect(summary()).toBeNull();
    expect(screen.queryByText("New")).toBeNull();
  });

  it("behaves as a first time when the browser storage cannot be read", async () => {
    remember(["a"]);
    const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    const press = await openAndDiscover([codex("a")], ["a", "b"]);
    await press(1);
    expect(summary()).toBe("1 offered model is not selected.");
    expect(screen.queryByText("New")).toBeNull();
    read.mockRestore();
  });

  it.each([
    [
      [codex("a"), codex("old")],
      ["a"],
      "1 model is no longer offered by the gateway; saving removes it. old is selected for Codex.",
      [],
    ],
    [
      [codex("a"), codex("old", { default: true })],
      ["a"],
      "1 model is no longer offered by the gateway; saving removes it. old is the default for Codex; choose another before you save, or the first selected model is used.",
      ["codex"],
    ],
    [
      [codex("old"), codex("older")],
      ["new"],
      "1 new model found, not selected. 2 models are no longer offered by the gateway; saving removes them. " +
        "old is selected for Codex. older is selected for Codex.",
      [],
    ],
    [
      [codex("a"), codex("old", { default: true })],
      ["a"],
      "1 model is no longer offered by the gateway; saving removes it. old is selected for Codex.",
      [],
    ],
  ])(
    "marks what is no longer offered and drops it on save: %#",
    async (saved, listed, text, limited) => {
      api.updateManagedConnection.mockResolvedValue(CONNECTION);
      const press = await openAndDiscover(saved, listed, limited);
      // Only "new" was not listed last time.
      remember(listed.filter((id) => id !== "new"));
      await press(1);
      expect(summary()).toBe(text);
      await press(2);
      expect(summary()).toBe(text);
      const row = screen.getByTestId("mc-model-old");
      expect(row).toHaveTextContent("No longer offered");
      expect(within(row).getByRole("checkbox", { name: "Codex uses old" })).toBeDisabled();
      expect(within(row).queryByRole("radio")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
      const sent = api.updateManagedConnection.mock.calls[0][1].models;
      expect(sent.map((model: { id: string }) => model.id)).not.toContain("old");
    },
  );

  it("sorts by provider and name, and leaves a typed row at the end until discovery", async () => {
    const saved = ["openai:gpt-10", "plain", "azure:b", "openai:GPT-9", "azure:A"];
    const sorted = ["plain", "azure:A", "azure:b", "openai:GPT-9", "openai:gpt-10"];
    const press = await openAndDiscover(
      saved.map((id) => codex(id)),
      [...saved, "azure:c"],
    );
    expect(rowIds()).toEqual(sorted);
    fireEvent.change(screen.getByRole("textbox", { name: /model/i }), {
      target: { value: "azure:0" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Add/ }));
    expect(rowIds()).toEqual([...sorted, "azure:0"]);
    // Typing an id that is already listed moves nothing.
    fireEvent.change(screen.getByRole("textbox", { name: /model/i }), {
      target: { value: "azure:A" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Add/ }));
    expect(rowIds()).toEqual([...sorted, "azure:0"]);
    api.discoverManagedConnectionModels.mockResolvedValue({
      models: [...saved, "azure:c", "azure:0"].map((id) => ({ id, harnesses: ["codex"] })),
      warnings: [],
      unlisted: [],
      suggested_defaults: {},
    });
    await press(1);
    expect(rowIds()).toEqual([
      "plain",
      "azure:0",
      "azure:A",
      "azure:b",
      "azure:c",
      ...sorted.slice(3),
    ]);
  });

  it("discovers models, saves the chosen default and leaves the automatic pick to the server", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        models: [
          { id: "gpt-5-retired", harnesses: ["codex"] },
          { id: "claude-haiku-5", harnesses: ["claude"], default: true, auto: true },
        ],
      },
    ]);
    const model = (id: string, harnesses: ("claude" | "codex")[]) => ({
      id,
      display_name: null,
      provider: null,
      backing_model: null,
      vendor_family: harnesses.includes("claude") ? "anthropic" : "openai",
      wire_api: harnesses.includes("claude") ? "chat" : "responses",
      tools: true,
      vision: null,
      reasoning: null,
      context_window: null,
      unusable: null,
      harnesses,
    });
    api.discoverManagedConnectionModels.mockResolvedValue({
      models: [model("gpt-6-luna", ["codex"]), model("claude-haiku-5", ["claude"])],
      warnings: [],
      unlisted: ["gpt-5-retired"],
      suggested_defaults: {},
    });
    api.updateManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Discover models" }));
    await waitFor(() => expect(api.discoverManagedConnectionModels).toHaveBeenCalledWith("c1"));
    expect(await screen.findByTestId("mc-discovery-summary")).toHaveTextContent("gpt-5-retired");
    fireEvent.click(screen.getByRole("checkbox", { name: "Codex uses gpt-6-luna" }));
    fireEvent.click(screen.getByRole("radio", { name: "Codex default gpt-6-luna" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1].models).toEqual([
      { id: "gpt-6-luna", wire_api: "responses", harnesses: ["codex"], default: true },
    ]);
  });

  it("tests a chosen model only on Send test, over Claude Code's API for a Claude model", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, models: [{ id: "claude-haiku-5", harnesses: ["claude"] }] },
    ]);
    api.testManagedConnectionModel.mockResolvedValue({
      ok: false,
      api: "messages",
      model: "claude-haiku-5",
      path: "/v1/messages",
      status: 404,
      reason: "not_served",
      error: "no route",
    });
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    expect(screen.getByTestId("mc-test")).toHaveTextContent(/may cost tokens/);
    expect(screen.getByRole("button", { name: "Send test" })).toBeDisabled();
    fireEvent.click(screen.getByRole("combobox", { name: "Model to test" }));
    fireEvent.click(await screen.findByRole("option", { name: "claude-haiku-5" }));
    expect(api.testManagedConnectionModel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send test" }));
    await waitFor(() =>
      expect(api.testManagedConnectionModel).toHaveBeenCalledWith(
        "c1",
        "claude-haiku-5",
        "messages",
      ),
    );
    expect(await screen.findByTestId("model-test-result")).toHaveTextContent(
      /does not exist on the gateway: \/v1\/messages.*Claude Code cannot use this route/,
    );
  });

  it("shows the backend by its display name, not its stored id", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, backend: "litellm", base_url: "https://gateway.example.com" },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("mc-row-url")).toHaveTextContent(
      /^LiteLLM · https:\/\/gateway\.example\.com$/,
    );
  });

  it("marks the automatic-model warning with an icon, not colour alone", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        auto_models: {
          status: "failed",
          message: "unreachable",
          families: ["codex"],
          checked_at: 1,
        },
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    const warning = (await screen.findByText(/^No model for Codex could/)).closest("p");
    expect(warning?.querySelector("svg")).not.toBeNull();
    expect(warning).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
  });

  it("offers to load the list again when it could not be loaded, without the server's text", async () => {
    api.listManagedConnections.mockRejectedValueOnce(new Error("503 upstream timed out"));
    api.listManagedConnections.mockResolvedValue([CONNECTION]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load model connections.");
    expect(screen.queryByText(/503/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Team gateway")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says beside Create why it is off, and once that models need a saved connection", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    const create = screen.getByRole("button", { name: "Create connection" });
    expect(create).toBeDisabled();
    expect(create).toHaveAccessibleDescription(/\w/);
    expect(screen.getAllByText(/^Save the connection to look up/)).toHaveLength(1);
  });

  it("names the two keys on the form, not on the list", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, budget_key: "****wxyz" }]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByTestId("mc-row-models")).toHaveTextContent("no models");
    expect(screen.queryByText("****wxyz")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****abcd");
    const keys = screen.getByTestId("mc-keys");
    expect(keys).toHaveTextContent(/Inference API key.*Used by Claude, Codex/);
    // A generic gateway has no use for a reporting key: the form does not ask for one.
    expect(screen.queryByTestId("mc-reporting")).toBeNull();
    for (const title of ["Connection", "Keys", "Models", "Test"]) {
      expect(screen.getByRole("heading", { level: 2, name: title })).toBeInTheDocument();
    }
  });

  it("prefills the Archestra model router and sends an agent ID as its route", async () => {
    api.createManagedConnection.mockResolvedValue(CONNECTION);
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Archestra" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: "https://gateway.example.com" },
    });
    expect(document.querySelector("#mc-agent")).toBeNull();
    fireEvent.click(screen.getByRole("combobox", { name: "Backend" }));
    fireEvent.click(await screen.findByRole("option", { name: "Archestra" }));
    expect(document.querySelector("#mc-route")).toHaveValue("/v1/model-router");
    fireEvent.change(document.querySelector("#mc-agent") as HTMLInputElement, {
      target: { value: "agent-7" },
    });
    expect(screen.getByTestId("mc-inference-url")).toHaveTextContent(
      "https://gateway.example.com/v1/model-router/agent-7",
    );
    fireEvent.change(document.querySelector("#mc-api-key") as HTMLInputElement, {
      target: { value: "sk-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create connection" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.createManagedConnection.mock.calls[0][0]).toMatchObject({
      backend: "archestra",
      route: "/v1/model-router/agent-7",
    });
  });

  it("names the backends and points a gateway that has its own away from Generic", async () => {
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    expect(screen.getByTestId("mc-backend-hint")).toHaveTextContent(/LiteLLM or Archestra/);

    fireEvent.click(screen.getByRole("combobox", { name: "Backend" }));
    const names = (await screen.findAllByRole("option")).map((option) => option.textContent);
    expect(names).toEqual(["Generic", "LiteLLM", "Archestra"]);
    fireEvent.click(screen.getByRole("option", { name: "LiteLLM" }));
    expect(screen.queryByTestId("mc-backend-hint")).toBeNull();
  });

  it("shows the gateway's rejection from Discover and holds Discover until a route change is saved", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, backend: "archestra" }]);
    const rejection =
      "The gateway rejected the inference API key (HTTP 401). Use an Archestra virtual chat key with a provider or subscription added to it. Personal API keys don't work here. Gateway said: Model router requests require a mapped virtual API key.";
    api.discoverManagedConnectionModels.mockRejectedValue(new Error(rejection));
    renderWithClient(<ManagedConnectionsSettings />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Discover models" }));
    expect(await screen.findByTestId("mc-discover-error")).toHaveTextContent(rejection);

    fireEvent.change(document.querySelector("#mc-agent") as HTMLInputElement, {
      target: { value: "agent-7" },
    });
    expect(screen.getByRole("button", { name: "Discover models" })).toBeDisabled();
    expect(screen.getAllByText(/^Save your changes to look up and test models/)).toHaveLength(1);
  });

  it("says when a harness has no automatic model and runs on its own default", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        auto_models: {
          status: "failed",
          message: "The gateway is unreachable (ConnectError)",
          families: ["codex"],
          checked_at: 1,
        },
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    const stem = "No model for Codex could be read from the gateway, so Codex uses its own default";
    expect(
      await screen.findByText(`${stem}. Edit the connection and add a model to choose one.`),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByTestId("mc-auto-status")).toHaveTextContent(
      `${stem}. Add a model below to choose one.`,
    );
  });

  it("names every harness without an automatic model, by display name, in one sentence", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        auto_models: {
          status: "failed",
          // A stored message can list families this connection lacks; the sentence must not.
          message: "The gateway lists no suitable model for claude, codex, copilot",
          families: ["claude", "codex"],
          checked_at: 1,
        },
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    const stem =
      "No model for Claude and Codex could be read from the gateway, so they use their own defaults";
    expect(
      await screen.findByText(`${stem}. Edit the connection and add a model to choose one.`),
    ).toBeInTheDocument();
    expect(screen.queryByText(/copilot/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByTestId("mc-auto-status")).toHaveTextContent(
      `${stem}. Add a model below to choose one.`,
    );
  });

  it("drops a passthrough harness from the automatic-model sentence", async () => {
    api.listManagedConnections.mockResolvedValue([
      {
        ...CONNECTION,
        passthrough_families: ["claude"],
        auto_models: {
          status: "failed",
          message: "The gateway is unreachable (ConnectError)",
          families: ["claude", "codex"],
          checked_at: 1,
        },
      },
    ]);
    renderWithClient(<ManagedConnectionsSettings />);
    expect(await screen.findByText(/^No model for Codex could/)).toBeInTheDocument();
    expect(screen.queryByText(/No model for Claude/)).toBeNull();
  });
});

describe("describeTestResult", () => {
  const failed = {
    ok: false,
    api: "chat" as const,
    model: "openai:gpt-6-luna",
    path: "/v1/model-router/chat/completions",
    status: 401,
    reason: "auth" as const,
    error: "Model router requests require a mapped virtual API key.",
  };

  it("names the inference key, adds the Archestra key hint and quotes the gateway", () => {
    expect(describeTestResult(failed, "archestra")).toBe(
      "The gateway rejected the inference API key (HTTP 401). Use an Archestra virtual " +
        "chat key with a provider or subscription added to it. Personal API keys don't work " +
        "here. Gateway said: Model router " +
        "requests require a mapped virtual API key.",
    );
    expect(describeTestResult(failed, "generic")).not.toMatch(/Archestra/);
  });

  it("says Claude needs an Anthropic route when the Archestra router has no Messages API", () => {
    const notServed = {
      ...failed,
      api: "messages" as const,
      path: "/v1/model-router/v1/messages",
      status: 404,
      reason: "not_served" as const,
      error: undefined,
    };
    expect(describeTestResult(notServed, "archestra")).toBe(
      "This route does not serve the Anthropic Messages API that Claude Code needs; Claude " +
        "needs a route such as /v1/anthropic with a key mapped to an Anthropic provider " +
        "(/v1/model-router/v1/messages).",
    );
  });

  it("shows the unreachable origin as the server names it", () => {
    const unreachable = {
      ...failed,
      status: null,
      reason: "unreachable" as const,
      error: "Cannot reach https://gateway.example.com (ConnectError)",
    };
    expect(describeTestResult(unreachable, "generic")).toBe(unreachable.error);
  });
});

/** The section of a project whose stored config is `config`. */
function SectionWithSave({ projectId, config }: { projectId: string | null; config: object }) {
  const client = useQueryClient();
  useState(() => client.setQueryData(["project-config", projectId], config));
  return <ProjectConnectionsSection projectId={projectId} />;
}

function renderSection(projectId: string | null, config: object) {
  return renderWithClient(<SectionWithSave projectId={projectId} config={config} />);
}

const sectionSave = () => screen.getByRole("button", { name: "Save connections" });

async function chooseSource(family: "claude" | "codex", option: string) {
  const block = await screen.findByTestId(`project-connection-${family}`);
  fireEvent.click(block.querySelector("[role=combobox]") as HTMLElement);
  fireEvent.click(await screen.findByRole("option", { name: option }));
}

/** Picks Managed connection for the family, then the named connection. */
async function pickManaged(family: "claude" | "codex", label: string, connection: RegExp) {
  await chooseSource(family, "Model connection");
  fireEvent.click(screen.getByRole("combobox", { name: `${label} model connection` }));
  fireEvent.click(await screen.findByRole("option", { name: connection }));
}

describe("ProjectConnectionsSection", () => {
  const hostConfig = (enforce: boolean) => ({
    connections: { codex: { source: "harness-native", codex_profile: "team-a", enforce } },
  });
  const config = hostConfig(true);

  it("renders nothing without a stored project", () => {
    renderSection(null, {});
    expect(screen.queryByTestId("project-connections")).toBeNull();
  });

  it("shows the current binding for each family and no per-harness Save", async () => {
    renderSection("p1", config);
    expect(await screen.findByTestId("project-connection-codex-current")).toHaveTextContent(
      "No longer supported",
    );
    expect(screen.getByTestId("project-connection-claude-current")).toHaveTextContent(
      "No connection",
    );
    expect(screen.queryByRole("button", { name: /^Save (Claude|Codex)$/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /^Save/ })).toHaveLength(1);
    expect(sectionSave()).toBeDisabled();
  });

  const managedConfig = {
    connections: { claude: { source: "managed", connection_id: "c1", enforce: true } },
  };

  it("shows a managed binding once, by the connection's name, with the way to it", async () => {
    api.listManagedConnections.mockResolvedValue([CONNECTION]);
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    const claude = within(await screen.findByTestId("project-connection-claude"));
    expect(claude.getAllByText(/Team gateway/)).toHaveLength(1);
    expect(claude.queryByTestId("project-connection-claude-current")).toBeNull();
    expect(claude.getByText(/this connection's models and key/)).toBeInTheDocument();
    expect(claude.getByRole("link", { name: "View connection" })).toHaveAttribute(
      "href",
      "/settings/connections#connection-c1",
    );
  });

  it("does not say that a harness on its own sign-in uses the connection's models", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, passthrough_families: ["claude"] },
    ]);
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    const claude = await screen.findByTestId("project-connection-claude");
    expect(claude).toHaveTextContent("your own sign-in");
    expect(claude).toHaveTextContent("agent can read the key");
    expect(claude).not.toHaveTextContent("models and key");
  });

  it.each([
    ["was deleted", []],
    ["no longer allows the harness", [{ ...CONNECTION, harnesses: ["codex"] }]],
  ])("says that the chosen connection can't be used when it %s", async (_, connections) => {
    api.listManagedConnections.mockResolvedValue(connections);
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    const claude = within(await screen.findByTestId("project-connection-claude"));
    expect(claude.getByText(/can't be used for Claude any more/)).toBeInTheDocument();
    expect(claude.queryByRole("link", { name: "View connection" })).toBeNull();
  });

  it("shows no choices while the connections load", () => {
    api.listManagedConnections.mockReturnValue(new Promise(() => {}));
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    expect(screen.getByText(/^Loading connections/)).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(/No model connection allows/)).toBeNull();
  });

  it("says when the connections could not be loaded, saves none, and loads them again", async () => {
    api.listManagedConnections.mockRejectedValueOnce(new Error("503 upstream timed out"));
    api.listManagedConnections.mockResolvedValue([CONNECTION]);
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load model connections.");
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(/No model connection allows|503/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Save connections" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("project-connection-claude")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    [true, "New Codex sessions can't start."],
    [false, "New Codex sessions use the sign-in of their host."],
  ])(
    "explains a stored harness configuration (enforce %s) and keeps it on Save",
    async (enforce, text) => {
      renderSection("p1", hostConfig(enforce));
      const codex = await screen.findByTestId("project-connection-codex");
      expect(within(codex).getAllByText(/no longer supported/i)).toHaveLength(1);
      expect(codex).toHaveTextContent(text);
      expect(codex.querySelector("[role=switch]")).toBeNull();
      expect(sectionSave()).toBeDisabled();
    },
  );

  it("replaces a stored harness configuration, unless it is chosen again", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, harnesses: ["codex"] }]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={config} />);
    await pickManaged("codex", "Codex", /Team gateway/);
    await chooseSource("codex", "Harness configuration");
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    expect(api.setProjectConnection).not.toHaveBeenCalled();

    await pickManaged("codex", "Codex", /Team gateway/);
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() =>
      expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "codex", {
        source: "managed",
        connection_id: "c1",
        enforce: true,
      }),
    );
  });

  it("saves nothing until Save, then writes only the families that changed", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, harnesses: ["claude"] }]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await pickManaged("claude", "Claude", /Team gateway/);
    expect(api.setProjectConnection).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() => expect(api.setProjectConnection).toHaveBeenCalledTimes(1));
    expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "claude", {
      source: "managed",
      connection_id: "c1",
      enforce: true,
    });
    expect(api.clearProjectConnection).not.toHaveBeenCalled();
  });

  it("clears a binding by choosing None and saving", async () => {
    api.clearProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={config} />);
    await chooseSource("codex", "None");
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() => expect(api.clearProjectConnection).toHaveBeenCalledWith("p1", "codex"));
    expect(api.setProjectConnection).not.toHaveBeenCalled();
  });

  it("blocks Save while an edited binding is incomplete", async () => {
    api.listManagedConnections.mockResolvedValue([]);
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await chooseSource("claude", "Model connection");
    expect(screen.getByRole("button", { name: "Save connections" })).toBeDisabled();
    expect(screen.getByText(/No model connection allows Claude/)).toBeInTheDocument();
    // Codex, which chose no connection, has nothing to be told.
    expect(screen.queryByText(/No model connection allows Codex/)).toBeNull();
  });

  it("binds a managed connection that allows the family", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...CONNECTION, harnesses: ["claude"] },
      { ...SHARED, harnesses: ["codex"] },
    ]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    await chooseSource("codex", "Model connection");
    fireEvent.click(screen.getByRole("combobox", { name: "Codex model connection" }));
    // Only the connection that allows Codex is offered.
    expect(screen.queryByRole("option", { name: /Team gateway/ })).toBeNull();
    fireEvent.click(await screen.findByRole("option", { name: /Org gateway/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() =>
      expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "codex", {
        source: "managed",
        connection_id: "c2",
        enforce: true,
      }),
    );
  });

  it("binds Copilot only to a managed connection and explains the sign-in fallback", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...CONNECTION, harnesses: ["copilot"] }]);
    api.setProjectConnection.mockResolvedValue({ id: "p1", name: "P", config: {} });
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    expect(await screen.findByTestId("project-connection-copilot-note")).toHaveTextContent(
      /GitHub sign-in/,
    );
    const copilot = screen.getByTestId("project-connection-copilot");
    fireEvent.click(copilot.querySelector("[role=combobox]") as HTMLElement);
    const managed = await screen.findByRole("option", { name: "Model connection" });
    expect(screen.queryByRole("option", { name: /Harness configuration/ })).toBeNull();
    fireEvent.click(managed);
    fireEvent.click(screen.getByRole("combobox", { name: "Copilot model connection" }));
    fireEvent.click(await screen.findByRole("option", { name: /Team gateway/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save connections" }));
    await waitFor(() =>
      expect(api.setProjectConnection).toHaveBeenCalledWith("p1", "copilot", {
        source: "managed",
        connection_id: "c1",
        enforce: true,
      }),
    );
  });

  it("offers no managed choice when the server has no cipher", async () => {
    api.listManagedConnections.mockResolvedValue(null);
    renderWithClient(<SectionWithSave projectId="p1" config={{}} />);
    const claude = await screen.findByTestId("project-connection-claude");
    fireEvent.click(claude.querySelector("[role=combobox]") as HTMLElement);
    await screen.findByRole("option", { name: "None" });
    expect(screen.queryByRole("option", { name: "Model connection" })).toBeNull();
  });

  it("sends a person to the administrator when the server lost its connections", async () => {
    api.listManagedConnections.mockResolvedValue(null);
    renderWithClient(<SectionWithSave projectId="p1" config={managedConfig} />);
    const claude = await screen.findByTestId("project-connection-claude");
    expect(claude).toHaveTextContent("not set up on this server");
    expect(claude).not.toHaveTextContent("No model connection allows");
  });
});
