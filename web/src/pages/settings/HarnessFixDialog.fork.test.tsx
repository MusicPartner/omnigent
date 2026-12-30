// GitHub Copilot signs in, switches and takes a token in the dialog of Claude Code and Codex.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { showToast } from "@/components/ui/toast";
import type { HarnessAccount } from "@/hooks/useHosts";
import { authenticatedFetch } from "@/lib/identity";
import { HarnessFixDialog, type HarnessFixDialogProps } from "./HarnessFixDialog";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ showToast: vi.fn() }));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => ({
    databricks_features: false,
    features: { harness_install: true },
    installable_harnesses: ["copilot-native"],
  }),
}));

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const STEP = {
  kind: "auth",
  title: "Sign in",
  detail: "",
  action: "command",
  command: "copilot login",
  status_key: "authed",
};
const ACCOUNT: HarnessAccount = {
  kind: "providers",
  providers: [
    {
      id: "github:credential-store:example-user",
      label: "GitHub account example-user",
      auth_type: "credential store, used by sessions",
    },
  ],
};
const TOKEN: HarnessAccount = {
  kind: "providers",
  providers: [
    {
      id: "github:env:GH_TOKEN",
      label: "GitHub sign-in (GH_TOKEN)",
      auth_type: "environment, used by sessions",
    },
  ],
};

// What the server answers to each "<METHOD> <last part of the path>".
let answers: Record<string, () => Response>;
let calls: { method: string; url: string; body: unknown }[];

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  answers = {
    "POST login": () =>
      json({
        login_id: "login-1",
        verification_url: "https://github.com/login/device",
        user_code: "ABCD-1234",
        expires_at: Math.floor(Date.now() / 1000) + 300,
      }),
    "GET login-1": () => json({ status: "pending", error: null }),
    "DELETE login-1": () => json({ status: "cancelled" }),
  };
  vi.mocked(authenticatedFetch).mockImplementation(async (input, init) => {
    const url = String(input);
    if (url === "/v1/harnesses") {
      const setup_steps = {
        copilot: [STEP],
        "copilot-native": [STEP],
        "acp:copilot-cli": [STEP],
      };
      return json({ data: [], setup_steps });
    }
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, url, body });
    const answer = answers[`${method} ${url.split("/").at(-1)}`];
    if (!answer) throw new Error(`Unexpected request: ${method} ${url}`);
    return answer();
  });
});

function show(harness: string, mode: HarnessFixDialogProps["mode"], account = ACCOUNT) {
  const props: HarnessFixDialogProps = {
    open: true,
    onOpenChange: vi.fn(),
    mode,
    host: {
      host_id: "host-1",
      name: "my-laptop",
      owner: "me",
      status: "online",
      harness_accounts: { copilot: account, "acp:copilot-cli": account },
      harness_accounts_supported: true,
      harness_login_supported: true,
    },
    harness,
    harnessLabel: "GitHub Copilot",
    onFixed: vi.fn(),
  };
  render(
    <QueryClientProvider
      client={
        new QueryClient({
          defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
        })
      }
    >
      <HarnessFixDialog {...props} />
    </QueryClientProvider>,
  );
  return props;
}

const press = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const sent = (method: string) =>
  calls.filter((call) => call.method === method).map((call) => call.url);

describe.each([
  ["copilot", "copilot"],
  // The sign-in belongs to the account that all forms share.
  ["copilot-native", "copilot"],
  ["acp:copilot-cli", "acp%3Acopilot-cli"],
  // A person's own entry for the same program signs in as the built-in one.
  ["acp:copilot-cli--review", "acp%3Acopilot-cli"],
])("the dialog of %s", (harness, path) => {
  const base = `/v1/hosts/host-1/harnesses/${path}`;

  it("signs in with GitHub's one-time code", async () => {
    show(harness, "reconfigure");
    await press("Authenticate");

    expect(await screen.findByText("ABCD-1234")).toBeVisible();
    expect(screen.getByText(/^Open the GitHub sign-in page/)).toBeVisible();
    expect(screen.getByRole("link", { name: /Open sign-in page/ })).toHaveAttribute(
      "href",
      "https://github.com/login/device",
    );
    expect(sent("POST")).toEqual([`${base}/login`]);
  });

  it("names the account, signs it out and then shows the code for the next one", async () => {
    answers["POST logout"] = () =>
      json({ configured_harnesses: { [harness]: true }, harness_accounts: {} });
    show(harness, "switch");

    expect(await screen.findByText(/example-user/)).toBeVisible();
    expect(screen.queryByLabelText("Account to sign in with")).toBeNull();
    await press("Sign out and switch");

    expect(await screen.findByText("ABCD-1234")).toBeVisible();
    expect(sent("POST")).toEqual([`${base}/logout`, `${base}/login`]);
  });

  it("gives the reason and the command when the sign-in fails", async () => {
    answers["POST login"] = () => json({ detail: "GitHub said no." }, 502);
    show(harness, "reconfigure");
    await press("Authenticate");

    expect(await screen.findByText("GitHub said no.")).toBeVisible();
    expect(screen.getByText("copilot login")).toBeVisible();
  });

  it.each([
    "Still signed in: the variable GH_TOKEN. Sessions use the variable GH_TOKEN before an account that signs in.",
    "GitHub Copilot had no sign-in of its own to end. Still signed in: the GitHub CLI.",
  ])("goes on to the sign-in and says: %s", async (note) => {
    answers["POST logout"] = () =>
      json({ configured_harnesses: { [harness]: true }, harness_accounts: {}, note });
    show(harness, "switch");
    await press("Sign out and switch");

    expect(await screen.findByText("ABCD-1234")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent(note);
  });

  it("starts no sign-in when the sign-out fails, and gives the command", async () => {
    const reason = "GitHub Copilot is still signed in with the same account.";
    answers["POST logout"] = () => json({ detail: reason }, 502);
    show(harness, "switch");
    await press("Sign out and switch");

    expect(await screen.findByText(reason)).toBeVisible();
    expect(screen.getByText("copilot login")).toBeVisible();
    expect(sent("POST")).toEqual([`${base}/logout`]);
  });

  it.each([
    ["the account", ACCOUNT, " Signed in as example-user."],
    ["no account while a token goes first", TOKEN, ""],
  ])("names %s after the sign-in", async (_case, account, identity) => {
    answers["GET login-1"] = () =>
      json({
        status: "succeeded",
        configured_harnesses: { [harness]: true },
        harness_accounts: { copilot: account, "acp:copilot-cli": account },
      });
    const props = show(harness, "reconfigure");
    await press("Authenticate");

    await waitFor(() => expect(props.onOpenChange).toHaveBeenCalledWith(false), { timeout: 4000 });
    const ready = `GitHub Copilot is ready on my-laptop${identity ? `.${identity}` : ""}`;
    expect(showToast).toHaveBeenCalledWith(ready);
  });

  it("says before the sign-in that a token goes first", async () => {
    show(harness, "reconfigure", TOKEN);

    expect(await screen.findByRole("status")).toHaveTextContent(
      /^The GH_TOKEN environment variable goes before a sign-in with your account\./,
    );
  });

  it("stores a GitHub token, and offers no gateway", async () => {
    answers["POST credential"] = () => json({ configured_harnesses: { [harness]: true } });
    const props = show(harness, "reconfigure");
    await press("Use a GitHub token instead");

    expect(screen.queryByText("Connect a gateway")).toBeNull();
    const field = screen.getByPlaceholderText("Paste a GitHub token");
    fireEvent.change(field, { target: { value: "github_pat_example" } });
    fireEvent.submit(field.closest("form")!);

    await waitFor(() => expect(props.onFixed).toHaveBeenCalled());
    const [request] = calls.filter(({ method }) => method === "POST");
    // The route lists the three forms, not a person's own entry of one.
    const form = harness.replace("--review", "");
    expect(request.url).toBe(`/v1/hosts/host-1/harnesses/${encodeURIComponent(form)}/credential`);
    expect(request.body).toMatchObject({ kind: "key", secret: "github_pat_example" });
  });
});
