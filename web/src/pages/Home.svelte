<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Blocks from "@lucide/svelte/icons/blocks";
  import FileClock from "@lucide/svelte/icons/file-clock";

  import AppShell from "@/components/AppShell.svelte";
  import { AppLink, localeSwitcher, SearchInput } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { HomePageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import { formatLaggingTextSource, laggingTextSources } from "@/lib/sources.ts";
  import { cn } from "@/lib/utils.ts";

  const { count: cnt, fmt, num } = i18n;
  let p: HomePageProps = $props();
  let manualLocale = $state<su.Locale | null>(null);
  let queryText = $state("");
  const pt = $derived(i18n.t.portal);
  const cm = $derived(i18n.t.common);
  const ps = $derived(p.patch_summary);
  const loc = $derived<su.Locale>(manualLocale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"));
  const pick = <T>(en: T, chs: T): T => (loc === "EN" ? en : chs);
  const toSearch = (over = {}, opts = {}) =>
    su.buildTextSearchUrl(
      su.createDefaultSearchState({ channel: p.channel, locale: loc, ...over }),
      opts,
    );
  const navUrl = (path: string, ch = p.channel) =>
    su.buildChannelNavUrl(path, ch, loc, { allowBetaDialogue: p.bundle.has_beta_dialogue });
  const fmtWin = (from?: string | null) =>
    from && ps.to_version ? `${from} → ${ps.to_version}` : null;
  const otherCh = $derived<su.Channel>(p.channel === "REL" ? "BETA" : "REL");
  const otherHasDial = $derived(
    (otherCh === "BETA" ? p.bundle.has_beta : true) && su.channelHasDialogue(p.bundle, otherCh),
  );
  const dialCh = (hasCurr: boolean): su.Channel =>
    hasCurr ? p.channel : otherHasDial ? otherCh : p.channel;
  const laggingItems = $derived(laggingTextSources(p.bundle, p.channel));
  const versionBadge = $derived(
    (p.archive_stats.earliest_version && p.bundle.latest_rel
      ? `${p.archive_stats.earliest_version} → ${p.bundle.latest_rel} · `
      : "") + cnt(pt.versionCountBadge, p.archive_stats.version_count),
  );
  const pageTitle = $derived(
    [
      p.bundle.latest_rel && `${i18n.t.channels.REL} ${p.bundle.latest_rel}`,
      p.bundle.latest_beta && `${i18n.t.channels.BETA} ${p.bundle.latest_beta}`,
    ]
      .filter(Boolean)
      .join(" / "),
  );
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
    const am = (a: number, m: number) =>
      fmt(cm.addedModSummary, { added: num(a), modified: num(m) });
    return [
      {
        key: "excel",
        href: navUrl("/changelog/excel"),
        title: pt.patchExcelTitle,
        win: fmtWin(ps.excel_from_version ?? ps.from_version),
        Icon: Ic.Table2,
        count: cnt(cm.tablesCount, exA + exM),
        detail: am(exA, exM),
      },
      {
        key: "text",
        href: toSearch({}, { changelogMode: true }),
        title: fmt(pt.patchTextTitle, { locale: loc }),
        win: fmtWin(ps.text_from_version ?? ps.from_version),
        Icon: Ic.Search,
        count: cnt(cm.textsCount, txA + txM),
        detail: am(txA, txM),
        lag: true,
      },
      {
        key: "dialogue",
        href: navUrl("/changelog/dialogue", dialCh(dColl !== null)),
        title: cm.dialogueChangelog,
        win: dColl !== null ? fmtWin(ps.dialogue_from_version ?? ps.from_version) : null,
        Icon: Ic.MessagesSquare,
        count: dColl !== null ? cnt(cm.collectionsCount, dColl) : pt.patchDialogueUnavailable,
        detail:
          dColl !== null
            ? fmt(pt.patchDialogueDetail, { speakers: num(dSpk) })
            : otherHasDial
              ? fmt(pt.patchDialogueUnavailableDetail, {
                  channel: i18n.t.channels[otherCh],
                  from: oFrom ?? "—",
                  to: oTo ?? "—",
                })
              : pt.patchDialogueUnavailableNone,
        muted: dColl === null,
      },
    ];
  });
  const searchPh = $derived(fmt(pt.searchPlaceholder, { locale: loc }));
</script>

<svelte:head>
  <title>{pageTitle ? `${i18n.t.siteName} — ${pageTitle}` : i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={loc}
  activeNav="home"
  onChannelSwitch={(next) => router.get(su.buildChannelNavUrl("/", next))}
>
  <div class="my-auto flex flex-col gap-4 sm:gap-5">
    <section
      aria-labelledby="home-heading"
      class="archival-card flex flex-col gap-2.5 p-3.5 sm:gap-3.5 sm:p-4"
    >
      <div class="ui-between gap-y-1">
        <h1
          id="home-heading"
          class="text-lg leading-tight font-semibold tracking-tight sm:text-2xl"
        >
          {i18n.t.siteSubtitle}
        </h1>
        <span class="ui-badge font-mono" data-tone="sec" data-size="md">{versionBadge}</span>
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
          <div class="flex min-w-0 flex-1 items-center gap-2">
            {@render localeSwitcher(loc, (next) => (manualLocale = next), p.supported_locales, {
              class: "shrink-0",
            })}
            <SearchInput
              name="q"
              bind:value={queryText}
              ariaLabel={searchPh}
              placeholder={searchPh}
              class="min-w-0 flex-1"
            />
          </div>
          <button type="submit" data-variant="primary" class="ui-btn min-h-10 text-sm sm:min-h-0">
            <Ic.Search class="size-4" />{pt.searchSubmit}
          </button>
        </form>
      </search>
      <div class="ui-row-sm text-xs sm:gap-2">
        <span class="ui-kicker">{pt.quickJumpsLabel}</span>
        {#each
          [
            [pt.quickJumps[0]!, Blocks, toSearch({ mode: "exact" })],
            [pt.quickJumps[1]!, Ic.Hash, toSearch({ mode: "key" })],
            [pt.quickJumps[2]!, FileClock, toSearch()],
          ] as const as [label, Icon, href] (label)
        }
          <AppLink
            {href}
            prefetch
            class="archival-pill ui-hit-expand min-h-7 gap-1.5 border-border px-2.5 py-1 text-xs font-medium text-foreground hover:border-primary/50 hover:bg-accent hover:text-accent-foreground sm:min-h-0"
          >
            <Icon class="size-3.5" />{label}
          </AppLink>
        {/each}
      </div>
    </section>
    <section aria-labelledby="patch-changes-heading" class="flex flex-col gap-2.5 sm:gap-3">
      <div class="ui-between">
        <h2 id="patch-changes-heading" class="text-lg font-semibold tracking-tight">
          {pt.patchSectionTitle}
        </h2>
        <AppLink
          href={navUrl("/changelog")}
          prefetch
          class="ui-hit-expand inline-flex min-h-8 items-center gap-1 text-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:rounded-sm sm:min-h-0"
        >
          {pt.openFullChangelog}<Ic.ArrowRight class="size-4" />
        </AppLink>
      </div>
      <div class="grid gap-3 sm:gap-4 md:grid-cols-3">
        {#each patchCards as card (card.key)}
          <AppLink
            href={card.href}
            prefetch
            class="ui-link-card group gap-2.5 p-3.5 sm:gap-3 sm:p-4"
          >
            <div class="flex items-start justify-between gap-2">
              <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <span class="ui-kicker">{card.title}</span>
                {#if card.win}
                  <span
                    data-tone={p.channel === "BETA" ? "beta" : "sec"}
                    class={cn("ui-badge py-0.5 font-mono", p.channel !== "BETA" && "border-border")}
                  >
                    {card.win}
                  </span>
                {/if}
              </div>
              <card.Icon
                class="mt-0.5 size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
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
                    <span class="ui-badge px-1.5 leading-4" data-tone="warn">
                      <Ic.TriangleAlert class="size-3 shrink-0" />
                      {formatLaggingTextSource(
                        item,
                        i18n.t.search.filters.textSourceLabels,
                        i18n.t.search.filters.sourceLagItem,
                      )}
                    </span>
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
        {#each
          [
            [
              "excel",
              Ic.Table2,
              navUrl("/excel"),
              p.archive_stats.excel_files,
              pt.sliceTitles[0]!,
              cm.tablesCount,
            ],
            [
              "text",
              Ic.Search,
              navUrl("/text"),
              p.archive_stats.distinct_texts,
              pt.sliceTitles[1]!,
              cm.textsCount,
            ],
            [
              "dialogue",
              Ic.MessagesSquare,
              navUrl("/dialogue", dialCh(su.channelHasDialogue(p.bundle, p.channel))),
              p.archive_stats.dialogue_collections,
              cm.dialogueBrowser,
              cm.collectionsCount,
            ],
          ] as const as [key, Icon, href, count, title, metric], idx (key)
        }
          <AppLink {href} prefetch class="ui-link-card group gap-4">
            <div class="flex flex-col gap-1.5">
              <div
                class="flex items-center gap-2 text-base leading-snug font-medium text-foreground"
              >
                <Icon class="size-4 text-primary" />
                <h3>{title}</h3>
              </div>
              <p class="text-sm leading-relaxed text-muted-foreground">
                {pt.sliceDescriptions[idx]}
              </p>
            </div>
            <div class="ui-between">
              <span class="font-mono text-sm font-semibold text-foreground">
                {cnt(metric, count)}
              </span>
              <Ic.ArrowRight
                class="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary"
              />
            </div>
          </AppLink>
        {/each}
      </div>
    </section>
  </div>
</AppShell>
