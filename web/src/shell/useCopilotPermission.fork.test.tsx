import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ComposerPermissionPicker } from "@/components/composer/ComposerControls";
import { FALLBACK_SERVER_INFO, type ServerInfo } from "@/lib/capabilities";
import { useCopilotPermission } from "./useCopilotPermission";

const enabled = { ...FALLBACK_SERVER_INFO, features: { unattended_sessions: true } };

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

describe("Session launch permissions", () => {
  it.each(["copilot", "acp:copilot-cli", "claude-sdk", "codex", "acp:example"])(
    "selects assisted explicitly for %s",
    (harness) => {
      const { rerender } = render(<Picker harness={harness} />);
      const manual =
        harness === "copilot" || harness === "acp:copilot-cli" ? { permission_mode: "manual" } : {};
      expect(screen.getByRole("status").textContent).toBe(JSON.stringify(manual));
      fireEvent.pointerDown(screen.getByRole("button", { name: "Permission mode: Manual" }), {
        button: 0,
      });
      fireEvent.click(screen.getByRole("menuitemradio", { name: "Assisted" }));
      expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"assisted"}');
      rerender(<Picker harness={harness === "copilot" ? "acp:copilot-cli" : "copilot"} />);
      expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"manual"}');
      for (const unsupported of ["codex-native", "acp", "acp:", "other"]) {
        rerender(<Picker harness={unsupported} />);
        expect(screen.getByRole("status").textContent).toBe("{}");
      }
    },
  );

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

  it.each(["claude-sdk", "codex", "acp:example"])("keeps %s to manual and assisted", (harness) => {
    render(<Picker harness={harness} />);
    fireEvent.pointerDown(screen.getByRole("button", { name: "Permission mode: Manual" }), {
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
        expect(screen.getByRole("button", { name: /Permission mode/ })).toBeEnabled();
        rerender(<Picker harness={harness} info={info} />);
        expect(screen.queryByRole("button")).toBeNull();
        expect(screen.getByRole("status").textContent).toBe("{}");
      }
    },
  );
});
