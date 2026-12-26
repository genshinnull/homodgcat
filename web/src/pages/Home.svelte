<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import Blocks from "@lucide/svelte/icons/blocks";
  import FileClock from "@lucide/svelte/icons/file-clock";
  import Hash from "@lucide/svelte/icons/hash";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Table2 from "@lucide/svelte/icons/table-2";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, LocaleSwitcher, SearchInput, StatusBadge } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { HomePageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as searchUrl from "@/lib/search-url.ts";
  import { formatLaggingTextSource, laggingTextSources } from "@/lib/sources.ts";
  import { cn } from "@/lib/utils.ts";

  const CARD_CLS =
    "archival-card group flex flex-col justify-between p-4 transition-colors hover:border-primary/50 hover:bg-surface-subtle";

  let p: HomePageProps = $props();
  let manualLocale = $state<searchUrl.Locale | null>(null);
  let queryText = $state("");

  const pt = $derived(i18n.t.portal);
  const ps = $derived(p.patch_summary);
  const loc = $derived<searchUrl.Locale>(manualLocale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"));
  const pick = <T>(en: T, chs: T): T => (loc === "EN" ? en : chs);
  const toSearch = (over = {}, opts = {}) =>
    searchUrl.buildTextSearchUrl(
      searchUrl.createDefaultSearchState({ channel: p.channel, locale: loc, ...over }),
      opts,
    );
  const navUrl = (path: string, ch = p.channel) =>
    searchUrl.buildChannelNavUrl(path, ch, loc, { allowBetaDialogue: p.bundle.has_beta_dialogue });
  const fmtWin = (from?: string | null) =>
    from && ps.to_version ? `${from} → ${ps.to_version}` : null;

  const otherCh = $derived<searchUrl.Channel>(p.channel === "REL" ? "BETA" : "REL");
  const otherHasDial = $derived(
    (otherCh === "BETA" ? p.bundle.has_beta : true) &&
      searchUrl.channelHasDialogue(p.bundle, otherCh),
  );
  const dialCh = (hasCurr: boolean): searchUrl.Channel =>
    hasCurr ? p.channel : otherHasDial ? otherCh : p.channel;
  const laggingItems = $derived(laggingTextSources(p.bundle, p.channel));

  const versionBadge = $derived(
    p.archive_stats.earliest_version && p.bundle.latest_rel
      ? i18n.count(pt.versionRangeBadge, p.archive_stats.version_count, {
          earliest: p.archive_stats.earliest_version,
          latest: p.bundle.latest_rel,
        })
      : i18n.count(pt.versionCountBadge, p.archive_stats.version_count),
  );
  const pageTitle = $derived.by(() => {
    const parts = [
      p.bundle.latest_rel && `${i18n.t.channels.REL} ${p.bundle.latest_rel}`,
      p.bundle.latest_beta && `${i18n.t.channels.BETA} ${p.bundle.latest_beta}`,
    ].filter(Boolean);
    return parts.length ? `${i18n.t.siteName} — ${parts.join(" / ")}` : i18n.t.siteName;
  });

  const quickJumps = $derived([
    [pt.quickExact, Blocks, toSearch({ mode: "exact" })],
    [pt.quickKey, Hash, toSearch({ mode: "key" })],
    [pt.quickBrowse, FileClock, toSearch()],
  ] as const);

  const patchCards = $derived.by(() => {
    const [exA, exM] = [
      pick(ps.excel_added_en, ps.excel_added_chs),
      pick(ps.excel_modified_en, ps.excel_modified_chs),
    ];
    const [txA, txM] = [
      pick(ps.text_added_en, ps.text_added_chs),
      pick(ps.text_modified_en, ps.text_modified_chs),
    ];
    const dColl =
      pick(ps.dialogue_collections_en, ps.dialogue_collections_chs) ?? ps.dialogue_collections;
    const dSpk =
      pick(ps.dialogue_speakers_en, ps.dialogue_speakers_chs) ?? ps.dialogue_speakers ?? 0;
    const oFrom =
      otherCh === "BETA"
        ? (p.bundle.latest_rel ?? p.bundle.previous_beta_base)
        : p.bundle.previous_rel;
    const oTo = otherCh === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel;
    return [
      {
        key: "excel",
        href: navUrl("/changelog/excel"),
        title: pt.patchExcelTitle,
        win: fmtWin(ps.excel_from_version ?? ps.from_version),
        Icon: Table2,
        count: i18n.count(pt.patchExcelCount, exA + exM),
        detail: i18n.fmt(pt.patchExcelDetail, { added: i18n.num(exA), modified: i18n.num(exM) }),
        muted: false,
        lag: false,
      },
      {
        key: "text",
        href: toSearch({}, { changelogMode: true }),
        title: i18n.fmt(pt.patchTextTitle, { locale: loc }),
        win: fmtWin(ps.text_from_version ?? ps.from_version),
        Icon: Search,
        count: i18n.count(pt.patchTextCount, txA + txM),
        detail: i18n.fmt(pt.patchTextDetail, { added: i18n.num(txA), modified: i18n.num(txM) }),
        muted: false,
        lag: true,
      },
      {
        key: "dialogue",
        href: navUrl("/changelog/dialogue", dialCh(dColl !== null)),
        title: pt.patchDialogueTitle,
        win: dColl !== null ? fmtWin(ps.dialogue_from_version ?? ps.from_version) : null,
        Icon: MessagesSquare,
        count:
          dColl !== null ? i18n.count(pt.patchDialogueCount, dColl) : pt.patchDialogueUnavailable,
        detail:
          dColl !== null
            ? i18n.fmt(pt.patchDialogueDetail, { speakers: i18n.num(dSpk) })
            : otherHasDial
              ? i18n.fmt(pt.patchDialogueUnavailableDetail, {
                  channel: i18n.t.channels[otherCh],
                  from: oFrom ?? "—",
                  to: oTo ?? "—",
                })
              : pt.patchDialogueUnavailableNone,
        muted: dColl === null,
        lag: false,
      },
    ];
  });

  const sliceCards = $derived([
    ["excel", Table2, navUrl("/excel"), p.archive_stats.excel_files],
    ["text", Search, navUrl("/text"), p.archive_stats.distinct_texts],
    [
      "dialogue",
      MessagesSquare,
      navUrl("/dialogue", dialCh(searchUrl.channelHasDialogue(p.bundle, p.channel))),
      p.archive_stats.dialogue_collections,
    ],
  ] as const);
</script>

<svelte:head><title>{pageTitle}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={loc}
  activeNav="home"
  onChannelSwitch={(next) => router.get(searchUrl.buildChannelNavUrl("/", next))}
>
  <div class="my-auto flex flex-col gap-5">
    <section aria-labelledby="home-heading" class="archival-card flex flex-col gap-3.5 p-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h1 id="home-heading" class="text-xl font-semibold tracking-tight sm:text-2xl">
          {i18n.t.siteSubtitle}
        </h1>
        <Badge variant="secondary" class="font-mono">{versionBadge}</Badge>
      </div>
      <search>
        <form
          action="/text"
          method="GET"
          onsubmit={(e) => (e.preventDefault(), router.get(toSearch({ q: queryText })))}
          class="flex flex-col gap-2 sm:flex-row sm:items-center"
        >
          <input type="hidden" name="locale" value={loc} />
          {#if p.channel === "BETA"}<input type="hidden" name="channel" value="BETA" />{/if}
          <LocaleSwitcher
            locales={p.supported_locales}
            value={loc}
            onSelect={(next) => (manualLocale = next)}
            class="self-start sm:self-auto"
          />
          <SearchInput
            name="q"
            bind:value={queryText}
            ariaLabel={pt.searchLabel}
            placeholder={i18n.fmt(pt.searchPlaceholder, { locale: loc })}
            class="min-w-0 flex-1"
          />
          <Button type="submit" class="shrink-0">
            <Search class="size-4" aria-hidden="true" />
            <span>{pt.searchSubmit}</span>
          </Button>
        </form>
      </search>
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-medium text-muted-foreground">{pt.quickJumpsLabel}</span>
        {#each quickJumps as [label, Icon, href] (label)}
          <AppLink
            {href}
            prefetch
            class="archival-pill gap-1.5 border-border px-2.5 py-1 text-xs font-medium text-foreground hover:border-primary/50 hover:bg-accent hover:text-accent-foreground"
          >
            <Icon class="size-3.5" aria-hidden="true" />
            <span>{label}</span>
          </AppLink>
        {/each}
      </div>
    </section>

    <section aria-labelledby="patch-changes-heading" class="flex flex-col gap-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 id="patch-changes-heading" class="text-lg font-semibold tracking-tight">
          {pt.patchSectionTitle}
        </h2>
        <AppLink
          href={navUrl("/changelog")}
          prefetch
          class="inline-flex items-center gap-1 text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:rounded-sm"
        >
          <span>{pt.openFullChangelog}</span>
          <ArrowRight class="size-4" aria-hidden="true" />
        </AppLink>
      </div>
      <div class="grid gap-4 md:grid-cols-3">
        {#each patchCards as card (card.key)}
          <AppLink href={card.href} prefetch class={cn(CARD_CLS, "gap-3")}>
            <div class="flex items-start justify-between gap-2">
              <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <span class="text-xs font-medium text-muted-foreground">{card.title}</span>
                {#if card.win}
                  <StatusBadge
                    tone={p.channel === "BETA" ? "beta" : "neutral"}
                    mono
                    class={p.channel === "BETA"
                      ? "py-0.5"
                      : "border-border bg-secondary py-0.5 text-secondary-foreground"}
                  >
                    {card.win}
                  </StatusBadge>
                {/if}
              </div>
              <card.Icon
                class="mt-0.5 size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
                aria-hidden="true"
              />
            </div>
            <div
              class={cn(
                "font-mono text-xl font-semibold",
                card.muted ? "text-muted-foreground" : "text-foreground",
              )}
            >
              {card.count}
            </div>
            <div class="flex min-h-5 flex-wrap items-center justify-between gap-x-2 gap-y-1">
              <p class="text-xs text-muted-foreground">{card.detail}</p>
              {#if card.lag && laggingItems.length > 0}
                <div class="flex flex-wrap items-center gap-1">
                  {#each laggingItems as item (item.source)}
                    <StatusBadge tone="warn" class="px-1.5 leading-4">
                      <TriangleAlert class="size-3 shrink-0" aria-hidden="true" />
                      <span>
                        {formatLaggingTextSource(
                          item,
                          i18n.t.search.filters.textSourceLabels,
                          i18n.t.search.filters.sourceLagItem,
                        )}
                      </span>
                    </StatusBadge>
                  {/each}
                </div>
              {/if}
            </div>
          </AppLink>
        {/each}
      </div>
    </section>

    <section aria-labelledby="explore-archive-heading" class="flex flex-col gap-3">
      <h2 id="explore-archive-heading" class="text-lg font-semibold tracking-tight">
        {pt.slicesSectionTitle}
      </h2>
      <div class="grid gap-4 md:grid-cols-3">
        {#each sliceCards as [key, Icon, href, count] (key)}
          {const copy = $derived(pt.slices[key])}
          <AppLink {href} prefetch class={cn(CARD_CLS, "gap-4")}>
            <div class="flex flex-col gap-1.5">
              <div
                class="flex items-center gap-2 text-base leading-snug font-medium text-foreground"
              >
                <Icon class="size-4 text-primary" aria-hidden="true" />
                <h3>{copy.title}</h3>
              </div>
              <p class="text-sm leading-relaxed text-muted-foreground">{copy.description}</p>
            </div>
            <div class="flex items-center justify-between gap-2">
              <span class="font-mono text-sm font-semibold text-foreground">
                {i18n.count(copy.metric, count)}
              </span>
              <ArrowRight
                class="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
                aria-hidden="true"
              />
            </div>
          </AppLink>
        {/each}
      </div>
    </section>
  </div>
</AppShell>
