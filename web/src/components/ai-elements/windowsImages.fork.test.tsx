import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BlockRenderer } from "@/components/blocks/BlockRenderer";
import { ImageLightboxProvider } from "@/components/ImageLightbox";
import { FileViewerContext } from "@/shell/FileViewerContext";

const fetchMock = vi.fn();
const ORIGINAL_CREATE = URL.createObjectURL;
const ORIGINAL_REVOKE = URL.revokeObjectURL;

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  URL.createObjectURL = () => "blob:image";
  URL.revokeObjectURL = () => {};
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  URL.createObjectURL = ORIGINAL_CREATE;
  URL.revokeObjectURL = ORIGINAL_REVOKE;
});

function renderReply(path: string) {
  const viewer = {
    openFile: vi.fn(),
    openGithubTab: vi.fn(),
    isChangedPath: () => false,
    conversationId: "session-main",
    workspaceRoot: "C:\\work\\project",
    workspaceHome: "C:\\Users\\user",
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FileViewerContext.Provider value={viewer}>
        <ImageLightboxProvider>
          <BlockRenderer
            items={[{ kind: "text", itemId: "reply", text: `![Shot](${path})`, final: true }]}
            sessionStatus="idle"
            isLastAssistant
          />
        </ImageLightboxProvider>
      </FileViewerContext.Provider>
    </QueryClientProvider>,
  );
}

it.each([
  ["C:/work/project-worktrees/worker/shot.png", "family"],
  ["C:\\work\\project-worktrees\\worker\\shot.png", "family"],
  ["C:/work/project/shot.png", "workspace"],
])("loads the image %s of a Windows session", async (path, scope) => {
  fetchMock.mockResolvedValue(
    new Response(
      JSON.stringify({
        object: "session.environment.filesystem.file_content",
        path: "shot.png",
        content_type: "image/png",
        encoding: "base64",
        content: "iVBORw0KGgo=",
        bytes: 8,
      }),
      { headers: { "X-Omnigent-File-Scope": scope } },
    ),
  );
  renderReply(path);

  await screen.findByRole("button", { name: "Zoom image: Shot" });
  const url = decodeURIComponent(String(fetchMock.mock.calls[0][0]));
  expect(url).toContain(
    scope === "family"
      ? "/filesystem/C:/work/project-worktrees/worker/shot.png?"
      : "/filesystem/shot.png?",
  );
  expect(url).toContain(`scope=${scope}`);
});

it.each([
  "C://example.com/shot.png",
  "\\\\\\\\example.com\\share\\shot.png",
  "C:/work/project/../secret/shot.png",
  "file:///C:/work/project/shot.png",
])("does not fetch %s", async (path) => {
  renderReply(path);
  await screen.findByText(/shot\.png|Image blocked/);
  expect(fetchMock).not.toHaveBeenCalled();
  expect(document.querySelector("img")).toBeNull();
});
