// The universal Access block, the keys it asks for, the models that follow it, the optional
// reporting area and the "Your keys" section of Settings > Connections.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SERVER_CAPABILITIES } from "@/lib/connectionCapabilitiesFixture";
import type { ConnectionCapabilities, ManagedConnection, PersonKey } from "@/lib/connectionsApi";
import { ManagedConnectionsSettings } from "./ManagedConnectionsSettings";

vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ features: { project_connections: true }, single_user: false }),
}));
vi.mock("@/hooks/useIsAdmin", () => ({ useIsAdmin: () => true }));

const api = vi.hoisted(() => ({
  listManagedConnections: vi.fn(),
  getConnectionCapabilities: vi.fn(),
  listPersonKeys: vi.fn(),
  setPersonKey: vi.fn(),
  deletePersonKey: vi.fn(),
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

const ORIGIN = "https://gateway.example.com";
const MIXED: ManagedConnection = {
  id: "c1",
  name: "Team gateway",
  scope: "shared",
  gateway_url: ORIGIN,
  gateway_origin: ORIGIN,
  backend: "archestra",
  route: "",
  models: [{ id: "claude-opus-5", harnesses: ["claude"] }],
  harnesses: ["claude", "codex", "copilot"],
  api_key: "****abcd",
  api_key_kind: "inference",
  budget_key: null,
  auth_mode: "virtual_key",
  access: { claude: "own_login", codex: "connection_key", copilot: "personal_key" },
};
const PERSONAL_ONLY: ManagedConnection = {
  ...MIXED,
  id: "c2",
  name: "Subscriptions",
  api_key: null,
  models: [],
  access: { claude: "own_login", codex: "personal_key", copilot: "personal_key" },
};
const STORED_FORM: ManagedConnection = {
  ...MIXED,
  id: "c3",
  name: "My Claude",
  scope: "personal",
  harnesses: ["claude"],
  api_key: "****wxyz",
  api_key_kind: "passthrough",
  auth_mode: "subscription_passthrough",
  access: { claude: "own_login" },
};
const COPILOT_KEY: PersonKey = {
  id: "k-copilot",
  gateway_origin: ORIGIN,
  kind: "personal_chat",
  family: "copilot",
  key: "****9999",
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ManagedConnectionsSettings />
    </QueryClientProvider>,
  );
}

async function edit(name: string) {
  const row = (await screen.findByText(name)).closest("li") as HTMLElement;
  fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
}

async function options(trigger: HTMLElement): Promise<string[]> {
  fireEvent.click(trigger);
  const found = (await screen.findAllByRole("option")).map((option) => option.textContent ?? "");
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("option")).toBeNull());
  return found;
}

async function choose(trigger: HTMLElement, option: string) {
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("option", { name: option }));
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.listManagedConnections.mockResolvedValue([MIXED]);
  api.getConnectionCapabilities.mockResolvedValue(SERVER_CAPABILITIES);
  api.listPersonKeys.mockResolvedValue([]);
});
afterEach(cleanup);

describe("the connection list", () => {
  it("shows each harness's access and the key a connection holds", async () => {
    api.listManagedConnections.mockResolvedValue([MIXED, PERSONAL_ONLY, STORED_FORM]);
    renderPage();
    const mixed = (await screen.findByText("Team gateway")).closest("li") as HTMLElement;
    expect(within(mixed).getByTestId("mc-row-access")).toHaveTextContent(
      "Claude: own login · Codex: connection key · Copilot: personal chat key",
    );
    expect(within(mixed).getByTestId("mc-row-keys")).toHaveTextContent(
      "Inference API key ****abcd",
    );
    const keyless = screen.getByText("Subscriptions").closest("li") as HTMLElement;
    expect(within(keyless).getByTestId("mc-row-keys")).toHaveTextContent("no connection key");
    // A stored subscription connection's key is its owner's passthrough key.
    const stored = screen.getByText("My Claude").closest("li") as HTMLElement;
    expect(within(stored).getByTestId("mc-row-keys")).toHaveTextContent("Passthrough key ****wxyz");
    expect(within(stored).getByTestId("mc-row-keys")).not.toHaveTextContent("Inference API key");
  });

  it("shows loading, then an error from either request", async () => {
    let fail: (reason: Error) => void = () => {};
    api.getConnectionCapabilities.mockReturnValue(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    renderPage();
    expect(await screen.findByTestId("connections-loading")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /new connection/i })).toBeNull();
    fail(new Error("The server is restarting"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The server is restarting");
    expect(screen.queryByTestId("your-keys")).toBeNull();
  });
});

describe("the Access block", () => {
  it("has one row per harness the server lists, with only the modes it allows", async () => {
    renderPage();
    await edit("Team gateway");
    const access = screen.getByTestId("mc-access");
    expect(within(access).getAllByRole("listitem")).toHaveLength(3);
    expect(await options(screen.getByRole("combobox", { name: "Claude access" }))).toEqual([
      "Connection key",
      "Own login",
      "Personal chat key",
    ]);
    // Copilot cannot forward its sign-in: the server does not offer own login for it.
    expect(await options(screen.getByRole("combobox", { name: "Copilot access" }))).toEqual([
      "Connection key",
      "Personal chat key",
    ]);
    // Each select has its own harness's hint for the chosen mode.
    expect(screen.getByTestId("mc-access-hint-claude")).toHaveTextContent(
      /Claude keeps each person's own login/,
    );
    expect(screen.getByTestId("mc-access-hint-codex")).toHaveTextContent(
      "Codex sends this connection's Inference API key.",
    );
    expect(screen.getByTestId("mc-access-hint-copilot")).toHaveTextContent(
      /Copilot sends each person's personal chat key.*GitHub Copilot subscription/,
    );
    expect(screen.getByTestId("mc-access-hint-codex")).not.toHaveTextContent(/Anthropic/);
  });

  it("renders a harness and the modes only the server knows", async () => {
    const more: ConnectionCapabilities = {
      ...SERVER_CAPABILITIES,
      families: [...SERVER_CAPABILITIES.families, { id: "gemini" as never, label: "Gemini" }],
      backends: {
        ...SERVER_CAPABILITIES.backends,
        archestra: {
          ...SERVER_CAPABILITIES.backends.archestra,
          ["gemini" as never]: ["connection_key", "personal_key"],
        },
      },
    };
    api.getConnectionCapabilities.mockResolvedValue(more);
    renderPage();
    await edit("Team gateway");
    expect(screen.getByTestId("mc-access-hint-gemini")).toHaveTextContent("Not served");
    fireEvent.click(screen.getByRole("checkbox", { name: "Gemini" }));
    expect(await options(screen.getByRole("combobox", { name: "Gemini access" }))).toEqual([
      "Connection key",
      "Personal chat key",
    ]);
  });

  it("offers a generic gateway the connection key only", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...MIXED, backend: "generic", access: { claude: "connection_key" }, harnesses: ["claude"] },
    ]);
    renderPage();
    await edit("Team gateway");
    expect(await options(screen.getByRole("combobox", { name: "Claude access" }))).toEqual([
      "Connection key",
    ]);
  });

  it("saves a changed mode as the whole access mapping", async () => {
    api.updateManagedConnection.mockResolvedValue(MIXED);
    renderPage();
    await edit("Team gateway");
    await choose(screen.getByRole("combobox", { name: "Codex access" }), "Personal chat key");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.updateManagedConnection).toHaveBeenCalledTimes(1));
    expect(api.updateManagedConnection.mock.calls[0][1].access).toEqual({
      claude: "own_login",
      codex: "personal_key",
      copilot: "personal_key",
    });
  });

  it("keeps the actions as the last element of the form", async () => {
    renderPage();
    await edit("Team gateway");
    const form = screen.getByTestId("managed-connection-form");
    expect(form.lastElementChild).toBe(screen.getByTestId("mc-actions"));
    const groups = [...form.querySelectorAll("h2")].map((heading) => heading.textContent);
    expect(groups).toEqual(["Connection", "Access", "Keys", "Models", "Test"]);
  });
});

describe("the connection's keys", () => {
  it("asks for the Inference API key only while a harness uses it", async () => {
    api.createManagedConnection.mockResolvedValue(MIXED);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /new connection/i }));
    fireEvent.change(document.querySelector("#mc-name") as HTMLInputElement, {
      target: { value: "Subs" },
    });
    fireEvent.change(document.querySelector("#mc-url") as HTMLInputElement, {
      target: { value: ORIGIN },
    });
    await choose(screen.getByRole("combobox", { name: "Backend" }), "archestra");
    expect(document.querySelector("#mc-api-key")).not.toBeNull();
    expect(screen.getByTestId("mc-keys")).toHaveTextContent(/Claude, Codex sessions/);
    expect(screen.getByRole("button", { name: "Create connection" })).toBeDisabled();
    await choose(screen.getByRole("combobox", { name: "Claude access" }), "Own login");
    expect(screen.getByTestId("mc-keys")).toHaveTextContent(/Codex sessions/);
    await choose(screen.getByRole("combobox", { name: "Codex access" }), "Personal chat key");
    // No harness on the connection key: no field, and nothing required.
    expect(document.querySelector("#mc-api-key")).toBeNull();
    expect(screen.getByTestId("mc-no-connection-key")).toHaveTextContent(/stores no Inference/);
    fireEvent.click(screen.getByRole("button", { name: "Create connection" }));
    await waitFor(() => expect(api.createManagedConnection).toHaveBeenCalledTimes(1));
    const body = api.createManagedConnection.mock.calls[0][0];
    expect(body).not.toHaveProperty("api_key");
    expect(body.access).toEqual({ claude: "own_login", codex: "personal_key" });
  });

  it("labels a stored subscription connection's key as a passthrough key", async () => {
    api.listManagedConnections.mockResolvedValue([STORED_FORM]);
    renderPage();
    await edit("My Claude");
    const keys = screen.getByTestId("mc-keys");
    expect(keys).toHaveTextContent(/Passthrough key.*identifies you to Archestra/);
    expect(keys).not.toHaveTextContent("Inference API key");
    expect(screen.getByTestId("mc-api-key-masked")).toHaveTextContent("****wxyz");
    expect(screen.getByTestId("mc-access-hint-claude")).toHaveTextContent(
      /this connection stores your own passthrough key/,
    );
  });
});

describe("usage reporting", () => {
  it("is an optional, collapsed area on Archestra and names a stored key", async () => {
    api.listManagedConnections.mockResolvedValue([{ ...MIXED, budget_key: "****rrrr" }]);
    renderPage();
    await edit("Team gateway");
    const reporting = screen.getByTestId("mc-reporting") as HTMLDetailsElement;
    expect(reporting.open).toBe(false);
    expect(within(reporting).getByText(/Usage reporting \(optional\)/)).toBeInTheDocument();
    expect(reporting.querySelector("summary")).toHaveTextContent("Reporting API key ****rrrr");
    expect(reporting).toHaveTextContent(/Archestra personal platform API key/);
    // It is not next to the required key.
    expect(screen.getByTestId("mc-keys")).not.toHaveTextContent("Reporting API key");
  });

  it.each<[string, Partial<ManagedConnection>]>([
    ["a generic gateway", { backend: "generic", access: {} }],
    [
      "LiteLLM with no harness on the connection key",
      { backend: "litellm", api_key: null, access: PERSONAL_ONLY.access },
    ],
    ["every harness on own login", { harnesses: ["claude"], api_key: null }],
  ])("is hidden for %s, where nothing reads it", async (_name, fields) => {
    api.listManagedConnections.mockResolvedValue([{ ...MIXED, ...fields }]);
    renderPage();
    await edit("Team gateway");
    expect(screen.getByTestId("managed-connection-form")).toBeInTheDocument();
    expect(screen.queryByTestId("mc-reporting")).toBeNull();
  });
});

describe("models follow the access", () => {
  const model = (id: string, harnesses: ManagedConnection["harnesses"]) => ({
    id,
    display_name: null,
    provider: null,
    backing_model: null,
    vendor_family: "openai" as const,
    wire_api: "responses" as const,
    tools: null,
    vision: null,
    reasoning: null,
    context_window: null,
    unusable: null,
    harnesses,
  });

  it("says per harness which key lists its models, or why none can", async () => {
    renderPage();
    await edit("Team gateway");
    expect(screen.getByTestId("mc-model-source-claude")).toHaveTextContent(
      /Own login.*cannot be listed or tested here.*by hand/,
    );
    expect(screen.getByTestId("mc-model-source-codex")).toHaveTextContent(
      /Connection key.*connection's Inference API key/,
    );
    expect(screen.getByTestId("mc-model-source-copilot")).toHaveTextContent(
      /Personal chat key.*you have none for this gateway.*Your keys/,
    );
  });

  it("offers a discovered model only to the harness whose key listed it", async () => {
    api.listPersonKeys.mockResolvedValue([COPILOT_KEY]);
    api.discoverManagedConnectionModels.mockResolvedValue({
      models: [model("openai:gpt-6-luna", ["codex"]), model("github-copilot:gpt-6", ["copilot"])],
      warnings: [],
      unlisted: [],
      suggested_defaults: {},
      sources: [
        {
          family: "claude",
          access: "own_login",
          key: null,
          status: "own_login",
          message: "No list for Claude.",
        },
        {
          family: "codex",
          access: "connection_key",
          key: "connection",
          status: "ok",
          message: "Listed with the connection's inference API key.",
        },
        {
          family: "copilot",
          access: "personal_key",
          key: "personal",
          status: "ok",
          message: "Listed with your personal chat key for Copilot.",
        },
      ],
    });
    renderPage();
    await edit("Team gateway");
    await waitFor(() =>
      expect(screen.getByTestId("mc-model-source-copilot")).toHaveTextContent("****9999"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Discover models" }));
    // The form says which key listed each harness.
    await waitFor(() =>
      expect(screen.getByTestId("mc-model-source-copilot")).toHaveTextContent(
        "Listed with your personal chat key for Copilot.",
      ),
    );
    // The connection key's model cannot be chosen for Copilot, nor Copilot's for Codex.
    expect(screen.getByRole("checkbox", { name: "Copilot uses openai:gpt-6-luna" })).toBeDisabled();
    expect(
      screen.getByRole("checkbox", { name: "Codex uses github-copilot:gpt-6" }),
    ).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Codex uses openai:gpt-6-luna" })).toBeEnabled();
    // Claude was not listed: its hand-added model stays, and any model can be named by hand.
    expect(screen.getByTestId("mc-model-claude-opus-5")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Claude uses openai:gpt-6-luna" })).toBeEnabled();
    expect(screen.queryByTestId("mc-unlisted")).toBeNull();
  });

  it("hides Discover and holds Test when the viewer has no key for any harness", async () => {
    api.listManagedConnections.mockResolvedValue([
      { ...PERSONAL_ONLY, models: [{ id: "claude-opus-5", harnesses: ["claude"] }] },
    ]);
    renderPage();
    await edit("Subscriptions");
    expect(screen.queryByRole("button", { name: "Discover models" })).toBeNull();
    expect(screen.getByTestId("mc-discover-unavailable")).toHaveTextContent(/by hand/);
    await choose(screen.getByRole("combobox", { name: "Model to test" }), "claude-opus-5");
    expect(screen.getByRole("button", { name: "Send test" })).toBeDisabled();
    // Models can still be listed by hand.
    fireEvent.change(screen.getByRole("textbox", { name: "Model id" }), {
      target: { value: "gpt-6-luna" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add model" }));
    expect(screen.getByTestId("mc-model-gpt-6-luna")).toBeInTheDocument();
  });

  it("tests as a harness with that harness's key and says which key was used", async () => {
    api.listPersonKeys.mockResolvedValue([COPILOT_KEY]);
    api.listManagedConnections.mockResolvedValue([
      { ...MIXED, models: [{ id: "github-copilot:gpt-6", harnesses: ["copilot"] }] },
    ]);
    api.testManagedConnectionModel.mockResolvedValue({
      ok: true,
      api: "responses",
      model: "github-copilot:gpt-6",
      path: "/v1/model-router/responses",
      status: 200,
      reason: "ok",
      output: "OK",
      key: "personal",
      family: "copilot",
    });
    renderPage();
    await edit("Team gateway");
    await waitFor(() =>
      expect(screen.getByTestId("mc-model-source-copilot")).toHaveTextContent("****9999"),
    );
    await choose(screen.getByRole("combobox", { name: "Model to test" }), "github-copilot:gpt-6");
    // The model's own harness is chosen, with its key named before the test is sent.
    expect(screen.getByTestId("mc-test-key")).toHaveTextContent(
      "Copilot is listed and tested with your personal chat key ****9999.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Send test" }));
    await waitFor(() =>
      expect(api.testManagedConnectionModel).toHaveBeenCalledWith(
        "c1",
        "github-copilot:gpt-6",
        "chat",
        "copilot",
      ),
    );
    expect(await screen.findByTestId("model-test-result")).toHaveTextContent(
      "Tested with your personal chat key. The model answered: OK",
    );
    // A harness on own login cannot be tested from the server.
    await choose(screen.getByRole("combobox", { name: "Harness to test as" }), "Claude");
    expect(screen.getByRole("button", { name: "Send test" })).toBeDisabled();
    expect(screen.getByTestId("mc-test-key")).toHaveTextContent(/cannot be listed or tested here/);
  });
});

describe("Your keys", () => {
  it("has one key field per harness that needs one, and says what is missing", async () => {
    api.listPersonKeys.mockResolvedValue([COPILOT_KEY]);
    api.setPersonKey.mockResolvedValue({ ...COPILOT_KEY, family: "claude", kind: "passthrough" });
    renderPage();
    const keys = await screen.findByTestId("your-keys");
    expect(within(keys).getByRole("heading", { level: 2, name: "Your keys" })).toBeInTheDocument();
    const claude = await screen.findByTestId(`person-key-${ORIGIN}-claude-passthrough`);
    expect(claude).toHaveTextContent("Claude passthrough key");
    expect(within(claude).getByTestId("person-key-missing")).toHaveTextContent(
      /Team gateway runs Claude on your own login.*sessions are refused/,
    );
    const copilot = screen.getByTestId(`person-key-${ORIGIN}-copilot-personal_chat`);
    expect(copilot).toHaveTextContent("Copilot personal chat key");
    expect(copilot).toHaveTextContent("****9999");
    expect(within(copilot).queryByTestId("person-key-missing")).toBeNull();
    // Codex is on the connection key: it needs no key of the viewer's.
    expect(screen.queryByTestId(`person-key-${ORIGIN}-codex-passthrough`)).toBeNull();

    fireEvent.change(claude.querySelector("input") as HTMLInputElement, {
      target: { value: "pk-mine" },
    });
    fireEvent.click(within(claude).getByRole("button", { name: "Save Claude passthrough key" }));
    await waitFor(() =>
      expect(api.setPersonKey).toHaveBeenCalledWith({
        gatewayUrl: ORIGIN,
        kind: "passthrough",
        family: "claude",
        key: "pk-mine",
      }),
    );
    api.deletePersonKey.mockResolvedValue(undefined);
    fireEvent.click(
      within(copilot).getByRole("button", { name: "Remove Copilot personal chat key" }),
    );
    await waitFor(() => expect(api.deletePersonKey).toHaveBeenCalledWith("k-copilot"));
  });

  it("shows a gateway-wide passthrough key and the harnesses it still serves", async () => {
    const wide: PersonKey = { ...COPILOT_KEY, id: "k-wide", kind: "passthrough", family: null };
    api.listPersonKeys.mockResolvedValue([{ ...wide, key: "****wide" }]);
    renderPage();
    const stored = await screen.findByTestId(`person-key-wide-${ORIGIN}`);
    expect(stored).toHaveTextContent(/every harness \*\*\*\*wide/);
    const claude = screen.getByTestId(`person-key-${ORIGIN}-claude-passthrough`);
    expect(claude).toHaveTextContent(/uses your gateway-wide passthrough key until you add one/);
    expect(within(claude).queryByTestId("person-key-missing")).toBeNull();
  });

  it("adds a key ahead of time for a visible gateway or a typed URL", async () => {
    // No connection needs a key yet.
    api.listManagedConnections.mockResolvedValue([
      { ...MIXED, access: { claude: "connection_key" }, harnesses: ["claude"] },
    ]);
    api.setPersonKey.mockResolvedValue(COPILOT_KEY);
    renderPage();
    expect(await screen.findByTestId("your-keys-empty")).toHaveTextContent(/ahead of time/);
    const add = screen.getByTestId("your-keys-add");
    // The gateway of an Archestra connection the viewer can see is offered.
    expect(within(add).getByRole("combobox", { name: "Gateway" })).toHaveTextContent(
      `${ORIGIN} (Team gateway)`,
    );
    expect(within(add).getByRole("button", { name: "Add key" })).toBeDisabled();
    await choose(within(add).getByRole("combobox", { name: "Harness" }), "Copilot");
    // Copilot takes a personal chat key only, so the kind is chosen.
    expect(within(add).getByRole("combobox", { name: "Key kind" })).toHaveTextContent(
      "Personal chat key",
    );
    fireEvent.change(add.querySelector("#yk-key") as HTMLInputElement, {
      target: { value: "vk-mine" },
    });
    fireEvent.click(within(add).getByRole("button", { name: "Add key" }));
    await waitFor(() =>
      expect(api.setPersonKey).toHaveBeenCalledWith({
        gatewayUrl: ORIGIN,
        kind: "personal_chat",
        family: "copilot",
        key: "vk-mine",
      }),
    );
    // Another gateway is typed; Claude then offers both kinds.
    await choose(within(add).getByRole("combobox", { name: "Gateway" }), "Another gateway URL");
    fireEvent.change(add.querySelector("#yk-url") as HTMLInputElement, {
      target: { value: "https://other.example.com" },
    });
    await choose(within(add).getByRole("combobox", { name: "Harness" }), "Claude");
    expect(await options(within(add).getByRole("combobox", { name: "Key kind" }))).toEqual([
      "Passthrough key",
      "Personal chat key",
    ]);
  });

  it("shows loading and an error of its own", async () => {
    let fail: (reason: Error) => void = () => {};
    api.listPersonKeys.mockReturnValue(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    renderPage();
    expect(await screen.findByTestId("your-keys-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("your-keys-add")).toBeNull();
    fail(new Error("Keys are unavailable"));
    const keys = screen.getByTestId("your-keys");
    expect(await within(keys).findByRole("alert")).toHaveTextContent("Keys are unavailable");
    // The connections above still list.
    expect(screen.getByText("Team gateway")).toBeInTheDocument();
  });
});
