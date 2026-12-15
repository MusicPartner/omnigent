import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("./identity", () => ({ authenticatedFetch: vi.fn() }));

import { authenticatedFetch } from "./identity";
import { sendTerminalFile } from "./terminalFilesApi";

afterEach(() => {
  vi.resetAllMocks();
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("sendTerminalFile on a Windows host", () => {
  it.each([
    "C:\\Users\\example\\AppData\\Local\\omnigent-terminal-files\\k1\\d1\\a b.png",
    "C:/Users/example/a.png",
    "\\\\server\\share\\a.png",
  ])("answers the staged Windows path %j", async (path) => {
    vi.mocked(authenticatedFetch).mockResolvedValue(json(200, { path }));

    const sent = await sendTerminalFile("conv_1", "terminal_pwsh_s1", new File(["x"], "a.png"));

    expect(sent).toEqual({ ok: true, path });
  });

  it.each(["C:a.png", "\\a.png", "staged\\a.png"])(
    "answers failed for the relative path %j",
    async (path) => {
      vi.mocked(authenticatedFetch).mockResolvedValue(json(200, { path }));

      const sent = await sendTerminalFile("conv_1", "terminal_pwsh_s1", new File(["x"], "a.png"));

      expect(sent).toMatchObject({ ok: false, code: "failed", uncertain: true });
    },
  );
});
