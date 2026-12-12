import { describe, expect, it } from "vitest";

import { FALLBACK_SERVER_INFO, type ServerInfo } from "@/lib/capabilities";
import { rehypeGitHubEmoji, remarkGitHubEmoji } from "@/lib/githubEmojiShortcodes";
import {
  authorAvatarSource,
  outboundPrivacyOn,
  rehypePluginsForOutboundPrivacy,
  remarkPluginsForOutboundPrivacy,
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

  it("is off when the server does not list the flag or the probe is loading", () => {
    expect(outboundPrivacyOn(withFeature(undefined))).toBe(false);
    expect(outboundPrivacyOn("loading")).toBe(false);
  });
});

describe("rehypePluginsForOutboundPrivacy", () => {
  const otherPlugin = () => undefined;
  const plugins = [otherPlugin, rehypeGitHubEmoji];

  it("returns the same array when privacy is off", () => {
    expect(rehypePluginsForOutboundPrivacy(plugins, false)).toBe(plugins);
  });

  it("drops only the GitHub emoji plugin when privacy is on", () => {
    expect(rehypePluginsForOutboundPrivacy(plugins, true)).toEqual([otherPlugin]);
  });
});

describe("remarkPluginsForOutboundPrivacy", () => {
  it("adds the glyph-only emoji pass after the requested plugins", () => {
    const requested = () => undefined;
    expect(remarkPluginsForOutboundPrivacy([requested])).toEqual([requested, remarkGitHubEmoji]);
  });
});

describe("authorAvatarSource", () => {
  it("returns GitHub's picture for a github.com login when privacy is off", () => {
    expect(authorAvatarSource("ada-lovelace", "github.com", withFeature(false))).toBe(
      "https://avatars.githubusercontent.com/ada-lovelace?s=64",
    );
  });

  it("returns no picture when privacy is on, so the initials show", () => {
    expect(authorAvatarSource("ada-lovelace", "github.com", withFeature(true))).toBeUndefined();
  });

  it("returns no picture for a missing login or a non-github.com host", () => {
    expect(authorAvatarSource(null, "github.com", withFeature(false))).toBeUndefined();
    expect(authorAvatarSource("ada", "github.example.com", withFeature(false))).toBeUndefined();
  });
});
