// The Settings dialog that adds, changes and deletes a host's ACP agents.

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Host } from "@/hooks/useHosts";
import { AcpAgentsSection } from "./ForkAcpAgentForm";

let harnessInstall = true;
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({ features: { harness_install: harnessInstall } }),
}));

const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();
vi.mock("@/lib/identity", () => ({
  authenticatedFetch: (url: string, init?: RequestInit) => fetchMock(url, init),
}));

const URL = "/v1/hosts/host-1/acp-agents";
const GOOSE = {
  id: "goose",
  name: "Goose",
  command: "goose acp",
  model: "fast",
  env_passthrough: ["GOOSE_KEY"],
  editable: true,
};
const COPILOT = {
  id: "copilot-cli",
  name: "Copilot ACP",
  command: "copilot --acp",
  model: null,
  env_passthrough: [],
  editable: false,
};

function host(overrides: Partial<Host> = {}): Host {
  return {
    host_id: "host-1",
    name: "build-box",
    owner: "example-user",
    status: "online",
    configured_harnesses: {},
    ...overrides,
  };
}

function reply(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status }));
}

let client: QueryClient;

function renderSection(target: Host = host()) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["hosts"], [target]);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AcpAgentsSection host={target} cards={[]} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The request of the last call that changed something. */
function sent() {
  const [url, init] = fetchMock.mock.calls.filter(([, options]) => options?.method).at(-1) ?? [];
  return { url, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : null };
}

async function openDialog() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Manage ACP agents" }));
  return { user, dialog: within(screen.getByRole("dialog")) };
}

beforeEach(() => {
  harnessInstall = true;
  fetchMock.mockReset();
  fetchMock.mockImplementation(() => reply({ agents: [GOOSE, COPILOT] }));
});
afterEach(cleanup);

describe("ACP agents in Settings", () => {
  it("adds an agent and shows it on the host at once", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    await user.click(dialog.getByRole("button", { name: "Add agent" }));
    await user.type(dialog.getByRole("textbox", { name: "Name" }), "Gemini CLI");
    await user.type(dialog.getByRole("textbox", { name: "Command" }), "gemini --acp");
    await user.type(
      dialog.getByRole("textbox", { name: "Environment variables (optional)" }),
      "GEMINI_API_KEY, GEMINI_REGION",
    );
    fetchMock.mockImplementation(() =>
      reply({ agents: [GOOSE], configured_harnesses: { "acp:gemini-cli": true } }),
    );

    // Enter saves, as in any form.
    await user.keyboard("{Enter}");

    await waitFor(() => expect(dialog.getByRole("button", { name: "Add agent" })).toBeTruthy());
    expect(sent()).toEqual({
      url: URL,
      method: "PUT",
      body: {
        id: null,
        name: "Gemini CLI",
        command: "gemini --acp",
        model: null,
        env_passthrough: ["GEMINI_API_KEY", "GEMINI_REGION"],
      },
    });
    expect(client.getQueryData<Host[]>(["hosts"])?.[0]?.configured_harnesses).toEqual({
      "acp:gemini-cli": true,
    });
  });

  it("changes an agent without its name, and keeps the draft when the host refuses", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    await user.click(dialog.getByRole("button", { name: "Edit" }));
    expect(dialog.getByRole("textbox", { name: "Name" })).toHaveProperty("disabled", true);
    const command = dialog.getByRole("textbox", { name: "Command" });
    await user.clear(command);
    await user.type(command, "goose acp --fast");
    fetchMock.mockImplementation(() => reply({ detail: "Enter a command." }, 400));

    await user.click(dialog.getByRole("button", { name: "Save" }));

    expect((await dialog.findByRole("alert")).textContent).toBe("Enter a command.");
    expect(command).toHaveProperty("value", "goose acp --fast");
    expect(sent().body).toMatchObject({ id: "goose", model: "fast" });
  });

  it("asks before Escape drops changes, and closes an untouched form", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    await user.click(dialog.getByRole("button", { name: "Edit" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Manage ACP agents" }));
    await user.click(screen.getByRole("button", { name: "Edit" }));
    await user.type(screen.getByRole("textbox", { name: "Command" }), " --fast");
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.getByRole("textbox", { name: "Command" })).toHaveProperty(
      "value",
      "goose acp --fast",
    );

    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Discard changes" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("asks before it deletes, and leaves the built-in Copilot alone", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    // Only the person's own agent has buttons.
    expect(dialog.getAllByRole("button", { name: "Delete" })).toHaveLength(1);
    expect(dialog.getAllByRole("button", { name: "Edit" })).toHaveLength(1);

    await user.click(dialog.getByRole("button", { name: "Delete" }));
    expect(sent().method).toBeUndefined();
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await user.click(dialog.getByRole("button", { name: "Delete" }));
    fetchMock.mockImplementation(() => reply({ agents: [COPILOT], configured_harnesses: {} }));
    await user.click(dialog.getByRole("button", { name: "Delete agent" }));

    await waitFor(() => expect(dialog.queryByText("goose acp")).toBeNull());
    expect(sent()).toMatchObject({ url: `${URL}/goose`, method: "DELETE" });
  });

  it("fetches the harness names and New Chat's agents again after a change", async () => {
    renderSection();
    const keys = [["harness-labels"], ["available-agents-catalog"], ["available-agents", "a"]];
    for (const key of keys) client.setQueryData(key, {});
    const { user, dialog } = await openDialog();
    await user.click(dialog.getByRole("button", { name: "Delete" }));
    await user.click(dialog.getByRole("button", { name: "Delete agent" }));

    await waitFor(() =>
      expect(keys.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual([
        true,
        true,
        true,
      ]),
    );
  });

  it("asks before Cancel drops changes, and goes back to the list", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    await user.click(dialog.getByRole("button", { name: "Edit" }));
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await user.click(dialog.getByRole("button", { name: "Edit" }));
    await user.type(dialog.getByRole("textbox", { name: "Command" }), " --fast");
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Discard changes" }));

    // The Cancel button left with the form, so the list takes the keyboard focus.
    await waitFor(() =>
      expect(document.activeElement).toBe(dialog.getByRole("button", { name: "Add agent" })),
    );
  });

  it("keeps the focus where the person works", async () => {
    renderSection();
    const { user, dialog } = await openDialog();
    const focused = () => document.activeElement;
    await user.click(dialog.getByRole("button", { name: "Add agent" }));
    expect(focused()).toBe(dialog.getByRole("textbox", { name: "Name" }));
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await user.click(dialog.getByRole("button", { name: "Edit" }));
    const command = dialog.getByRole("textbox", { name: "Command" });
    expect(focused()).toBe(command);

    // Escape on the question goes back to the field.
    await user.keyboard(" --fast{Escape}");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(focused()).toBe(command));

    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Discard changes" }));
    await waitFor(() =>
      expect(focused()).toBe(screen.getByRole("button", { name: "Manage ACP agents" })),
    );
  });

  it("marks an agent whose command the host did not find", async () => {
    renderSection(host({ configured_harnesses: { "acp:goose": "binary-missing" } }));
    const { dialog } = await openDialog();

    const rows = dialog.getAllByRole("listitem").map((row) => row.textContent);
    expect(rows[0]).toContain("Not installed");
    expect(rows[1]).not.toContain("Not installed");
  });

  it("shows why the host cannot list its agents", async () => {
    fetchMock.mockImplementation(() => reply({ detail: "Fix config.yaml." }, 400));
    renderSection();
    const { dialog } = await openDialog();

    expect(dialog.getByRole("alert").textContent).toBe("Fix config.yaml.");
    expect(dialog.queryByRole("button", { name: "Add agent" })).toBeNull();
  });

  it.each([
    ["an older host", 409],
    ["a server without the route", 404],
    ["someone who may not change them", 403],
  ])("keeps the setup hint for %s", async (_case, status) => {
    fetchMock.mockImplementation(() => reply({ detail: "no" }, status));
    renderSection();

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Manage ACP agents" })).toBeNull();
    // With no agent and nothing to manage there is no section at all.
    expect(screen.queryByTestId("harness-acp-rows")).toBeNull();
  });

  it.each([
    ["the feature is off", false, host()],
    ["the host is a sandbox", true, host({ sandbox_provider: "modal" })],
    ["the host is offline", true, host({ status: "offline" })],
  ])("asks nothing while %s", (_case, enabled, target) => {
    harnessInstall = enabled;
    renderSection(target);

    expect(fetchMock).not.toHaveBeenCalled();
  });
});
