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
      <output>{JSON.stringify({ ...permission?.createFields })}</output>
    </>
  );
}

describe("Copilot launch permissions", () => {
  it.each(["copilot", "acp:copilot-cli"])("selects assisted explicitly for %s", (harness) => {
    const { rerender } = render(<Picker harness={harness} />);
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"manual"}');
    fireEvent.pointerDown(screen.getByRole("button", { name: "Permission mode: Manual" }), {
      button: 0,
    });
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Assisted" }));
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"assisted"}');
    rerender(<Picker harness={harness === "copilot" ? "acp:copilot-cli" : "copilot"} />);
    expect(screen.getByRole("status").textContent).toBe('{"permission_mode":"manual"}');
    rerender(<Picker harness="codex-native" />);
    expect(screen.getByRole("status").textContent).toBe("{}");
  });

  it("omits the picker and field until advertised and on live disable", () => {
    const { rerender } = render(<Picker harness="copilot" info="loading" />);
    for (const info of [
      FALLBACK_SERVER_INFO,
      { ...enabled, features: { unattended_sessions: false } },
    ]) {
      rerender(<Picker harness="copilot" />);
      expect(screen.getByRole("button")).toBeEnabled();
      rerender(<Picker harness="copilot" info={info} />);
      expect(screen.queryByRole("button")).toBeNull();
      expect(screen.getByRole("status").textContent).toBe("{}");
    }
  });
});
