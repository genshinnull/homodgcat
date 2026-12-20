import type { BundleInfo, NotFoundChannelMatch, NotFoundPageProps } from "@/generated/types";
import { formatMessage, type UiLang } from "@/lib/i18n.svelte.ts";
import {
  buildChannelNavUrl,
  channelHasDialogue,
  type Channel,
  type Locale,
} from "@/lib/search-url.ts";

export type NotFoundReason = NotFoundPageProps["reason"];
export type NotFoundSection = NonNullable<NotFoundPageProps["section"]>;

export type NotFoundChannelSwitchResult =
  | { readonly kind: "navigate"; readonly url: string }
  | { readonly kind: "local"; readonly channel: Channel };

export interface NotFoundSectionLink {
  readonly section: NotFoundSection;
  readonly href: string;
}

function splitUrlParts(rawUrl: string): {
  readonly pathname: string;
  readonly query: string;
  readonly hash: string;
} {
  const hashIndex = rawUrl.indexOf("#");
  const beforeHash = hashIndex === -1 ? rawUrl : rawUrl.slice(0, hashIndex);
  const hash = hashIndex === -1 ? "" : rawUrl.slice(hashIndex);
  const queryIndex = beforeHash.indexOf("?");
  const rawPath = queryIndex === -1 ? beforeHash : beforeHash.slice(0, queryIndex);
  const query = queryIndex === -1 ? "" : beforeHash.slice(queryIndex + 1);
  const safePath =
    rawPath === "/" ||
    (rawPath.startsWith("/") && !rawPath.startsWith("//") && !rawPath.startsWith("/\\"))
      ? rawPath
      : "/";
  return { pathname: safePath, query, hash };
}

export function isDialogueNotFoundPath(rawUrl: string): boolean {
  const { pathname } = splitUrlParts(rawUrl);
  const trimmed = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  return (
    trimmed === "/dialogue" || trimmed.startsWith("/dialogue/") || trimmed === "/changelog/dialogue"
  );
}

export function buildChannelRetryUrl(rawUrl: string, channel: Channel): string {
  const { pathname, query, hash } = splitUrlParts(rawUrl);
  const params = new URLSearchParams(query);
  if (channel === "BETA") {
    params.set("channel", "BETA");
  } else {
    params.delete("channel");
  }
  const qs = params.toString();
  const base = qs ? `${pathname}?${qs}` : pathname;
  return `${base}${hash}`;
}

export function canRetryChannelOnPath(
  rawUrl: string,
  channel: Channel,
  bundle: Pick<BundleInfo, "has_beta" | "has_rel_dialogue" | "has_beta_dialogue">,
): boolean {
  if (isDialogueNotFoundPath(rawUrl)) {
    return channelHasDialogue(bundle, channel);
  }
  return channel === "BETA" ? bundle.has_beta : true;
}

export function resolveNotFoundChannelSwitch(
  options: {
    readonly reason: NotFoundReason;
    readonly otherChannelMatch: NotFoundChannelMatch | null;
    readonly currentUrl: string;
    readonly bundle: Pick<BundleInfo, "has_beta" | "has_rel_dialogue" | "has_beta_dialogue">;
  },
  nextChannel: Channel,
): NotFoundChannelSwitchResult {
  if (options.otherChannelMatch !== null && options.otherChannelMatch.channel === nextChannel) {
    return { kind: "navigate", url: options.otherChannelMatch.url };
  }
  if (
    options.reason === "channel" &&
    canRetryChannelOnPath(options.currentUrl, nextChannel, options.bundle)
  ) {
    return { kind: "navigate", url: buildChannelRetryUrl(options.currentUrl, nextChannel) };
  }
  return { kind: "local", channel: nextChannel };
}

export function buildNotFoundSectionLink(
  section: NotFoundSection | null,
  channel: Channel,
  locale: Locale,
  bundle: Pick<BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">,
): NotFoundSectionLink | null {
  if (section === null) {
    return null;
  }
  if (section === "excel") {
    return { section, href: buildChannelNavUrl("/excel", channel, locale) };
  }
  if (section === "text") {
    return { section, href: buildChannelNavUrl("/text", channel, locale) };
  }
  if (section === "changelog") {
    return { section, href: buildChannelNavUrl("/changelog", channel, locale) };
  }
  const dialogueChannel: Channel = channelHasDialogue(bundle, channel)
    ? channel
    : channel === "REL" && bundle.has_beta_dialogue
      ? "BETA"
      : "REL";
  return {
    section,
    href: buildChannelNavUrl("/dialogue", dialogueChannel, locale, {
      allowBetaDialogue: bundle.has_beta_dialogue,
    }),
  };
}

export function formatNotFoundChannelMessage(
  template: string,
  lang: UiLang,
  channelName: string,
  version: string | null,
  extraParams?: Readonly<Record<string, string | number>>,
): string {
  const normalizedTemplate =
    version === null && lang === "zh-Hans"
      ? template.replaceAll("{channel} ", "{channel}")
      : template;
  const channelLabel = version ? `${channelName} ${version}` : channelName;
  return formatMessage(normalizedTemplate, {
    ...extraParams,
    channel: channelLabel,
  });
}
