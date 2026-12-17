/**
 * Outbound privacy: with the server's `outbound_privacy` feature on, the web makes no image
 * requests to GitHub's emoji and avatar hosts, and GitHub attachments stay links.
 */

import { useMemo } from "react";
import { defaultRemarkPlugins } from "streamdown";
import type { PluggableList } from "unified";

import { isFeatureEnabled, type ServerInfo } from "@/lib/capabilities";
import { rehypeGitHubEmoji, remarkGitHubEmoji } from "@/lib/githubEmojiShortcodes";
import { githubAvatarUrl } from "@/pullRequestList/pullRequestListPageModel";

/** Whether the server turns outbound privacy on; false while the probe loads. */
export function outboundPrivacyOn(info: ServerInfo | "loading"): boolean {
  return isFeatureEnabled(info, "outbound_privacy");
}

/**
 * The rehype plugins to run after sanitizing. With privacy on, the GitHub emoji plugin is dropped,
 * so every `:shortcode:` stays as typed text. Off, the same array comes back.
 */
export function rehypePluginsForOutboundPrivacy<Plugin>(
  plugins: readonly Plugin[],
  outboundPrivacy: boolean,
): readonly Plugin[] {
  return outboundPrivacy ? plugins.filter((plugin) => plugin !== rehypeGitHubEmoji) : plugins;
}

/**
 * The remark plugins to run with privacy on: the glyph-only emoji pass, which turns `:tada:` into
 * its glyph and leaves picture emoji such as `:shipit:` as typed. Raw HTML is not rewritten.
 */
export function remarkPluginsForOutboundPrivacy(plugins: PluggableList): PluggableList {
  return [...plugins, remarkGitHubEmoji];
}

/**
 * The renderer's requested remark plugins. While privacy is on, a renderer that runs the GitHub
 * emoji plugin gets the glyph-only pass in its place; other renderers keep shortcodes as typed.
 */
export function useRemarkPluginsForOutboundPrivacy(
  requested: PluggableList | undefined,
  rehypePluginsAfterSanitizing: readonly unknown[] | undefined,
  outboundPrivacy: boolean,
): PluggableList | undefined {
  const replacesGitHubEmoji =
    outboundPrivacy && (rehypePluginsAfterSanitizing?.includes(rehypeGitHubEmoji) ?? false);
  return useMemo(
    () =>
      replacesGitHubEmoji
        ? remarkPluginsForOutboundPrivacy(requested ?? Object.values(defaultRemarkPlugins))
        : requested,
    [requested, replacesGitHubEmoji],
  );
}

/** An author's GitHub picture, or undefined with privacy on so the initials show instead. */
export function authorAvatarSource(
  login: string | null,
  host: string | null | undefined,
  info: ServerInfo | "loading",
): string | undefined {
  if (login === null || outboundPrivacyOn(info)) return undefined;
  return githubAvatarUrl(login, host);
}
