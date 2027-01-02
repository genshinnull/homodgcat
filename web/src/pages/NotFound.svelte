<script lang="ts">
  import { page, router } from "@inertiajs/svelte";
  import HomeIcon from "@lucide/svelte/icons/home";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, localeSwitcher, pathWbr, SearchInput } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { NotFoundPageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as nfLib from "@/lib/not-found.ts";
  import * as su from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const ICONS: Readonly<Record<nfLib.NotFoundSection, typeof Ic.Table2>> = {
    excel: Ic.Table2,
    text: Ic.Search,
    dialogue: Ic.MessagesSquare,
    changelog: Ic.FileDiff,
  };
  const QUICK_SECTIONS: readonly nfLib.NotFoundSection[] = [
    "text",
    "dialogue",
    "excel",
    "changelog",
  ];

  let p: NotFoundPageProps = $props();
  const currentUrl = $derived(
    page.url ||
      (typeof window !== "undefined"
        ? `${window.location.pathname}${window.location.search}${window.location.hash}`
        : p.requested_path),
  );
  const resetKey = $derived(`${currentUrl}:${p.channel}`);
  let channelOverride = $derived.by<su.Channel | null>(() => (void resetKey, null));
  let searchLocaleOverride = $derived.by<su.Locale | null>(() => (void resetKey, null));
  let searchQuery = $derived.by(() => (void resetKey, ""));
  const nf = $derived(i18n.t.notFound);
  const activeChannel = $derived<su.Channel>(channelOverride ?? p.channel);
  const effectiveLocale = $derived<su.Locale>(
    searchLocaleOverride ?? p.locale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"),
  );
  const decodedPath = $derived(nfLib.safeDecodePath(p.requested_path));
  const copy = $derived(nfLib.formatNotFoundCopy({ ...p, currentUrl }, i18n.lang, i18n.t));
  const callout = $derived(
    p.other_channel_match && copy.otherChannel
      ? {
          title: copy.otherChannel.title,
          description: copy.otherChannel.description,
          isBeta: p.other_channel_match.channel === "BETA",
          inline: true,
          options: [
            {
              channel: p.other_channel_match.channel,
              href: p.other_channel_match.url,
              label: copy.otherChannel.actionLabel,
            },
          ],
        }
      : copy.channelRecoveryOptions.length
        ? {
            title: nf.channelRecovery.title,
            description: null,
            isBeta: false,
            inline: false,
            options: copy.channelRecoveryOptions,
          }
        : null,
  );
  const sectionLink = $derived(
    nfLib.buildNotFoundSectionLink(p.section, activeChannel, effectiveLocale, p.bundle),
  );
  const quickSections = $derived(
    p.section === null
      ? QUICK_SECTIONS.filter(
          (sec) => sec !== "dialogue" || p.bundle.has_rel_dialogue || p.bundle.has_beta_dialogue,
        )
          .map((sec) =>
            nfLib.buildNotFoundSectionLink(sec, activeChannel, effectiveLocale, p.bundle),
          )
          .filter((item): item is NonNullable<typeof item> => item !== null)
      : [],
  );
  const navActions = $derived([
    ...(sectionLink
      ? [
          {
            href: sectionLink.href,
            label: nf.actions.sections[sectionLink.section],
            Icon: ICONS[sectionLink.section],
            primary: !callout,
          },
        ]
      : []),
    {
      href: su.buildChannelNavUrl("/", activeChannel),
      label: nf.actions.home,
      Icon: HomeIcon,
      primary: !callout && !sectionLink,
    },
  ]);
  const canGoBack = $derived(
    (
      void currentUrl,
      typeof window !== "undefined" &&
        (typeof window.navigation?.canGoBack === "boolean"
          ? window.navigation.canGoBack
          : window.history.length > 1)
    ),
  );
  function handleChannelSwitch(next: su.Channel): void {
    const decision = nfLib.resolveNotFoundChannelSwitch(
      { reason: p.reason, otherChannelMatch: p.other_channel_match, currentUrl, bundle: p.bundle },
      next,
    );
    if (decision.kind === "navigate") router.get(decision.url);
    else channelOverride = decision.channel;
  }
</script>

<svelte:head>
  <title>404 — {nf.headings.page} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={activeChannel}
  channelSelected={p.reason !== "channel" || channelOverride !== null}
  locale={p.locale ?? undefined}
  activeNav="none"
  onChannelSwitch={handleChannelSwitch}
>
  <div class="mx-auto my-auto flex w-full max-w-2xl flex-col gap-5 py-2 sm:py-6">
    <div class="archival-card flex flex-col gap-5 p-5 sm:p-6">
      <div class="flex flex-col gap-2.5">
        <div class="flex items-center gap-2">
          <span
            lang="en"
            class="archival-code border-border px-2 py-0.5 text-xs font-semibold text-primary tabular-nums"
          >
            404
          </span>
          <span class="ui-kicker">{nf.statusLabel}</span>
        </div>
        <h1 class="ui-h1 text-foreground sm:text-2xl">{copy.heading}</h1>
        <p class="text-sm leading-relaxed text-muted-foreground">{copy.description}</p>
        <div class="ui-panel-subtle ui-stack-xs mt-1 px-3 py-2 text-xs">
          <span class="ui-kicker">{nf.requestedPathLabel}</span>
          <code class="font-mono break-words text-foreground">{@render pathWbr(decodedPath)}</code>
        </div>
      </div>
      {#if callout}
        <div
          class={cn(
            "flex flex-col rounded-lg border p-3.5",
            callout.inline ? "gap-3 sm:flex-row sm:items-center sm:justify-between" : "gap-2.5",
            callout.isBeta
              ? "border-beta-channel-border bg-beta-channel/50"
              : "border-primary/30 bg-accent/55",
          )}
        >
          <div class="ui-stack-xs min-w-0">
            <p class="text-sm font-semibold text-foreground">{callout.title}</p>
            {#if callout.description}
              <p class="text-xs leading-relaxed text-muted-foreground">
                {callout.description}
              </p>
            {/if}
          </div>
          <div class="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
            {#each callout.options as opt (opt.channel)}
              <AppLink
                href={opt.href}
                data-variant={opt.channel === "BETA" ? "beta" : "primary"}
                class="ui-btn h-auto min-h-9 w-full max-w-full py-1.5 text-center text-sm whitespace-normal sm:min-h-8 sm:w-auto sm:whitespace-nowrap"
              >
                {opt.label}<Ic.ArrowRight class="size-4 shrink-0" />
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}
      <div class="ui-row">
        {#if canGoBack}
          <button
            type="button"
            onclick={() => typeof window !== "undefined" && window.history.back()}
            class="ui-btn text-sm"
          >
            <Ic.ArrowLeft class="size-4" />{nf.actions.goBack}
          </button>
        {/if}
        {#each navActions as act (act.href)}
          <AppLink
            href={act.href}
            prefetch
            data-variant={act.primary ? "primary" : undefined}
            class="ui-btn text-sm"
          >
            <act.Icon class="size-4" />{act.label}
          </AppLink>
        {/each}
      </div>
      {#if quickSections.length > 0}
        <div class="ui-stack-sm border-t border-border-subtle pt-4">
          <span class="ui-kicker">{nf.quickSectionsHeading}</span>
          <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {#each quickSections as item (item.section)}
              {const Icon = $derived(ICONS[item.section])}
              <AppLink
                href={item.href}
                prefetch
                data-variant="subtle"
                class="ui-btn h-auto min-h-9 justify-start px-3 py-2 text-[0.8125rem] md:text-xs"
              >
                <Icon class="size-3.5 shrink-0 text-primary" />
                <span class="truncate">{i18n.t.nav[item.section]}</span>
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}
      <div class="border-t border-border-subtle pt-4">
        <search class="ui-stack-sm">
          <div class="ui-between">
            <label for="not-found-search" class="ui-kicker">{nf.searchHeading}</label>
            {@render localeSwitcher(
              effectiveLocale,
              (loc) => (searchLocaleOverride = loc),
              undefined,
              { size: "sm" },
            )}
          </div>
          <form
            action="/text"
            method="GET"
            onsubmit={(e) => (
              e.preventDefault(),
              router.get(
                su.buildTextSearchUrl(
                  su.createDefaultSearchState({
                    channel: activeChannel,
                    locale: effectiveLocale,
                    q: searchQuery,
                  }),
                ),
              )
            )}
            class="flex flex-col gap-2 sm:flex-row sm:items-center"
          >
            <input type="hidden" name="locale" value={effectiveLocale} />
            {#if activeChannel === "BETA"}<input type="hidden" name="channel" value="BETA" />{/if}
            <SearchInput
              id="not-found-search"
              name="q"
              bind:value={searchQuery}
              placeholder={i18n.fmt(i18n.t.portal.searchPlaceholder, { locale: effectiveLocale })}
              class="min-w-0 flex-1"
            />
            <button
              type="submit"
              data-variant="secondary"
              class="ui-btn min-h-10 text-sm sm:min-h-0"
            >
              <Ic.Search class="size-4" />{i18n.t.portal.searchSubmit}
            </button>
          </form>
        </search>
      </div>
    </div>
  </div>
</AppShell>
