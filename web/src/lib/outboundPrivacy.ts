/**
 * Outbound privacy: with the server's `outbound_privacy` feature on, the web makes no image
 * requests to GitHub's emoji and avatar hosts, and GitHub attachments stay links.
 */

import { type ComponentType, createElement, type FunctionComponent, useMemo } from "react";
import { defaultRemarkPlugins } from "streamdown";
import type { PluggableList } from "unified";

import { isBootFallbackInfo } from "@/lib/bootCapabilities";
import {
  BOOT_FALLBACK_SERVER_INFO,
  isFeatureEnabled,
  isServerInfoRequested,
  type ServerInfo,
} from "@/lib/capabilities";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { rehypeGitHubEmoji, remarkGitHubEmoji } from "@/lib/githubEmojiShortcodes";
import { githubAvatarUrl } from "@/pullRequestList/pullRequestListPageModel";

/** Whether outbound privacy applies: on while the app awaits the server, then as it says. */
export function outboundPrivacyOn(info: ServerInfo | "loading"): boolean {
  if (info === "loading") return isServerInfoRequested();
  return (
    isBootFallbackInfo(info) ||
    info === BOOT_FALLBACK_SERVER_INFO ||
    isFeatureEnabled(info, "outbound_privacy")
  );
}

/** The markdown props through which a renderer requests GitHub images. */
interface GitHubImageProps {
  allowGitHubAttachmentImages?: boolean;
  rehypePluginsAfterSanitizing?: PluggableList;
  remarkPlugins?: PluggableList;
}

/**
 * `Markdown` without GitHub image requests while privacy is on: attachments stay links, and the
 * GitHub emoji plugin gives way to the glyph-only pass, which turns `:tada:` into its glyph and
 * leaves picture emoji such as `:shipit:` and raw HTML as typed. Off, the props pass unchanged.
 */
export function withOutboundPrivacy<Props extends GitHubImageProps>(
  Markdown: ComponentType<Props>,
): FunctionComponent<Props> {
  return function OutboundPrivacyMarkdown(props: Props) {
    const outboundPrivacy = outboundPrivacyOn(useServerInfo());
    const { rehypePluginsAfterSanitizing: rehype, remarkPlugins: remark } = props;
    // Memoized so an unchanged message is not rendered again.
    const overrides = useMemo(
      () =>
        outboundPrivacy
          ? {
              allowGitHubAttachmentImages: false,
              rehypePluginsAfterSanitizing: rehype?.filter(
                (plugin) => plugin !== rehypeGitHubEmoji,
              ),
              remarkPlugins: rehype?.includes(rehypeGitHubEmoji)
                ? [...(remark ?? Object.values(defaultRemarkPlugins)), remarkGitHubEmoji]
                : remark,
            }
          : undefined,
      [outboundPrivacy, rehype, remark],
    );
    // Streamdown ignores changed plugins, so a switch has to mount the message again.
    return createElement(Markdown, { ...props, ...overrides, key: String(outboundPrivacy) });
  };
}

/** An author's GitHub picture, or undefined with privacy on so the initials show instead. */
export function useAuthorAvatarSource(
  login: string | null,
  host: string | null | undefined,
): string | undefined {
  const outboundPrivacy = outboundPrivacyOn(useServerInfo());
  if (login === null || outboundPrivacy) return undefined;
  return githubAvatarUrl(login, host);
}
