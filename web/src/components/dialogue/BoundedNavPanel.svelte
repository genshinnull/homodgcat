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

  let {
    locale,
    speakers,
    voiceCues = [],
    outline,
    unattachedSummary = null,
    sparklines,
    speakerColors,
    selectedSpeakers,
    voiceCueSparklines = new Map<string, readonly number[]>(),
    voiceCueColors = new Map<string, string>(),
    selectedVoiceCues = [],
    desktopOpen,
    mobileOpen,
    onCloseDesktop,
    onCloseMobile,
    onToggleSpeaker,
    onClearSpeakers,
    onHoverSpeaker,
    onToggleVoiceCue,
    onClearVoiceCues,
    onHoverVoiceCue,
    onJumpToSubquest,
    onJumpToUnattached,
  }: Props = $props();

  let activeTab = $state<"cast" | "outline">("cast");
  let filterQuery = $derived.by(() => (void locale, ""));

  const rt = $derived(i18n.t.dialogue.reader);
  const primaryLang = $derived(localeToHtmlLang(locale));
  const isVoiceCueMode = $derived(voiceCues.length > 0 && onToggleVoiceCue !== undefined);
  const selectedSet = $derived(new Set(selectedSpeakers));
  const selectedCueSet = $derived(new Set(selectedVoiceCues));
  const hasOutline = $derived(outline.length > 0 || unattachedSummary !== null);
  const hasCastEntries = $derived(isVoiceCueMode ? voiceCues.length > 0 : speakers.length > 0);
  const effectiveTab = $derived<"cast" | "outline">(
    !hasCastEntries && hasOutline
      ? "outline"
      : activeTab === "outline" && !hasOutline
        ? "cast"
        : activeTab,
  );
  const metadataFallbackSpeakers = $derived(
    speakers.filter((sp) => Boolean(sp.is_metadata_fallback)),
  );
  const castRows = $derived.by(() =>
    isVoiceCueMode
      ? voiceCues
          .filter((c) => matchesVoiceCueQuery(c, filterQuery))
          .map((c) => {
            const key = voiceCueKey(c);
            return {
              key,
              label: formatVoiceCueLabel(c),
              mono: true,
              title: c.sample_file as string | undefined,
              isMetadataFallback: false,
              isSelected: selectedCueSet.has(key),
              color: voiceCueColors.get(key) ?? null,
              count: c.voiced_line_count,
              voicedCount: 0,
              bins: voiceCueSparklines.get(key) ?? [],
              overrides: [] as readonly SpeakerLineCount[],
              titles: [] as readonly SpeakerLineCount[],
            };
          })
      : speakers
          .filter((sp) => matchesSpeakerQuery(sp, filterQuery))
          .map((sp) => ({
            key: sp.name,
            label: sp.name,
            mono: false,
            title: undefined as string | undefined,
            isMetadataFallback: Boolean(sp.is_metadata_fallback),
            isSelected: selectedSet.has(sp.name),
            color: speakerColors.get(sp.name) ?? null,
            count: sp.line_count,
            voicedCount: sp.voiced_line_count ?? 0,
            bins: sparklines.get(sp.name) ?? [],
            overrides: sp.override_variants ?? [],
            titles: sp.title_variants ?? [],
          })),
  );

  const selectedCount = $derived(
    isVoiceCueMode ? selectedVoiceCues.length : selectedSpeakers.length,
  );
  const selectedLineTotal = $derived(
    isVoiceCueMode
      ? voiceCues
          .filter((c) => selectedCueSet.has(voiceCueKey(c)))
          .reduce((a, c) => a + c.voiced_line_count, 0)
      : speakers.filter((sp) => selectedSet.has(sp.name)).reduce((a, sp) => a + sp.line_count, 0),
  );
  const tabOptions = $derived.by<readonly SegmentedOption<"cast" | "outline">[]>(() => {
    const opts: SegmentedOption<"cast" | "outline">[] = [];
    if (hasCastEntries || !hasOutline) {
      opts.push({
        value: "cast",
        label: isVoiceCueMode
          ? i18n.count(rt.navTabVoiceCues, voiceCues.length)
          : i18n.count(rt.navTabCast, speakers.length),
        icon: isVoiceCueMode ? Volume2 : Users,
      });
    }
    if (hasOutline) opts.push({ value: "outline", label: rt.navTabOutline, icon: ListTree });
    return opts;
  });

  const clearHover = (): void => {
    onHoverSpeaker(null);
    onHoverVoiceCue?.(null);
  };
</script>

{#snippet outlineRow(
  label: string,
  lineCount: number,
  subtitleCount: number,
  redactedLineCount: number,
  onclick: () => void,
  opts: { idx?: number; muted?: boolean; bold?: boolean; isData?: boolean } = {},
)}
  <button
    type="button"
    {onclick}
    class={cn(
      "flex w-full items-start justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-surface-subtle",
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
      <span class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
        {i18n.num(lineCount)}
      </span>
    {:else if subtitleCount > 0}
      <span class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
        {i18n.fmt(i18n.t.dialogue.browse.subtitlesCount, { count: subtitleCount })}
      </span>
    {:else if redactedLineCount > 0}
      <span
        class="inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] text-warning-foreground tabular-nums"
      >
        <EyeOff class="size-3 shrink-0" aria-hidden="true" />
        <span>{i18n.num(redactedLineCount)}</span>
      </span>
    {/if}
  </button>
{/snippet}

<ResponsiveSidePanel
  {desktopOpen}
  {mobileOpen}
  ariaLabel={rt.navPanelAriaLabel}
  onCloseMobile={() => {
    clearHover();
    onCloseMobile();
  }}
>
  {#snippet children(isDrawer)}
    {const idPrefix = $derived(isDrawer ? "bounded-drawer" : "bounded-aside")}
    {const filterPlaceholder = $derived(
      isVoiceCueMode ? rt.filterVoiceCuesPlaceholder : rt.filterSpeakersPlaceholder,
    )}
    <div class="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5">
      <SegmentedToggle
        role="tablist"
        {idPrefix}
        options={tabOptions}
        value={effectiveTab}
        onSelect={(tab) => {
          activeTab = tab;
        }}
        ariaLabel={rt.navPanelAriaLabel}
        size="sm"
      />
      <button
        type="button"
        onclick={() => {
          clearHover();
          if (isDrawer) onCloseMobile();
          else onCloseDesktop();
        }}
        aria-label={rt.navPanelClose}
        title={rt.navPanelClose}
        class="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
      >
        {#if isDrawer}
          <X class="size-4" aria-hidden="true" />
        {:else}
          <PanelRightClose class="size-4" aria-hidden="true" />
        {/if}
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
          <SearchInput
            bind:value={filterQuery}
            ariaLabel={filterPlaceholder}
            placeholder={filterPlaceholder}
          />
          {#if selectedCount > 0}
            <div
              class="flex items-center justify-between gap-2 rounded-lg border border-primary/25 bg-accent/35 px-2.5 py-1.5 text-xs"
            >
              <span class="font-medium text-foreground">
                {i18n.fmt(isVoiceCueMode ? rt.selectedVoiceCuesCount : rt.selectedSpeakersCount, {
                  count: selectedCount,
                  lines: i18n.num(selectedLineTotal),
                })}
              </span>
              <button
                type="button"
                onclick={() => (isVoiceCueMode ? onClearVoiceCues?.() : onClearSpeakers())}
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
                {#if item.isMetadataFallback}
                  <li
                    title={rt.metadataFallbackTooltip}
                    class="flex items-center justify-between gap-2 rounded-lg border border-transparent px-2.5 py-2 text-left"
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
                      aria-pressed={item.isSelected}
                      title={item.title}
                      onclick={() =>
                        isVoiceCueMode
                          ? onToggleVoiceCue?.(item.key, isDrawer)
                          : onToggleSpeaker(item.key, isDrawer)}
                      onpointerenter={(e) => {
                        if (e.pointerType !== "mouse") return;
                        if (isVoiceCueMode) onHoverVoiceCue?.(item.key);
                        else onHoverSpeaker(item.key);
                      }}
                      onpointerleave={() =>
                        isVoiceCueMode ? onHoverVoiceCue?.(null) : onHoverSpeaker(null)}
                      class={cn(
                        "flex w-full flex-col gap-1 rounded-lg border px-2.5 py-2 text-left transition-colors",
                        item.isSelected
                          ? "border-primary/50 bg-accent/60"
                          : "border-transparent hover:border-border-subtle hover:bg-surface-subtle",
                      )}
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
                        <span
                          class="flex shrink-0 items-center gap-1.5 font-mono text-[11px] text-muted-foreground tabular-nums"
                        >
                          {#if item.mono}
                            <Volume2 class="size-2.5 shrink-0 opacity-80" aria-hidden="true" />
                          {/if}
                          <span>{i18n.num(item.count)}</span>
                          {#if item.voicedCount > 0}
                            <VoicedCount
                              count={item.voicedCount}
                              title={i18n.t.dialogue.voice.voicedBadgeTooltip}
                              iconClass="size-2.5 shrink-0"
                              class="gap-0.5 text-[10px] text-muted-foreground/80"
                            />
                          {/if}
                        </span>
                      </div>

                      <SpeakerVariants
                        {locale}
                        overrides={item.overrides}
                        titles={item.titles}
                        class="pl-3.5"
                      />

                      {#if item.bins.length > 0}
                        <div
                          class="mt-0.5 flex h-2.5 w-full items-end gap-px overflow-hidden rounded-xs bg-surface-subtle/90 px-0.5 pt-0.5"
                          aria-hidden="true"
                        >
                          {#each item.bins as level, binIdx (`${item.key}-${binIdx}`)}
                            <span
                              class="h-[var(--bar-h)] flex-1 rounded-t-[1px] bg-[var(--bar-bg)] opacity-[var(--bar-op)]"
                              style:--bar-h={level > 0 ? `${Math.round(level * 100)}%` : "0%"}
                              style:--bar-bg={item.color ?? "var(--muted-foreground)"}
                              style:--bar-op={level > 0
                                ? item.isSelected
                                  ? "0.95"
                                  : item.color
                                    ? "0.75"
                                    : "0.42"
                                : "0"}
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

          {#if isVoiceCueMode && metadataFallbackSpeakers.length > 0}
            <div class="mt-3 border-t border-border-subtle px-1 pt-2.5">
              <div class="mb-1.5 flex items-center justify-between gap-2 px-1">
                <span class="text-[11px] font-medium text-muted-foreground">
                  {rt.metadataFallbackSection}
                </span>
                <span class="font-mono text-[10px] text-muted-foreground tabular-nums">
                  {i18n.num(metadataFallbackSpeakers.length)}
                </span>
              </div>
              <div class="flex flex-wrap gap-1 px-1">
                {#each metadataFallbackSpeakers as sp (sp.name)}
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
        {#if outline.length > 0}
          <ol class="flex flex-col gap-1">
            {#each outline as step, idx (step.subquestId)}
              <li>
                {@render outlineRow(
                  step.label,
                  step.lineCount,
                  step.subtitleCount,
                  step.redactedLineCount,
                  () => {
                    if (isDrawer) onCloseMobile();
                    onJumpToSubquest(step.subquestId);
                  },
                  { idx: idx + 1, muted: !step.hasDialogue, isData: true },
                )}
              </li>
            {/each}
          </ol>
        {/if}
        {#if unattachedSummary !== null && onJumpToUnattached !== undefined}
          <div class={cn(outline.length > 0 && "mt-1.5 border-t border-border-subtle pt-1.5")}>
            {@render outlineRow(
              rt.unattachedConversations,
              unattachedSummary.lineCount,
              unattachedSummary.subtitleCount,
              unattachedSummary.redactedLineCount,
              () => {
                if (isDrawer) onCloseMobile();
                onJumpToUnattached();
              },
              { bold: true },
            )}
          </div>
        {/if}
      </div>
    {/if}
  {/snippet}
</ResponsiveSidePanel>
