import { render, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

import { MessageResponse } from "@/components/ai-elements/message";
import { SERVER_INFO_OFFLINE_FALLBACK } from "@/lib/bootCapabilities";
import {
  BOOT_FALLBACK_SERVER_INFO,
  FALLBACK_SERVER_INFO,
  isFeatureEnabled,
  resolveServerInfo,
  type ServerInfo,
} from "@/lib/capabilities";
import { CapabilitiesContext } from "@/lib/CapabilitiesContext";
import { rehypeGitHubEmoji, remarkGitHubEmoji } from "@/lib/githubEmojiShortcodes";
import { GITHUB_MARKDOWN_REHYPE_PLUGINS } from "@/lib/githubMarkdownPlugins";
import {
  outboundPrivacyOn,
  useAuthorAvatarSource,
  withOutboundPrivacy,
} from "@/lib/outboundPrivacy";

const withFeature = (value: boolean | undefined): ServerInfo => ({
  ...FALLBACK_SERVER_INFO,
  features: value === undefined ? {} : { outbound_privacy: value },
});

describe("outboundPrivacyOn", () => {
  it("reads the outbound_privacy feature from the server list", () => {
    expect(outboundPrivacyOn(withFeature(true))).toBe(true);
    expect(outboundPrivacyOn(withFeature(false))).toBe(false);
  });

  it("is off when the server answers without listing the flag", () => {
    expect(outboundPrivacyOn(withFeature(undefined))).toBe(false);
  });

  it("is off outside the app, where nobody asked the server", () => {
    expect(outboundPrivacyOn("loading")).toBe(false);
  });

  it.each<[string, ServerInfo]>([
    ["a stalled probe's stand-in is shown", SERVER_INFO_OFFLINE_FALLBACK],
    ["the boot read failed", BOOT_FALLBACK_SERVER_INFO],
  ])("is on while %s", (_state, info) => {
    expect(outboundPrivacyOn(info)).toBe(true);
  });
});

// The request stays pending for the rest of the file; "nobody asked" is checked above.
describe("while the app awaits the server's answer", () => {
  beforeAll(() => {
    vi.stubGlobal("fetch", () => new Promise<Response>(() => {}));
    void resolveServerInfo();
  });
  afterAll(() => vi.unstubAllGlobals());

  it("is on, and only this setting is", () => {
    expect(outboundPrivacyOn("loading")).toBe(true);
    expect(isFeatureEnabled("loading", "central_settings")).toBe(false);
  });

  it("requests no picture until the answer turns privacy off", async () => {
    const message = (value: ServerInfo | "loading") =>
      createElement(
        CapabilitiesContext.Provider,
        { value },
        createElement(
          MessageResponse,
          { rehypePluginsAfterSanitizing: GITHUB_MARKDOWN_REHYPE_PLUGINS },
          "Ready :shipit:",
        ),
      );

    const view = render(message("loading"));
    await waitFor(() => expect(view.container.textContent).toContain(":shipit:"));
    expect(view.container.querySelector("img")).toBeNull();
    view.rerender(message(withFeature(false)));
    await waitFor(() => expect(view.container.querySelector("img")).not.toBeNull());
  });
});

describe("withOutboundPrivacy", () => {
  it("follows the server list on, off and on again in one mounted renderer", () => {
    const otherPlugin = () => undefined;
    const given = {
      allowGitHubAttachmentImages: true,
      rehypePluginsAfterSanitizing: [otherPlugin, rehypeGitHubEmoji],
    };
    let received: object = {};
    const Probed = withOutboundPrivacy((props: typeof given) => {
      received = props;
      return null;
    });
    const probe = (outboundPrivacy: boolean) =>
      createElement(
        CapabilitiesContext.Provider,
        { value: withFeature(outboundPrivacy) },
        createElement(Probed, given),
      );
    const restricted = {
      allowGitHubAttachmentImages: false,
      rehypePluginsAfterSanitizing: [otherPlugin],
      remarkPlugins: expect.arrayContaining([remarkGitHubEmoji]),
    };

    const view = render(probe(true));
    expect(received).toEqual(restricted);
    view.rerender(probe(false));
    expect(received).toEqual(given);
    view.rerender(probe(true));
    expect(received).toEqual(restricted);
  });

  it("adds and removes the GitHub emoji picture of a message already on screen", async () => {
    const message = (outboundPrivacy: boolean) =>
      createElement(
        CapabilitiesContext.Provider,
        { value: withFeature(outboundPrivacy) },
        createElement(
          MessageResponse,
          { rehypePluginsAfterSanitizing: GITHUB_MARKDOWN_REHYPE_PLUGINS },
          "Ready :shipit:",
        ),
      );

    const view = render(message(false));
    await waitFor(() => expect(view.container.querySelector("img")).not.toBeNull());
    view.rerender(message(true));
    await waitFor(() => expect(view.container.textContent).toContain(":shipit:"));
    expect(view.container.querySelector("img")).toBeNull();
    view.rerender(message(false));
    await waitFor(() => expect(view.container.querySelector("img")).not.toBeNull());
  });
});

function avatarSource(login: string | null, host: string, outboundPrivacy: boolean) {
  const info = withFeature(outboundPrivacy);
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(CapabilitiesContext.Provider, { value: info }, children);
  return renderHook(() => useAuthorAvatarSource(login, host), { wrapper }).result.current;
}

describe("useAuthorAvatarSource", () => {
  it("returns GitHub's picture for a github.com login when privacy is off", () => {
    expect(avatarSource("ada-lovelace", "github.com", false)).toBe(
      "https://avatars.githubusercontent.com/ada-lovelace?s=64",
    );
  });

  it("returns no picture when privacy is on, so the initials show", () => {
    expect(avatarSource("ada-lovelace", "github.com", true)).toBeUndefined();
  });

  it("returns no picture for a missing login or a non-github.com host", () => {
    expect(avatarSource(null, "github.com", false)).toBeUndefined();
    expect(avatarSource("ada", "github.example.com", false)).toBeUndefined();
  });
});
