<script lang="ts">
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import ListTree from "@lucide/svelte/icons/list-tree";
  import PanelRightClose from "@lucide/svelte/icons/panel-right-close";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import X from "@lucide/svelte/icons/x";

  import { localeToHtmlLang, matchesVoiceCueQuery } from "@/components/dialogue/dialogue-ui.ts";
  import SpeakerVariants from "@/components/dialogue/SpeakerVariants.svelte";
  import VoicedCount from "@/components/dialogue/VoicedCount.svelte";
  import {
    ResponsiveSidePanel,
    SearchInput,
    SegmentedToggle,
    StatusBadge,
    type SegmentedOption,
  } from "@/components/shared";
  import type {
    CollectionSpeakerBreakdown,
    RedactedVoiceCueView,
    SpeakerLineCount,
  } from "@/generated/types";
  import {
    formatVoiceCueLabel,
    matchesSpeakerQuery,
    voiceCueKey,
    type SubquestOutlineItem,
    type UnattachedOutlineSummary,
  } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    locale: Locale;
    speakers: readonly CollectionSpeakerBreakdown[];
    voiceCues?: readonly RedactedVoiceCueView[];
    outline: readonly SubquestOutlineItem[];
    unattachedSummary?: UnattachedOutlineSummary | null;
    sparklines: ReadonlyMap<string, readonly number[]>;
    speakerColors: ReadonlyMap<string, string>;
    selectedSpeakers: readonly string[];
    voiceCueSparklines?: ReadonlyMap<string, readonly number[]>;
    voiceCueColors?: ReadonlyMap<string, string>;
    selectedVoiceCues?: readonly string[];
    desktopOpen: boolean;
    mobileOpen: boolean;
    onCloseDesktop: () => void;
    onCloseMobile: () => void;
    onToggleSpeaker: (name: string, fromDrawer: boolean) => void;
    onClearSpeakers: () => void;
    onHoverSpeaker: (name: string | null) => void;
    onToggleVoiceCue?: (cueKey: string, fromDrawer: boolean) => void;
    onClearVoiceCues?: () => void;
    onHoverVoiceCue?: (cueKey: string | null) => void;
    onJumpToSubquest: (subquestId: number) => void;
    onJumpToUnattached?: () => void;
  }

  interface CastRow {
    readonly key: string;
    readonly label: string;
    readonly mono?: boolean;
    readonly title?: string;
    readonly isMeta?: boolean;
    readonly selected: boolean;
    readonly color: string | null;
    readonly count: number;
    readonly voiced?: number;
    readonly bins: readonly number[];
    readonly overrides?: readonly SpeakerLineCount[];
    readonly titles?: readonly SpeakerLineCount[];
  }

  let p: Props = $props();
  let activeTab = $state<"cast" | "outline">("cast");
  let filterQuery = $derived.by(() => (void p.locale, ""));

  const rt = $derived(i18n.t.dialogue.reader);
  const cues = $derived(p.voiceCues ?? []);
  const selectedCues = $derived(p.selectedVoiceCues ?? []);
  const primaryLang = $derived(localeToHtmlLang(p.locale));
  const isCueMode = $derived(cues.length > 0 && p.onToggleVoiceCue !== undefined);
  const selectedSet = $derived(new Set(isCueMode ? selectedCues : p.selectedSpeakers));
  const hasOutline = $derived(p.outline.length > 0 || p.unattachedSummary != null);
  const hasCast = $derived(isCueMode ? cues.length > 0 : p.speakers.length > 0);
  const effectiveTab = $derived<"cast" | "outline">(
    !hasCast && hasOutline
      ? "outline"
      : activeTab === "outline" && !hasOutline
        ? "cast"
        : activeTab,
  );
  const fallbackSpeakers = $derived(p.speakers.filter((sp) => Boolean(sp.is_metadata_fallback)));

  const castRows = $derived.by<readonly CastRow[]>(() =>
    isCueMode
      ? cues.flatMap((c) => {
          if (!matchesVoiceCueQuery(c, filterQuery)) return [];
          const key = voiceCueKey(c);
          return [
            {
              key,
              label: formatVoiceCueLabel(c),
              mono: true,
              title: c.sample_file,
              selected: selectedSet.has(key),
              color: p.voiceCueColors?.get(key) ?? null,
              count: c.voiced_line_count,
              bins: p.voiceCueSparklines?.get(key) ?? [],
            },
          ];
        })
      : p.speakers.flatMap((sp) =>
          matchesSpeakerQuery(sp, filterQuery)
            ? [
                {
                  key: sp.name,
                  label: sp.name,
                  isMeta: Boolean(sp.is_metadata_fallback),
                  selected: selectedSet.has(sp.name),
                  color: p.speakerColors.get(sp.name) ?? null,
                  count: sp.line_count,
                  voiced: sp.voiced_line_count,
                  bins: p.sparklines.get(sp.name) ?? [],
                  overrides: sp.override_variants,
                  titles: sp.title_variants,
                },
              ]
            : [],
        ),
  );

  const selectedCount = $derived(isCueMode ? selectedCues.length : p.selectedSpeakers.length);
  const selectedTotal = $derived(
    isCueMode
      ? cues.reduce((a, c) => a + (selectedSet.has(voiceCueKey(c)) ? c.voiced_line_count : 0), 0)
      : p.speakers.reduce((a, sp) => a + (selectedSet.has(sp.name) ? sp.line_count : 0), 0),
  );
  const tabOptions = $derived.by<readonly SegmentedOption<"cast" | "outline">[]>(() => {
    const out: SegmentedOption<"cast" | "outline">[] = [];
    if (hasCast || !hasOutline) {
      out.push({
        value: "cast",
        label: isCueMode
          ? i18n.count(rt.navTabVoiceCues, cues.length)
          : i18n.count(rt.navTabCast, p.speakers.length),
        icon: isCueMode ? Volume2 : Users,
      });
    }
    if (hasOutline) out.push({ value: "outline", label: rt.navTabOutline, icon: ListTree });
    return out;
  });

  const clearHover = (): void => {
    p.onHoverSpeaker(null);
    p.onHoverVoiceCue?.(null);
  };
  const onCastHover = (key: string | null): void => {
    if (isCueMode) p.onHoverVoiceCue?.(key);
    else p.onHoverSpeaker(key);
  };
  const onCastToggle = (key: string, isDrawer: boolean): void => {
    if (isCueMode) p.onToggleVoiceCue?.(key, isDrawer);
    else p.onToggleSpeaker(key, isDrawer);
  };
  const barOpacity = (lv: number, item: CastRow): string =>
    lv <= 0 ? "0" : item.selected ? "0.95" : item.color ? "0.75" : "0.42";
</script>

{#snippet outlineRow(
  label: string,
  lineCount: number,
  subtitleCount: number,
  redactedCount: number,
  onclick: () => void,
  opts: { idx?: number; muted?: boolean; bold?: boolean; isData?: boolean } = {},
)}
  <button
    type="button"
    {onclick}
    class={cn(
      "ui-row-btn items-start",
      opts.muted ? "text-muted-foreground/75" : "text-foreground",
    )}
  >
    <span class="flex min-w-0 items-start gap-1.5">
      {#if opts.idx !== undefined}
        <span
          class={cn(
            "shrink-0 font-mono text-[11px]",
            opts.muted ? "text-muted-foreground/65" : "text-muted-foreground",
          )}
        >
          {opts.idx}.
        </span>
      {/if}
      <span
        lang={opts.isData ? primaryLang : undefined}
        class={cn("min-w-0 break-words", opts.bold && "font-medium")}
      >
        {label}
      </span>
    </span>
    {#if lineCount > 0}
      <span class="ui-meta-xs shrink-0">{i18n.num(lineCount)}</span>
    {:else if subtitleCount > 0}
      <span class="ui-meta-xs shrink-0">
        {i18n.fmt(i18n.t.dialogue.browse.subtitlesCount, { count: subtitleCount })}
      </span>
    {:else if redactedCount > 0}
      <span
        class="inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] text-warning-foreground tabular-nums"
      >
        <EyeOff class="size-3 shrink-0" aria-hidden="true" /><span>{i18n.num(redactedCount)}</span>
      </span>
    {/if}
  </button>
{/snippet}

<ResponsiveSidePanel
  desktopOpen={p.desktopOpen}
  mobileOpen={p.mobileOpen}
  ariaLabel={rt.navPanelAriaLabel}
  onCloseMobile={() => {
    clearHover();
    p.onCloseMobile();
  }}
>
  {#snippet children(isDrawer)}
    {const idPrefix = $derived(isDrawer ? "bounded-drawer" : "bounded-aside")}
    {const placeholder = $derived(
      isCueMode ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder,
    )}
    <div class="ui-subhdr">
      <SegmentedToggle
        role="tablist"
        {idPrefix}
        options={tabOptions}
        value={effectiveTab}
        onSelect={(tab) => (activeTab = tab)}
        ariaLabel={rt.navPanelAriaLabel}
      />
      <button
        type="button"
        onclick={() => {
          clearHover();
          if (isDrawer) p.onCloseMobile();
          else p.onCloseDesktop();
        }}
        aria-label={rt.navPanelClose}
        title={rt.navPanelClose}
        data-size="md"
        data-variant="ghost"
        class="ui-icon-btn"
      >
        {#if isDrawer}<X class="size-4" aria-hidden="true" />{:else}<PanelRightClose
            class="size-4"
            aria-hidden="true"
          />{/if}
      </button>
    </div>

    {#if effectiveTab === "cast"}
      <div
        id={`${idPrefix}-panel-cast`}
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-cast`}
        class="flex min-h-0 flex-1 flex-col"
      >
        <div class="flex flex-col gap-2 border-b border-border-subtle px-3 py-2.5">
          <SearchInput bind:value={filterQuery} ariaLabel={placeholder} {placeholder} />
          {#if selectedCount > 0}
            <div
              class="flex items-center justify-between gap-2 rounded-lg border border-primary/25 bg-accent/35 px-2.5 py-1.5 text-xs"
            >
              <span class="font-medium text-foreground">
                {i18n.fmt(isCueMode ? rt.selectedVoiceCuesCount : rt.selectedSpeakersCount, {
                  count: selectedCount,
                  lines: i18n.num(selectedTotal),
                })}
              </span>
              <button
                type="button"
                onclick={() => (isCueMode ? p.onClearVoiceCues?.() : p.onClearSpeakers())}
                class="shrink-0 text-[11px] font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-offset-2"
              >
                {i18n.fmt(rt.clearSpeakerSelection, { count: selectedCount })}
              </button>
            </div>
          {/if}
        </div>

        <div class="min-h-0 flex-1 overflow-y-auto px-2 py-2">
          {#if castRows.length === 0}
            <p class="px-2 py-6 text-center text-xs text-muted-foreground">
              {i18n.t.dialogue.browse.emptyResults}
            </p>
          {:else}
            <ul class="flex flex-col gap-1">
              {#each castRows as item (item.key)}
                {#if item.isMeta}
                  <li
                    title={rt.metadataFallbackTooltip}
                    class="flex items-center justify-between gap-2 rounded-lg px-2.5 py-2"
                  >
                    <span class="flex min-w-0 items-center gap-1.5">
                      <span
                        class="size-2 shrink-0 rounded-full bg-muted-foreground/35"
                        aria-hidden="true"
                      ></span>
                      <span lang={primaryLang} class="truncate text-xs font-medium text-foreground">
                        {item.label}
                      </span>
                    </span>
                    <StatusBadge
                      tone="warn"
                      size="xs"
                      class="border-warning-border/80 bg-warning/70"
                    >
                      {rt.metadataFallbackBadge}
                    </StatusBadge>
                  </li>
                {:else}
                  <li>
                    <button
                      type="button"
                      aria-pressed={item.selected}
                      title={item.title}
                      data-active={item.selected ? "" : undefined}
                      onclick={() => onCastToggle(item.key, isDrawer)}
                      onpointerenter={(e) => e.pointerType === "mouse" && onCastHover(item.key)}
                      onpointerleave={() => onCastHover(null)}
                      class="ui-row-btn flex-col items-stretch gap-1 py-2 hover:border-border-subtle"
                    >
                      <div class="flex items-center justify-between gap-2">
                        <span class="flex min-w-0 items-center gap-1.5">
                          <span
                            class="size-2 shrink-0 rounded-full bg-[var(--dot-color)] opacity-[var(--dot-op)]"
                            style:--dot-color={item.color ?? "var(--muted-foreground)"}
                            style:--dot-op={item.color ? "1" : "0.4"}
                            aria-hidden="true"
                          ></span>
                          <svelte:element
                            this={item.mono ? "code" : "span"}
                            lang={item.mono ? "en" : primaryLang}
                            class={cn(
                              "truncate text-xs font-medium text-foreground",
                              item.mono && "font-mono",
                            )}
                          >
                            {item.label}
                          </svelte:element>
                        </span>
                        <span class="ui-meta-xs flex shrink-0 items-center gap-1.5">
                          {#if item.mono}<Volume2
                              class="size-2.5 shrink-0 opacity-80"
                              aria-hidden="true"
                            />{/if}
                          <span>{i18n.num(item.count)}</span>
                          {#if (item.voiced ?? 0) > 0}
                            <VoicedCount
                              count={item.voiced!}
                              title={i18n.t.dialogue.voice.voicedBadgeTooltip}
                              iconClass="size-2.5 shrink-0"
                              class="gap-0.5 text-[10px] text-muted-foreground/80"
                            />
                          {/if}
                        </span>
                      </div>
                      <SpeakerVariants
                        locale={p.locale}
                        overrides={item.overrides}
                        titles={item.titles}
                        class="pl-3.5"
                      />
                      {#if item.bins.length > 0}
                        <div
                          class="mt-0.5 flex h-2.5 w-full items-end gap-px overflow-hidden rounded-xs bg-surface-subtle/90 px-0.5 pt-0.5"
                          aria-hidden="true"
                        >
                          {#each item.bins as lv, bIdx (`${item.key}-${bIdx}`)}
                            <span
                              class="h-[var(--bar-h)] flex-1 rounded-t-[1px] bg-[var(--bar-bg)] opacity-[var(--bar-op)]"
                              style:--bar-h={lv > 0 ? `${Math.round(lv * 100)}%` : "0%"}
                              style:--bar-bg={item.color ?? "var(--muted-foreground)"}
                              style:--bar-op={barOpacity(lv, item)}
                            ></span>
                          {/each}
                        </div>
                      {/if}
                    </button>
                  </li>
                {/if}
              {/each}
            </ul>
          {/if}

          {#if isCueMode && fallbackSpeakers.length > 0}
            <div class="mt-3 border-t border-border-subtle px-1 pt-2.5">
              <div class="mb-1.5 flex items-center justify-between gap-2 px-1">
                <span class="text-[11px] font-medium text-muted-foreground">
                  {rt.metadataFallbackSection}
                </span>
                <span class="ui-meta-xs text-[10px]">{i18n.num(fallbackSpeakers.length)}</span>
              </div>
              <div class="flex flex-wrap gap-1 px-1">
                {#each fallbackSpeakers as sp (sp.name)}
                  <StatusBadge
                    tone="warn"
                    lang={primaryLang}
                    title={rt.metadataFallbackTooltip}
                    class="border-warning-border/75 bg-warning/35 py-0.5 font-normal"
                  >
                    {sp.name}
                  </StatusBadge>
                {/each}
              </div>
            </div>
          {/if}
        </div>
      </div>
    {:else}
      <div
        id={`${idPrefix}-panel-outline`}
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-outline`}
        class="min-h-0 flex-1 overflow-y-auto px-2 py-2"
      >
        {#if p.outline.length > 0}
          <ol class="flex flex-col gap-1">
            {#each p.outline as step, idx (step.subquestId)}
              <li>
                {@render outlineRow(
                  step.label,
                  step.lineCount,
                  step.subtitleCount,
                  step.redactedLineCount,
                  () => {
                    if (isDrawer) p.onCloseMobile();
                    p.onJumpToSubquest(step.subquestId);
                  },
                  { idx: idx + 1, muted: !step.hasDialogue, isData: true },
                )}
              </li>
            {/each}
          </ol>
        {/if}
        {#if p.unattachedSummary != null && p.onJumpToUnattached !== undefined}
          <div class={cn(p.outline.length > 0 && "mt-1.5 border-t border-border-subtle pt-1.5")}>
            {@render outlineRow(
              rt.unattachedConversations,
              p.unattachedSummary.lineCount,
              p.unattachedSummary.subtitleCount,
              p.unattachedSummary.redactedLineCount,
              () => {
                if (isDrawer) p.onCloseMobile();
                p.onJumpToUnattached?.();
              },
              { bold: true },
            )}
          </div>
        {/if}
      </div>
    {/if}
  {/snippet}
</ResponsiveSidePanel>
