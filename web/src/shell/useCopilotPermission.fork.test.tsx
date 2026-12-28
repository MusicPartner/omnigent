import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as renderPlain, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ComposerPermissionPicker } from "@/components/composer/ComposerControls";
import { FALLBACK_SERVER_INFO, type ServerInfo } from "@/lib/capabilities";
import { authenticatedFetch } from "@/lib/identity";
import { CopilotPermissionPickers } from "./CopilotPermissionPickers";
import { useCopilotPermission } from "./useCopilotPermission";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const enabled = { ...FALLBACK_SERVER_INFO, features: { unattended_sessions: true } };
const MODES = {
  permission_modes: ["manual", "assisted", "allow-all"],
  execution_modes: ["agent", "plan", "autopilot"],
};

/** Answer `/v1/harnesses` with these capabilities for each harness. */
function declare(capabilities: Record<string, object>) {
  const data = Object.entries(capabilities).map(([id, row]) => ({ id, capabilities: row }));
  vi.mocked(authenticatedFetch).mockImplementation(async () => Response.json({ data }));
}

function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderPlain(ui, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

// An older server, which declares nothing.
beforeEach(() => declare({}));

function Picker({ harness, info = enabled }: { harness: string; info?: ServerInfo | "loading" }) {
  const permission = useCopilotPermission(info, harness);
  return (
    <>
      {permission && <ComposerPermissionPicker {...permission.picker} />}
      {permission?.executionPicker && <ComposerPermissionPicker {...permission.executionPicker} />}
      <output>{JSON.stringify({ ...permission?.createFields })}</output>
    </>
  );
}

function NewChatPickers() {
  const permission = useCopilotPermission(enabled, "copilot");
  return (
    permission && (
      <CopilotPermissionPickers
        permission={permission}
        loading={false}
        interactiveWhileLoading={false}
      />
    )
  );
}

// A narrow screen hides the pickers' labels, so the icons alone tell them apart.
it("draws the permission and the execution picker with different icons", () => {
  render(<NewChatPickers />);
  const icon = (name: RegExp) =>
    screen.getByRole("button", { name }).querySelector("svg")?.innerHTML;

  expect(icon(/^Permission mode/)).toBeTruthy();
  expect(icon(/^Execution mode/)).toBeTruthy();
  expect(icon(/^Execution mode/)).not.toBe(icon(/^Permission mode/));
});

const COPILOT_PICKER = { button: "Permission mode: Manual", assisted: "Assisted" };
const POLICY_PICKER = { button: "When a policy asks: Ask me", assisted: "Refuse if I’m away" };

describe("Session launch permissions", () => {
  it.each([
    ["copilot", COPILOT_PICKER],
    ["acp:copilot-cli", COPILOT_PICKER],
    ["acp:copilot-cli--review", COPILOT_PICKER],
    ["claude-sdk", POLICY_PICKER],
    ["codex", POLICY_PICKER],
    ["acp:example", POLICY_PICKER],
  ])("selects assisted explicitly for %s", (harness, names) => {
    const { rerender } = render(<Picker harness={harness} />);
    const manual = names === COPILOT_PICKER ? { permission_mode: "manual" } : {};
    expect(screen.getByRole("status").textContent).toBe(JSON.stringify(manual));
    fireEvent.pointerDown(screen.getByRole("button", { name: names.button }), { button: 0 });
    fireEvent.click(screen.getByRole("menuitemradio", { name: names.assisted }));
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"assisted"}');
    rerender(<Picker harness={harness === "copilot" ? "acp:copilot-cli" : "copilot"} />);
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"manual"}');
    for (const unsupported of ["codex-native", "copilot-native", "acp", "acp:", "other"]) {
      rerender(<Picker harness={unsupported} />);
      expect(screen.getByRole("status").textContent).toBe("{}");
    }
  });

  it.each(["copilot", "acp:copilot-cli"])(
    "offers allow all and an execution mode for %s",
    (harness) => {
      render(<Picker harness={harness} />);
      fireEvent.pointerDown(screen.getByRole("button", { name: "Permission mode: Manual" }), {
        button: 0,
      });
      fireEvent.click(screen.getByRole("menuitemradio", { name: "Allow all" }));
      expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"allow-all"}');
      fireEvent.pointerDown(screen.getByRole("button", { name: "Execution mode: Agent" }), {
        button: 0,
      });
      fireEvent.click(screen.getByRole("menuitemradio", { name: "Plan" }));
      expect(screen.getByRole("status").textContent).toBe(
        '{"permission_mode":"allow-all","execution_mode":"plan"}',
      );
      fireEvent.pointerDown(screen.getByRole("button", { name: "Execution mode: Plan" }), {
        button: 0,
      });
      fireEvent.click(screen.getByRole("menuitemradio", { name: "Agent" }));
      expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"allow-all"}');
    },
  );

  it.each([
    ["copilot", true],
    ["acp:copilot-cli", false],
    ["acp:copilot-cli--review", false],
  ])("offers %s Autopilot without Allow all: %s", async (harness, offered) => {
    declare({
      copilot: MODES,
      "acp:copilot-cli": { ...MODES, autopilot_permission_mode: "allow-all" },
    });
    render(<Picker harness={harness} />);
    const pick = (button: RegExp, item: string) => {
      fireEvent.pointerDown(screen.getByRole("button", { name: button }), { button: 0 });
      fireEvent.click(screen.getByRole("menuitemradio", { name: item }));
    };
    fireEvent.pointerDown(screen.getByRole("button", { name: /^Execution mode/ }), { button: 0 });
    await vi.waitFor(() =>
      expect(screen.queryByRole("menuitemradio", { name: "Autopilot" }) !== null).toBe(offered),
    );
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Agent" }));

    pick(/^Permission mode/, "Allow all");
    pick(/^Execution mode/, "Autopilot");
    expect(screen.getByRole("status").textContent).toBe(
      '{"permission_mode":"allow-all","execution_mode":"autopilot"}',
    );
    pick(/^Permission mode/, "Manual");
    expect(screen.getByRole("status").textContent).toBe(
      JSON.stringify({
        permission_mode: "manual",
        ...(offered ? { execution_mode: "autopilot" } : {}),
      }),
    );
  });

  it("offers the terminal the same choices and default once the server declares them", async () => {
    declare({ copilot: MODES, "copilot-native": MODES });
    render(<Picker harness="copilot-native" />);
    const permission = await screen.findByRole("button", { name: COPILOT_PICKER.button });
    // An untouched picker is manual.
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"manual"}');
    fireEvent.pointerDown(permission, { button: 0 });
    expect(screen.getAllByRole("menuitemradio").map((item) => item.textContent)).toEqual([
      "Manual",
      "Assisted",
      "Allow all",
    ]);
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Allow all" }));
    fireEvent.pointerDown(screen.getByRole("button", { name: "Execution mode: Agent" }), {
      button: 0,
    });
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Plan" }));
    expect(screen.getByRole("status").textContent).toBe(
      '{"permission_mode":"allow-all","execution_mode":"plan"}',
    );
  });

  it("offers only the modes the server declares", async () => {
    declare({ "copilot-native": { permission_modes: ["manual"], execution_modes: ["agent"] } });
    render(<Picker harness="copilot-native" />);
    fireEvent.pointerDown(await screen.findByRole("button", { name: COPILOT_PICKER.button }), {
      button: 0,
    });
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(1);
  });

  it.each<Record<string, object>>([{}, { "copilot-native": { elicitation: "hook" } }])(
    "offers the terminal nothing when the server declares %j",
    async (capabilities) => {
      declare(capabilities);
      render(<Picker harness="copilot-native" />);
      await vi.waitFor(() => expect(authenticatedFetch).toHaveBeenCalled());
      await Promise.resolve();
      expect(screen.queryByRole("button")).toBeNull();
      expect(screen.getByRole("status").textContent).toBe("{}");
    },
  );

  it.each(["claude-sdk", "codex", "acp:example"])("keeps %s to manual and assisted", (harness) => {
    render(<Picker harness={harness} />);
    fireEvent.pointerDown(screen.getByRole("button", { name: POLICY_PICKER.button }), {
      button: 0,
    });
    expect(screen.queryByRole("menuitemradio", { name: "Allow all" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Execution mode/ })).toBeNull();
  });

  it.each(["copilot", "claude-sdk", "codex", "acp:example"])(
    "hides %s until advertised and on live disable",
    (harness) => {
      const { rerender } = render(<Picker harness={harness} info="loading" />);
      for (const info of [
        FALLBACK_SERVER_INFO,
        { ...enabled, features: { unattended_sessions: false } },
      ]) {
        rerender(<Picker harness={harness} />);
        expect(
          screen.getByRole("button", { name: /Permission mode|When a policy asks/ }),
        ).toBeEnabled();
        rerender(<Picker harness={harness} info={info} />);
        expect(screen.queryByRole("button")).toBeNull();
        expect(screen.getByRole("status").textContent).toBe("{}");
      }
    },
  );
});
