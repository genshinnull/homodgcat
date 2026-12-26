import type { BundleInfo, NotFoundChannelMatch, NotFoundPageProps } from "@/generated/types";
import { formatMessage, type Messages, type UiLang } from "@/lib/i18n.svelte.ts";
import {
  buildChannelNavUrl,
  channelHasDialogue,
  type Channel,
  type Locale,
} from "@/lib/search-url.ts";

export type NotFoundSection = NonNullable<NotFoundPageProps["section"]>;
export type NotFoundCopy = ReturnType<typeof formatNotFoundCopy>;

const SIMPLE_SECTION_PATHS: Readonly<Partial<Record<NotFoundSection, string>>> = {
  excel: "/excel",
  text: "/text",
  changelog: "/changelog",
};

function splitUrlParts(rawUrl: string) {
  const hashIdx = rawUrl.indexOf("#");
  const beforeHash = hashIdx === -1 ? rawUrl : rawUrl.slice(0, hashIdx);
  const qIdx = beforeHash.indexOf("?");
  const rawPath = qIdx === -1 ? beforeHash : beforeHash.slice(0, qIdx);
  const safePath =
    rawPath === "/" ||
    (rawPath.startsWith("/") && !rawPath.startsWith("//") && !rawPath.startsWith("/\\"))
      ? rawPath
      : "/";
  return {
    pathname: safePath,
    query: qIdx === -1 ? "" : beforeHash.slice(qIdx + 1),
    hash: hashIdx === -1 ? "" : rawUrl.slice(hashIdx),
  };
}

export function isDialogueNotFoundPath(rawUrl: string): boolean {
  const p = splitUrlParts(rawUrl).pathname;
  const trimmed = p.length > 1 ? p.replace(/\/+$/, "") : p;
  return (
    trimmed === "/dialogue" || trimmed.startsWith("/dialogue/") || trimmed === "/changelog/dialogue"
  );
}

export function buildChannelRetryUrl(rawUrl: string, channel: Channel): string {
  const { pathname, query, hash } = splitUrlParts(rawUrl);
  const params = new URLSearchParams(query);
  if (channel === "BETA") params.set("channel", "BETA");
  else params.delete("channel");
  const qs = params.toString();
  return `${qs ? `${pathname}?${qs}` : pathname}${hash}`;
}

export const canRetryChannelOnPath = (
  rawUrl: string,
  channel: Channel,
  bundle: Pick<BundleInfo, "has_beta" | "has_rel_dialogue" | "has_beta_dialogue">,
): boolean =>
  isDialogueNotFoundPath(rawUrl)
    ? channelHasDialogue(bundle, channel)
    : channel === "BETA"
      ? bundle.has_beta
      : true;

export function resolveNotFoundChannelSwitch(
  options: {
    readonly reason: NotFoundPageProps["reason"];
    readonly otherChannelMatch: NotFoundChannelMatch | null;
    readonly currentUrl: string;
    readonly bundle: Pick<BundleInfo, "has_beta" | "has_rel_dialogue" | "has_beta_dialogue">;
  },
  nextChannel: Channel,
):
  | { readonly kind: "navigate"; readonly url: string }
  | { readonly kind: "local"; readonly channel: Channel } {
  if (options.otherChannelMatch?.channel === nextChannel) {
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
) {
  if (section === null) return null;
  const simplePath = SIMPLE_SECTION_PATHS[section];
  if (simplePath) return { section, href: buildChannelNavUrl(simplePath, channel, locale) };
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

export const formatNotFoundChannelMessage = (
  template: string,
  lang: UiLang,
  channelName: string,
  version: string | null,
  extraParams?: Readonly<Record<string, string | number>>,
): string =>
  formatMessage(
    version === null && lang === "zh-Hans"
      ? template.replaceAll("{channel} ", "{channel}")
      : template,
    { ...extraParams, channel: version ? `${channelName} ${version}` : channelName },
  );

export function formatNotFoundCopy(
  p: Pick<
    NotFoundPageProps,
    "bundle" | "channel" | "reason" | "resource_id" | "requested_channel" | "other_channel_match"
  > & { readonly currentUrl: string },
  uiLang: UiLang,
  t: Messages,
) {
  const { bundle, channel, reason, other_channel_match: other, currentUrl } = p;
  const chVer = (ch: Channel) => (ch === "BETA" ? bundle.latest_beta : bundle.latest_rel);
  const fmtCh = (tpl: string, ch: Channel, ver: string | null, extra?: Record<string, string>) =>
    formatNotFoundChannelMessage(tpl, uiLang, t.channels[ch], ver, extra);
  const nf = t.notFound;

  const channelRecoveryOptions =
    reason === "channel"
      ? ((bundle.has_beta ? ["REL", "BETA"] : ["REL"]) as readonly Channel[])
          .filter((ch) => canRetryChannelOnPath(currentUrl, ch, bundle))
          .map((ch) => ({
            channel: ch,
            label: fmtCh(nf.channelRecovery.openAction, ch, chVer(ch)),
            href: buildChannelRetryUrl(currentUrl, ch),
          }))
      : [];

  let description: string;
  if (reason === "page") {
    description = nf.descriptions.page;
  } else if (reason === "channel") {
    const hasRec = channelRecoveryOptions.length > 0;
    description = p.requested_channel
      ? formatMessage(hasRec ? nf.descriptions.channel : nf.descriptions.channelNoOptions, {
          channel: p.requested_channel,
        })
      : hasRec
        ? nf.descriptions.channelGeneric
        : nf.descriptions.channelGenericNoOptions;
  } else if (p.resource_id) {
    description = fmtCh(nf.descriptions[reason], channel, chVer(channel), { id: p.resource_id });
  } else {
    description = fmtCh(nf.descriptions[`${reason}Generic`], channel, chVer(channel));
  }

  const diffTableOnly = reason === "excel_diff" && !other?.is_diff;
  const fmtOther = (tpl: string) => fmtCh(tpl, other!.channel, other!.version);
  return {
    heading: nf.headings[reason],
    description,
    channelRecoveryOptions,
    otherChannel: other
      ? {
          title: fmtOther(nf.otherChannel.foundTitle),
          description: fmtOther(
            diffTableOnly
              ? nf.otherChannel.foundDiffTableOnlyDescription
              : nf.otherChannel.foundDescription,
          ),
          actionLabel: fmtOther(
            diffTableOnly ? nf.otherChannel.openTableAction : nf.otherChannel.openAction,
          ),
        }
      : null,
  };
}
