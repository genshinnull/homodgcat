<script lang="ts">
  import { page, router } from "@inertiajs/svelte";
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import HomeIcon from "@lucide/svelte/icons/home";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, SearchInput } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import { buttonVariants } from "@/components/ui/button/button.svelte";
  import type { NotFoundPageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as nfLib from "@/lib/not-found.ts";
  import * as searchUrl from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  const SECTION_ICONS: Readonly<Record<nfLib.NotFoundSection, typeof Table2>> = {
    excel: Table2,
    text: Search,
    dialogue: MessagesSquare,
    changelog: FileDiff,
  };

  let p: NotFoundPageProps = $props();
  const currentUrl = $derived(
    page.url ||
      (typeof window !== "undefined"
        ? `${window.location.pathname}${window.location.search}${window.location.hash}`
        : p.requested_path),
  );
  const resetKey = $derived(`${currentUrl}:${p.channel}`);
  let channelOverride = $derived.by<searchUrl.Channel | null>(() => (void resetKey, null));
  let searchQuery = $derived.by(() => (void resetKey, ""));

  const nf = $derived(i18n.t.notFound);
  const activeChannel = $derived<searchUrl.Channel>(channelOverride ?? p.channel);
  const effectiveLocale = $derived<searchUrl.Locale>(
    p.locale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"),
  );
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
  const navActions = $derived([
    ...(sectionLink
      ? [
          {
            href: sectionLink.href,
            label: nf.actions.sections[sectionLink.section],
            Icon: SECTION_ICONS[sectionLink.section],
            primary: !callout,
          },
        ]
      : []),
    {
      href: searchUrl.buildChannelNavUrl("/", activeChannel),
      label: nf.actions.home,
      Icon: HomeIcon,
      primary: !callout && !sectionLink,
    },
  ]);
  const canGoBack = $derived(
    (void currentUrl,
    typeof window !== "undefined" &&
      (typeof window.navigation?.canGoBack === "boolean"
        ? window.navigation.canGoBack
        : window.history.length > 1)),
  );

  function handleChannelSwitch(next: searchUrl.Channel): void {
    const decision = nfLib.resolveNotFoundChannelSwitch(
      { reason: p.reason, otherChannelMatch: p.other_channel_match, currentUrl, bundle: p.bundle },
      next,
    );
    if (decision.kind === "navigate") router.get(decision.url);
    else channelOverride = decision.channel;
  }
</script>

<svelte:head><title>404 — {nf.pageTitle} — {i18n.t.siteName}</title></svelte:head>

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
          <span class="text-xs font-medium text-muted-foreground">{nf.statusLabel}</span>
        </div>
        <h1 class="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
          {copy.heading}
        </h1>
        <p class="text-sm leading-relaxed text-muted-foreground">{copy.description}</p>
        <div
          class="mt-1 flex flex-col gap-1 rounded-lg border border-border-subtle bg-surface-subtle px-3 py-2 text-xs"
        >
          <span class="font-medium text-muted-foreground">{nf.requestedPathLabel}</span>
          <code class="font-mono break-all text-foreground">{p.requested_path}</code>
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
          <div class="flex min-w-0 flex-col gap-1">
            <p class="text-sm font-semibold text-foreground">{callout.title}</p>
            {#if callout.description}
              <p class="text-xs leading-relaxed text-muted-foreground">{callout.description}</p>
            {/if}
          </div>
          <div class="flex flex-wrap items-center gap-2">
            {#each callout.options as opt (opt.channel)}
              <AppLink
                href={opt.href}
                class={cn(
                  buttonVariants({ variant: opt.channel === "BETA" ? "outline" : "default" }),
                  "h-auto min-h-8 max-w-full shrink-0 py-1.5 text-center whitespace-normal sm:whitespace-nowrap",
                  opt.channel === "BETA" &&
                    "border-beta-channel-border bg-beta-channel text-beta-channel-foreground hover:bg-beta-channel/80 hover:text-beta-channel-foreground",
                )}
              >
                <span>{opt.label}</span>
                <ArrowRight class="size-4 shrink-0" aria-hidden="true" />
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}

      <div class="flex flex-wrap items-center gap-2">
        {#if canGoBack}
          <Button
            type="button"
            variant="outline"
            onclick={() => typeof window !== "undefined" && window.history.back()}
          >
            <ArrowLeft class="size-4" aria-hidden="true" />
            <span>{nf.actions.goBack}</span>
          </Button>
        {/if}
        {#each navActions as act (act.href)}
          <AppLink
            href={act.href}
            prefetch
            class={buttonVariants({ variant: act.primary ? "default" : "outline" })}
          >
            <act.Icon class="size-4" aria-hidden="true" />
            <span>{act.label}</span>
          </AppLink>
        {/each}
      </div>

      <div class="border-t border-border-subtle pt-4">
        <search class="flex flex-col gap-2">
          <label for="not-found-search" class="text-xs font-medium text-muted-foreground">
            {nf.searchHeading}
          </label>
          <form
            action="/text"
            method="GET"
            onsubmit={(e) => (
              e.preventDefault(),
              router.get(
                searchUrl.buildTextSearchUrl(
                  searchUrl.createDefaultSearchState({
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
            <Button type="submit" variant="secondary" class="shrink-0">
              <Search class="size-4" aria-hidden="true" />
              <span>{i18n.t.portal.searchSubmit}</span>
            </Button>
          </form>
        </search>
      </div>
    </div>
  </div>
</AppShell>
