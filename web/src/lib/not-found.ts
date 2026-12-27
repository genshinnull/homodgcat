import type * as G from "@/generated/types";
import { formatMessage, type Messages, type UiLang } from "@/lib/i18n.svelte.ts";
import {
  buildChannelNavUrl,
  channelHasDialogue,
  type Channel,
  type Locale,
} from "@/lib/search-url.ts";

export type NotFoundSection = NonNullable<G.NotFoundPageProps["section"]>;
type RetryBundle = Pick<G.BundleInfo, "has_beta" | "has_rel_dialogue" | "has_beta_dialogue">;
const SIMPLE_PATHS: Readonly<Partial<Record<NotFoundSection, string>>> = {
  excel: "/excel",
  text: "/text",
  changelog: "/changelog",
};

export function safeDecodePath(rawPath: string): string {
  try {
    return decodeURIComponent(rawPath);
  } catch {
    return rawPath;
  }
}

function splitUrlParts(rawUrl: string) {
  const [, rawPath = "", query = "", hash = ""] =
    /^([^?#]*)(?:\?([^#]*))?(#.*)?$/.exec(rawUrl) ?? [];
  return { pathname: /^\/(?![/\\])/.test(rawPath) ? rawPath : "/", query, hash };
}
export const isDialogueNotFoundPath = (rawUrl: string) =>
  /^(?:\/dialogue(?:\/|$)|\/changelog\/dialogue\/*$)/.test(splitUrlParts(rawUrl).pathname);
export function buildChannelRetryUrl(rawUrl: string, channel: Channel): string {
  const { pathname, query, hash } = splitUrlParts(rawUrl);
  const params = new URLSearchParams(query);
  if (channel === "BETA") params.set("channel", "BETA");
  else params.delete("channel");
  const qs = params.toString();
  return `${qs ? `${pathname}?${qs}` : pathname}${hash}`;
}
export const canRetryChannelOnPath = (rawUrl: string, ch: Channel, bundle: RetryBundle) =>
  isDialogueNotFoundPath(rawUrl)
    ? channelHasDialogue(bundle, ch)
    : ch === "BETA"
      ? bundle.has_beta
      : true;

export function resolveNotFoundChannelSwitch(
  o: Readonly<{
    reason: G.NotFoundPageProps["reason"];
    otherChannelMatch: G.NotFoundChannelMatch | null;
    currentUrl: string;
    bundle: RetryBundle;
  }>,
  next: Channel,
) {
  if (o.otherChannelMatch?.channel === next)
    return { kind: "navigate" as const, url: o.otherChannelMatch.url };
  if (o.reason === "channel" && canRetryChannelOnPath(o.currentUrl, next, o.bundle))
    return { kind: "navigate" as const, url: buildChannelRetryUrl(o.currentUrl, next) };
  return { kind: "local" as const, channel: next };
}

export function buildNotFoundSectionLink(
  section: NotFoundSection | null,
  ch: Channel,
  locale: Locale,
  bundle: Pick<G.BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">,
) {
  if (section === null) return null;
  const simple = SIMPLE_PATHS[section];
  if (simple) return { section, href: buildChannelNavUrl(simple, ch, locale) };
  const dlgCh: Channel = channelHasDialogue(bundle, ch)
    ? ch
    : ch === "REL" && bundle.has_beta_dialogue
      ? "BETA"
      : "REL";
  return {
    section,
    href: buildChannelNavUrl("/dialogue", dlgCh, locale, {
      allowBetaDialogue: bundle.has_beta_dialogue,
    }),
  };
}

export const formatNotFoundChannelMessage = (
  tpl: string,
  lang: UiLang,
  chName: string,
  ver: string | null,
  extra?: Readonly<Record<string, string | number>>,
) =>
  formatMessage(
    ver === null && lang === "zh-Hans" ? tpl.replaceAll("{channel} ", "{channel}") : tpl,
    { ...extra, channel: ver ? `${chName} ${ver}` : chName },
  );

export function formatNotFoundCopy(
  p: Pick<
    G.NotFoundPageProps,
    "bundle" | "channel" | "reason" | "resource_id" | "requested_channel" | "other_channel_match"
  > & { readonly currentUrl: string },
  uiLang: UiLang,
  t: Messages,
) {
  const { bundle, channel, reason, other_channel_match: other, currentUrl } = p;
  const { descriptions: d, otherChannel: oc, channelRecovery: cr } = t.notFound;
  const ver = (ch: Channel) => (ch === "BETA" ? bundle.latest_beta : bundle.latest_rel);
  const fmtCh = (tpl: string, ch: Channel, v: string | null, extra?: Record<string, string>) =>
    formatNotFoundChannelMessage(tpl, uiLang, t.channels[ch], v, extra);
  const channels: readonly Channel[] = bundle.has_beta ? ["REL", "BETA"] : ["REL"];
  const channelRecoveryOptions =
    reason === "channel"
      ? channels
          .filter((ch) => canRetryChannelOnPath(currentUrl, ch, bundle))
          .map((ch) => ({
            channel: ch,
            label: fmtCh(cr.openAction, ch, ver(ch)),
            href: buildChannelRetryUrl(currentUrl, ch),
          }))
      : [];
  const hasRec = channelRecoveryOptions.length > 0;
  const description =
    reason === "page"
      ? d.page
      : reason === "channel"
        ? p.requested_channel
          ? formatMessage(hasRec ? d.channel : d.channelNoOptions, { channel: p.requested_channel })
          : hasRec
            ? d.channelGeneric
            : d.channelGenericNoOptions
        : p.resource_id
          ? fmtCh(d[reason], channel, ver(channel), { id: p.resource_id })
          : fmtCh(d[`${reason}Generic`], channel, ver(channel));
  const diffOnly = reason === "excel_diff" && !other?.is_diff;
  const fmtO = (tpl: string) => fmtCh(tpl, other!.channel, other!.version);
  return {
    heading: t.notFound.headings[reason],
    description,
    channelRecoveryOptions,
    otherChannel: other
      ? {
          title: fmtO(oc.foundTitle),
          description: fmtO(diffOnly ? oc.foundDiffTableOnlyDescription : oc.foundDescription),
          actionLabel: fmtO(diffOnly ? oc.openTableAction : oc.openAction),
        }
      : null,
  };
}
