import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FALLBACK_SERVER_INFO, type ServerInfo } from "@/lib/capabilities";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { GITHUB_MARKDOWN_REHYPE_PLUGINS } from "@/lib/githubMarkdownPlugins";
import { MessageResponse } from "./message";

const GITHUB_ASSET =
  "https://github.com/user-attachments/assets/381e47c8-e3f1-4c3e-9b3d-aac5cfb3557b";

function renderResponse(
  text: string,
  outboundPrivacy: boolean,
  allowAttachments = false,
  rehypePluginsAfterSanitizing = GITHUB_MARKDOWN_REHYPE_PLUGINS,
) {
  const info: ServerInfo = {
    ...FALLBACK_SERVER_INFO,
    features: { outbound_privacy: outboundPrivacy },
  };
  return render(
    <CapabilitiesProvider info={info}>
      <MessageResponse
        allowGitHubAttachmentImages={allowAttachments}
        rehypePluginsAfterSanitizing={rehypePluginsAfterSanitizing}
      >
        {text}
      </MessageResponse>
    </CapabilitiesProvider>,
  );
}

describe("MessageResponse with outbound privacy", () => {
  it("keeps a picture emoji shortcode as text, with no githubassets image", () => {
    const { container } = renderResponse("ship :shipit: it", true);

    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain(":shipit:");
  });

  it("shows the picture emoji as an image when privacy is off", () => {
    const { container } = renderResponse("ship :shipit: it", false);

    expect(container.querySelector("img.github-emoji-image")).not.toBeNull();
  });

  it("renders a glyph shortcode as its glyph when privacy is on", () => {
    const { container } = renderResponse("done :tada:", true);

    expect(container.textContent).toContain("🎉");
    expect(container.textContent).not.toContain(":tada:");
  });

  it("leaves a shortcode inside raw HTML as typed when privacy is on", () => {
    const { container } = renderResponse("<p>done :tada:</p>", true);

    expect(container.querySelector("p")?.textContent).toBe("done :tada:");
  });

  it("leaves shortcodes as typed in a renderer without GitHub emoji when privacy is on", () => {
    const { container } = renderResponse("done :tada:", true, false, []);

    expect(container.textContent).toContain("done :tada:");
  });

  it("renders a glyph shortcode as its glyph when privacy is off", () => {
    const { container } = renderResponse("done :tada:", false);

    expect(container.textContent).toContain("🎉");
  });

  it("does not load a GitHub attachment image when privacy is on", () => {
    renderResponse(`![shot](${GITHUB_ASSET})`, true, true);

    expect(screen.getByText("[Image blocked: shot]")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("loads a GitHub attachment image when privacy is off", async () => {
    renderResponse(`![shot](${GITHUB_ASSET})`, false, true);

    expect(await screen.findByRole("img", { name: "shot" })).toHaveAttribute("src", GITHUB_ASSET);
  });
});
