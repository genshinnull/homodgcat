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
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildChannelRetryUrl,
    buildNotFoundSectionLink,
    canRetryChannelOnPath,
    formatNotFoundChannelMessage,
    resolveNotFoundChannelSwitch,
    type NotFoundSection,
  } from "@/lib/not-found.ts";
  import {
    buildChannelNavUrl,
    buildTextSearchUrl,
    createDefaultSearchState,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let {
    bundle,
    channel,
    locale,
    reason,
    requested_path,
    resource_id,
    requested_channel,
    section,
    other_channel_match,
  }: NotFoundPageProps = $props();

  const currentUrl = $derived.by(() => {
    if (page.url) {
      return page.url;
    }
    if (typeof window !== "undefined") {
      return `${window.location.pathname}${window.location.search}${window.location.hash}`;
    }
    return requested_path;
  });

  let channelOverride = $derived.by<Channel | null>(() => {
    void currentUrl;
    void channel;
    return null;
  });

  let searchQuery = $derived.by<string>(() => {
    void currentUrl;
    void channel;
    return "";
  });

  const activeChannel = $derived<Channel>(channelOverride ?? channel);
  const channelSelected = $derived(reason !== "channel" || channelOverride !== null);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const effectiveLocale = $derived<Locale>(locale ?? (uiLang === "zh-Hans" ? "CHS" : "EN"));

  const originalChannelName = $derived(t.channels[channel]);
  const originalChannelVersion = $derived(
    channel === "BETA" ? bundle.latest_beta : bundle.latest_rel,
  );

  const channelRecoveryOptions = $derived.by(() => {
    if (reason !== "channel") {
      return [];
    }
    const candidates: readonly Channel[] = bundle.has_beta ? ["REL", "BETA"] : ["REL"];
    return candidates
      .filter((ch) => canRetryChannelOnPath(currentUrl, ch, bundle))
      .map((ch) => ({
        channel: ch,
        label: formatNotFoundChannelMessage(
          t.notFound.channelRecovery.openAction,
          uiLang,
          t.channels[ch],
          ch === "BETA" ? bundle.latest_beta : bundle.latest_rel,
        ),
        href: buildChannelRetryUrl(currentUrl, ch),
      }));
  });

  const headingText = $derived(t.notFound.headings[reason]);

  const descriptionText = $derived.by(() => {
    if (reason === "page") {
      return t.notFound.descriptions.page;
    }
    if (reason === "channel") {
      const hasRecovery = channelRecoveryOptions.length > 0;
      if (requested_channel !== null && requested_channel.length > 0) {
        return formatMessage(
          hasRecovery ? t.notFound.descriptions.channel : t.notFound.descriptions.channelNoOptions,
          { channel: requested_channel },
        );
      }
      return hasRecovery
        ? t.notFound.descriptions.channelGeneric
        : t.notFound.descriptions.channelGenericNoOptions;
    }
    if (resource_id !== null && resource_id.length > 0) {
      return formatNotFoundChannelMessage(
        t.notFound.descriptions[reason],
        uiLang,
        originalChannelName,
        originalChannelVersion,
        { id: resource_id },
      );
    }
    const genericLookup = {
      excel_file: t.notFound.descriptions.excel_fileGeneric,
      excel_diff: t.notFound.descriptions.excel_diffGeneric,
      dialogue_chapter: t.notFound.descriptions.dialogue_chapterGeneric,
      dialogue_series: t.notFound.descriptions.dialogue_seriesGeneric,
      dialogue_activity: t.notFound.descriptions.dialogue_activityGeneric,
      dialogue_tag: t.notFound.descriptions.dialogue_tagGeneric,
      dialogue_collection: t.notFound.descriptions.dialogue_collectionGeneric,
      dialogue_conversation: t.notFound.descriptions.dialogue_conversationGeneric,
    };
    return formatNotFoundChannelMessage(
      genericLookup[reason],
      uiLang,
      originalChannelName,
      originalChannelVersion,
    );
  });

  const otherChannelTitle = $derived(
    other_channel_match !== null
      ? formatNotFoundChannelMessage(
          t.notFound.otherChannel.foundTitle,
          uiLang,
          t.channels[other_channel_match.channel],
          other_channel_match.version,
        )
      : "",
  );

  const otherChannelDescription = $derived.by(() => {
    if (other_channel_match === null) {
      return "";
    }
    const template =
      reason === "excel_diff" && !other_channel_match.is_diff
        ? t.notFound.otherChannel.foundDiffTableOnlyDescription
        : t.notFound.otherChannel.foundDescription;
    return formatNotFoundChannelMessage(
      template,
      uiLang,
      t.channels[other_channel_match.channel],
      other_channel_match.version,
    );
  });

  const otherChannelActionLabel = $derived.by(() => {
    if (other_channel_match === null) {
      return "";
    }
    const template =
      reason === "excel_diff" && !other_channel_match.is_diff
        ? t.notFound.otherChannel.openTableAction
        : t.notFound.otherChannel.openAction;
    return formatNotFoundChannelMessage(
      template,
      uiLang,
      t.channels[other_channel_match.channel],
      other_channel_match.version,
    );
  });

  const hasPrimaryRecoveryCallout = $derived(
    other_channel_match !== null || channelRecoveryOptions.length > 0,
  );

  const sectionLink = $derived(
    buildNotFoundSectionLink(section, activeChannel, effectiveLocale, bundle),
  );

  const homeHref = $derived(buildChannelNavUrl("/", activeChannel));

  const canGoBack = $derived.by(() => {
    void currentUrl;
    if (typeof window === "undefined") {
      return false;
    }
    if (typeof window.navigation?.canGoBack === "boolean") {
      return window.navigation.canGoBack;
    }
    return window.history.length > 1;
  });

  const pageTitle = $derived(`404 — ${t.notFound.pageTitle} — ${t.siteName}`);

  function sectionLabel(target: NotFoundSection): string {
    return t.notFound.actions.sections[target];
  }

  function handleChannelSwitch(next: Channel): void {
    const decision = resolveNotFoundChannelSwitch(
      {
        reason,
        otherChannelMatch: other_channel_match,
        currentUrl,
        bundle,
      },
      next,
    );
    if (decision.kind === "navigate") {
      router.get(decision.url);
      return;
    }
    channelOverride = decision.channel;
  }

  function handleGoBack(): void {
    if (typeof window !== "undefined") {
      window.history.back();
    }
  }

  function handleSearchSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const url = buildTextSearchUrl(
      createDefaultSearchState({
        channel: activeChannel,
        locale: effectiveLocale,
        q: searchQuery,
      }),
    );
    router.get(url);
  }
</script>

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell
  {bundle}
  channel={activeChannel}
  {channelSelected}
  locale={locale ?? undefined}
  activeNav="none"
  onChannelSwitch={handleChannelSwitch}
>
  <div class="mx-auto my-auto flex w-full max-w-2xl flex-col gap-5 py-2 sm:py-6">
    <div class="flex flex-col gap-5 rounded-xl border border-border bg-card p-5 sm:p-6">
      <div class="flex flex-col gap-2.5">
        <div class="flex items-center gap-2">
          <span
            lang="en"
            class="inline-flex items-center rounded-md border border-border bg-surface-subtle px-2 py-0.5 font-mono text-xs font-semibold text-primary tabular-nums"
          >
            404
          </span>
          <span class="text-xs font-medium text-muted-foreground">{t.notFound.statusLabel}</span>
        </div>

        <h1 class="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
          {headingText}
        </h1>

        <p class="text-sm leading-relaxed text-muted-foreground">{descriptionText}</p>

        <div
          class="mt-1 flex flex-col gap-1 rounded-lg border border-border-subtle bg-surface-subtle px-3 py-2 text-xs"
        >
          <span class="font-medium text-muted-foreground">{t.notFound.requestedPathLabel}</span>
          <code class="font-mono break-all text-foreground">{requested_path}</code>
        </div>
      </div>

      {#if other_channel_match !== null}
        <div
          class={cn(
            "flex flex-col gap-3 rounded-lg border p-3.5 sm:flex-row sm:items-center sm:justify-between",
            other_channel_match.channel === "BETA"
              ? "border-beta-channel-border bg-beta-channel/50"
              : "border-primary/30 bg-accent/60",
          )}
        >
          <div class="flex min-w-0 flex-col gap-1">
            <p class="text-sm font-semibold text-foreground">{otherChannelTitle}</p>
            <p class="text-xs leading-relaxed text-muted-foreground">{otherChannelDescription}</p>
          </div>
          <AppLink
            href={other_channel_match.url}
            class={cn(
              buttonVariants({
                variant: other_channel_match.channel === "BETA" ? "outline" : "default",
                size: "default",
              }),
              "h-auto min-h-8 max-w-full shrink-0 py-1.5 text-center whitespace-normal sm:whitespace-nowrap",
              other_channel_match.channel === "BETA" &&
                "border-beta-channel-border bg-beta-channel text-beta-channel-foreground hover:bg-beta-channel/80 hover:text-beta-channel-foreground",
            )}
          >
            <span>{otherChannelActionLabel}</span>
            <ArrowRight class="size-4 shrink-0" aria-hidden="true" />
          </AppLink>
        </div>
      {:else if channelRecoveryOptions.length > 0}
        <div class="flex flex-col gap-2.5 rounded-lg border border-primary/30 bg-accent/50 p-3.5">
          <p class="text-sm font-semibold text-foreground">{t.notFound.channelRecovery.title}</p>
          <div class="flex flex-wrap items-center gap-2">
            {#each channelRecoveryOptions as option (option.channel)}
              <AppLink
                href={option.href}
                class={cn(
                  buttonVariants({
                    variant: option.channel === "REL" ? "default" : "outline",
                    size: "default",
                  }),
                  "h-auto min-h-8 max-w-full py-1.5 text-center whitespace-normal sm:whitespace-nowrap",
                  option.channel === "BETA" &&
                    "border-beta-channel-border bg-beta-channel text-beta-channel-foreground hover:bg-beta-channel/80 hover:text-beta-channel-foreground",
                )}
              >
                <span>{option.label}</span>
                <ArrowRight class="size-4 shrink-0" aria-hidden="true" />
              </AppLink>
            {/each}
          </div>
        </div>
      {/if}

      <div class="flex flex-wrap items-center gap-2">
        {#if canGoBack}
          <Button type="button" variant="outline" onclick={handleGoBack}>
            <ArrowLeft class="size-4" aria-hidden="true" />
            <span>{t.notFound.actions.goBack}</span>
          </Button>
        {/if}

        {#if sectionLink !== null}
          <AppLink
            href={sectionLink.href}
            prefetch
            class={buttonVariants({
              variant: hasPrimaryRecoveryCallout ? "outline" : "default",
              size: "default",
            })}
          >
            {#if sectionLink.section === "excel"}
              <Table2 class="size-4" aria-hidden="true" />
            {:else if sectionLink.section === "text"}
              <Search class="size-4" aria-hidden="true" />
            {:else if sectionLink.section === "dialogue"}
              <MessagesSquare class="size-4" aria-hidden="true" />
            {:else}
              <FileDiff class="size-4" aria-hidden="true" />
            {/if}
            <span>{sectionLabel(sectionLink.section)}</span>
          </AppLink>
        {/if}

        <AppLink
          href={homeHref}
          prefetch
          class={buttonVariants({
            variant: !hasPrimaryRecoveryCallout && sectionLink === null ? "default" : "outline",
            size: "default",
          })}
        >
          <HomeIcon class="size-4" aria-hidden="true" />
          <span>{t.notFound.actions.home}</span>
        </AppLink>
      </div>

      <div class="border-t border-border-subtle pt-4">
        <search class="flex flex-col gap-2">
          <label for="not-found-search" class="text-xs font-medium text-muted-foreground">
            {t.notFound.searchHeading}
          </label>
          <form
            action="/text"
            method="GET"
            onsubmit={handleSearchSubmit}
            class="flex flex-col gap-2 sm:flex-row sm:items-center"
          >
            <input type="hidden" name="locale" value={effectiveLocale} />
            {#if activeChannel === "BETA"}
              <input type="hidden" name="channel" value="BETA" />
            {/if}

            <SearchInput
              id="not-found-search"
              name="q"
              bind:value={searchQuery}
              placeholder={formatMessage(t.portal.searchPlaceholder, { locale: effectiveLocale })}
              class="min-w-0 flex-1"
            />

            <Button type="submit" variant="secondary" class="shrink-0">
              <Search class="size-4" aria-hidden="true" />
              <span>{t.portal.searchSubmit}</span>
            </Button>
          </form>
        </search>
      </div>
    </div>
  </div>
</AppShell>
