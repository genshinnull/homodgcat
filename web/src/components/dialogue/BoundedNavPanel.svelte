<script lang="ts">
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import ListTree from "@lucide/svelte/icons/list-tree";
  import PanelRightClose from "@lucide/svelte/icons/panel-right-close";
  import Users from "@lucide/svelte/icons/users";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import X from "@lucide/svelte/icons/x";
  import { tick } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { SearchInput } from "@/components/shared";
  import type { CollectionSpeakerBreakdown, RedactedVoiceCueView } from "@/generated/types";
  import {
    formatVoiceCueLabel,
    matchesSpeakerQuery,
    voiceCueKey,
    type SubquestOutlineItem,
    type UnattachedOutlineSummary,
  } from "@/lib/dialogue-script.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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
  let filterQuery = $derived.by(() => {
    void locale;
    return "";
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
  const isVoiceCueMode = $derived(voiceCues.length > 0 && onToggleVoiceCue !== undefined);
  const selectedSet = $derived(new Set(selectedSpeakers));
  const selectedVoiceCueSet = $derived(new Set(selectedVoiceCues));
  const hasOutline = $derived(outline.length > 0 || unattachedSummary !== null);
  const hasCastEntries = $derived(isVoiceCueMode ? voiceCues.length > 0 : speakers.length > 0);
  const effectiveTab = $derived<"cast" | "outline">(
    !hasCastEntries && hasOutline
      ? "outline"
      : activeTab === "outline" && !hasOutline
        ? "cast"
        : activeTab,
  );
  const filteredSpeakers = $derived(speakers.filter((sp) => matchesSpeakerQuery(sp, filterQuery)));
  const metadataFallbackSpeakers = $derived(
    speakers.filter((sp) => Boolean(sp.is_metadata_fallback)),
  );
  const filteredVoiceCues = $derived.by(() => {
    const q = filterQuery.trim().toLowerCase();
    if (q.length === 0) {
      return voiceCues;
    }
    return voiceCues.filter((cue) => {
      const label = formatVoiceCueLabel(cue).toLowerCase();
      return (
        label.includes(q) ||
        cue.voice_dir.toLowerCase().includes(q) ||
        cue.voice_token.toLowerCase().includes(q) ||
        cue.sample_file.toLowerCase().includes(q)
      );
    });
  });
  const selectedLineTotal = $derived(
    isVoiceCueMode
      ? voiceCues
          .filter((cue) => selectedVoiceCueSet.has(voiceCueKey(cue)))
          .reduce((acc, cue) => acc + cue.voiced_line_count, 0)
      : speakers
          .filter((sp) => selectedSet.has(sp.name))
          .reduce((acc, sp) => acc + sp.line_count, 0),
  );

  let pointerDownOutside = false;

  const syncDrawerModal: Attachment<HTMLDialogElement> = (dialog) => {
    if (mobileOpen) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
    if (typeof window === "undefined" || !window.matchMedia) {
      return;
    }
    const mq = window.matchMedia("(min-width: 1280px)");
    const onChange = (event: MediaQueryListEvent): void => {
      if (event.matches && dialog.open) {
        dialog.close();
      }
    };
    mq.addEventListener("change", onChange);
    return () => {
      mq.removeEventListener("change", onChange);
    };
  };

  function handleTabKeydown(event: KeyboardEvent, idPrefix: string): void {
    if (!hasOutline || !hasCastEntries) {
      return;
    }
    let nextTab: "cast" | "outline" | null = null;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      nextTab = effectiveTab === "cast" ? "outline" : "cast";
    } else if (event.key === "Home") {
      nextTab = "cast";
    } else if (event.key === "End") {
      nextTab = "outline";
    }
    if (nextTab === null) {
      return;
    }
    event.preventDefault();
    activeTab = nextTab;
    const targetId = `bounded-tab-${nextTab}-${idPrefix}`;
    void tick().then(() => {
      if (typeof document !== "undefined") {
        document.getElementById(targetId)?.focus();
      }
    });
  }

  function formatTitleVariant(name: string): string {
    return locale === "CHS" ? `「${name}」` : `(${name})`;
  }

  function isOutsideRect(clientX: number, clientY: number, rect: DOMRect): boolean {
    return (
      clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom
    );
  }
</script>

{#snippet panelBody(isDrawer: boolean)}
  {const idPrefix = $derived(isDrawer ? "drawer" : "aside")}
  <div class="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5">
    <div
      role="tablist"
      aria-label={t.dialogue.reader.navPanelAriaLabel}
      class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
    >
      {#if hasCastEntries || !hasOutline}
        <button
          id={`bounded-tab-cast-${idPrefix}`}
          type="button"
          role="tab"
          tabindex={effectiveTab === "cast" ? 0 : -1}
          aria-selected={effectiveTab === "cast"}
          aria-controls={`bounded-panel-cast-${idPrefix}`}
          onkeydown={(event) => handleTabKeydown(event, idPrefix)}
          onclick={() => {
            activeTab = "cast";
          }}
          class={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            effectiveTab === "cast"
              ? "bg-primary font-semibold text-primary-foreground"
              : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          {#if isVoiceCueMode}
            <Volume2 class="size-3.5" aria-hidden="true" />
            <span>
              {formatMessage(t.dialogue.reader.navTabVoiceCues, {
                count: numberFormatter.format(voiceCues.length),
              })}
            </span>
          {:else}
            <Users class="size-3.5" aria-hidden="true" />
            <span>
              {formatMessage(t.dialogue.reader.navTabCast, {
                count: numberFormatter.format(speakers.length),
              })}
            </span>
          {/if}
        </button>
      {/if}
      {#if hasOutline}
        <button
          id={`bounded-tab-outline-${idPrefix}`}
          type="button"
          role="tab"
          tabindex={effectiveTab === "outline" ? 0 : -1}
          aria-selected={effectiveTab === "outline"}
          aria-controls={`bounded-panel-outline-${idPrefix}`}
          onkeydown={(event) => handleTabKeydown(event, idPrefix)}
          onclick={() => {
            activeTab = "outline";
          }}
          class={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            effectiveTab === "outline"
              ? "bg-primary font-semibold text-primary-foreground"
              : "text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          <ListTree class="size-3.5" aria-hidden="true" />
          <span>{t.dialogue.reader.navTabOutline}</span>
        </button>
      {/if}
    </div>

    <button
      type="button"
      onclick={() => {
        onHoverSpeaker(null);
        onHoverVoiceCue?.(null);
        if (isDrawer) {
          onCloseMobile();
        } else {
          onCloseDesktop();
        }
      }}
      aria-label={t.dialogue.reader.navPanelClose}
      title={t.dialogue.reader.navPanelClose}
      class="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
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
      id={`bounded-panel-cast-${idPrefix}`}
      role="tabpanel"
      aria-labelledby={`bounded-tab-cast-${idPrefix}`}
      class="flex min-h-0 flex-1 flex-col"
    >
      <div class="flex flex-col gap-2 border-b border-border-subtle px-3 py-2.5">
        <SearchInput
          bind:value={filterQuery}
          ariaLabel={isVoiceCueMode
            ? t.dialogue.reader.filterVoiceCuesPlaceholder
            : t.dialogue.reader.filterSpeakersPlaceholder}
          placeholder={isVoiceCueMode
            ? t.dialogue.reader.filterVoiceCuesPlaceholder
            : t.dialogue.reader.filterSpeakersPlaceholder}
        />

        {#if isVoiceCueMode ? selectedVoiceCues.length > 0 : selectedSpeakers.length > 0}
          <div
            class="flex items-center justify-between gap-2 rounded-lg border border-primary/25 bg-accent/35 px-2.5 py-1.5 text-xs"
          >
            <span class="font-medium text-foreground">
              {formatMessage(
                isVoiceCueMode
                  ? t.dialogue.reader.selectedVoiceCuesCount
                  : t.dialogue.reader.selectedSpeakersCount,
                {
                  count: isVoiceCueMode ? selectedVoiceCues.length : selectedSpeakers.length,
                  lines: numberFormatter.format(selectedLineTotal),
                },
              )}
            </span>
            <button
              type="button"
              onclick={() => {
                if (isVoiceCueMode) {
                  onClearVoiceCues?.();
                } else {
                  onClearSpeakers();
                }
              }}
              class="shrink-0 text-[11px] font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              {formatMessage(t.dialogue.reader.clearSpeakerSelection, {
                count: isVoiceCueMode ? selectedVoiceCues.length : selectedSpeakers.length,
              })}
            </button>
          </div>
        {/if}
      </div>

      <div class="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {#if isVoiceCueMode}
          {#if filteredVoiceCues.length === 0}
            <p class="px-2 py-6 text-center text-xs text-muted-foreground">
              {t.dialogue.browse.emptyResults}
            </p>
          {:else}
            <ul class="flex flex-col gap-1">
              {#each filteredVoiceCues as cue (voiceCueKey(cue))}
                {const cueKey = $derived(voiceCueKey(cue))}
                {const cueLabel = $derived(formatVoiceCueLabel(cue))}
                {const isSelected = $derived(selectedVoiceCueSet.has(cueKey))}
                {const color = $derived(voiceCueColors.get(cueKey) ?? null)}
                {const bins = $derived(voiceCueSparklines.get(cueKey) ?? [])}
                <li>
                  <button
                    type="button"
                    aria-pressed={isSelected}
                    title={cue.sample_file}
                    onclick={() => onToggleVoiceCue?.(cueKey, isDrawer)}
                    onpointerenter={(event) => {
                      if (event.pointerType === "mouse") {
                        onHoverVoiceCue?.(cueKey);
                      }
                    }}
                    onpointerleave={() => onHoverVoiceCue?.(null)}
                    class={cn(
                      "flex w-full flex-col gap-1 rounded-lg border px-2.5 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                      isSelected
                        ? "border-primary/50 bg-accent/60"
                        : "border-transparent hover:border-border-subtle hover:bg-surface-subtle",
                    )}
                  >
                    <div class="flex items-center justify-between gap-2">
                      <span class="flex min-w-0 items-center gap-1.5">
                        <span
                          class="size-2 shrink-0 rounded-full bg-[var(--dot-color)] opacity-[var(--dot-op)]"
                          style:--dot-color={color ?? "var(--muted-foreground)"}
                          style:--dot-op={color ? "1" : "0.4"}
                          aria-hidden="true"
                        ></span>
                        <code
                          lang="en"
                          class="truncate font-mono text-xs font-medium text-foreground"
                        >
                          {cueLabel}
                        </code>
                      </span>
                      <span
                        class="flex shrink-0 items-center gap-1 font-mono text-[11px] text-muted-foreground tabular-nums"
                      >
                        <Volume2 class="size-2.5 shrink-0 opacity-80" aria-hidden="true" />
                        <span>{numberFormatter.format(cue.voiced_line_count)}</span>
                      </span>
                    </div>

                    {#if bins.length > 0}
                      <div
                        class="mt-0.5 flex h-2.5 w-full items-end gap-px overflow-hidden rounded-xs bg-surface-subtle/90 px-0.5 pt-0.5"
                        aria-hidden="true"
                      >
                        {#each bins as level, binIdx (`vc-${cueKey}-${binIdx}`)}
                          <span
                            class="h-[var(--bar-h)] flex-1 rounded-t-[1px] bg-[var(--bar-bg)] opacity-[var(--bar-op)]"
                            style:--bar-h={level > 0 ? `${Math.round(level * 100)}%` : "0%"}
                            style:--bar-bg={color ?? "var(--muted-foreground)"}
                            style:--bar-op={level > 0
                              ? isSelected
                                ? "0.95"
                                : color
                                  ? "0.75"
                                  : "0.42"
                              : "0"}
                          ></span>
                        {/each}
                      </div>
                    {/if}
                  </button>
                </li>
              {/each}
            </ul>
          {/if}

          {#if metadataFallbackSpeakers.length > 0}
            <div class="mt-3 border-t border-border-subtle px-1 pt-2.5">
              <div class="mb-1.5 flex items-center justify-between gap-2 px-1">
                <span class="text-[11px] font-medium text-muted-foreground">
                  {t.dialogue.reader.metadataFallbackSection}
                </span>
                <span class="font-mono text-[10px] text-muted-foreground tabular-nums">
                  {numberFormatter.format(metadataFallbackSpeakers.length)}
                </span>
              </div>
              <div class="flex flex-wrap gap-1 px-1">
                {#each metadataFallbackSpeakers as sp (sp.name)}
                  <span
                    lang={primaryLang}
                    title={t.dialogue.reader.metadataFallbackTooltip}
                    class="inline-flex items-center rounded-full border border-warning-border/75 bg-warning/35 px-2 py-0.5 text-[11px] text-warning-foreground"
                  >
                    {sp.name}
                  </span>
                {/each}
              </div>
            </div>
          {/if}
        {:else if filteredSpeakers.length === 0}
          <p class="px-2 py-6 text-center text-xs text-muted-foreground">
            {t.dialogue.browse.emptyResults}
          </p>
        {:else}
          <ul class="flex flex-col gap-1">
            {#each filteredSpeakers as sp (sp.name)}
              {const isFallback = $derived(Boolean(sp.is_metadata_fallback))}
              {#if isFallback}
                <li
                  title={t.dialogue.reader.metadataFallbackTooltip}
                  class="flex items-center justify-between gap-2 rounded-lg border border-transparent px-2.5 py-2 text-left"
                >
                  <span class="flex min-w-0 items-center gap-1.5">
                    <span
                      class="size-2 shrink-0 rounded-full bg-muted-foreground/35"
                      aria-hidden="true"
                    ></span>
                    <span lang={primaryLang} class="truncate text-xs font-medium text-foreground">
                      {sp.name}
                    </span>
                  </span>
                  <span
                    class="shrink-0 rounded-full border border-warning-border/80 bg-warning/70 px-1.5 py-px text-[10px] font-medium text-warning-foreground"
                  >
                    {t.dialogue.reader.metadataFallbackBadge}
                  </span>
                </li>
              {:else}
                {const isSelected = $derived(selectedSet.has(sp.name))}
                {const color = $derived(speakerColors.get(sp.name) ?? null)}
                {const bins = $derived(sparklines.get(sp.name) ?? [])}
                {const overrides = $derived(sp.override_variants ?? [])}
                {const titles = $derived(sp.title_variants ?? [])}
                <li>
                  <button
                    type="button"
                    aria-pressed={isSelected}
                    onclick={() => onToggleSpeaker(sp.name, isDrawer)}
                    onpointerenter={(event) => {
                      if (event.pointerType === "mouse") {
                        onHoverSpeaker(sp.name);
                      }
                    }}
                    onpointerleave={() => onHoverSpeaker(null)}
                    class={cn(
                      "flex w-full flex-col gap-1 rounded-lg border px-2.5 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                      isSelected
                        ? "border-primary/50 bg-accent/60"
                        : "border-transparent hover:border-border-subtle hover:bg-surface-subtle",
                    )}
                  >
                    <div class="flex items-center justify-between gap-2">
                      <span class="flex min-w-0 items-center gap-1.5">
                        <span
                          class="size-2 shrink-0 rounded-full bg-[var(--dot-color)] opacity-[var(--dot-op)]"
                          style:--dot-color={color ?? "var(--muted-foreground)"}
                          style:--dot-op={color ? "1" : "0.4"}
                          aria-hidden="true"
                        ></span>
                        <span
                          lang={primaryLang}
                          class="truncate text-xs font-medium text-foreground"
                        >
                          {sp.name}
                        </span>
                      </span>
                      <span
                        class="flex shrink-0 items-center gap-1.5 font-mono text-[11px] text-muted-foreground tabular-nums"
                      >
                        <span>{numberFormatter.format(sp.line_count)}</span>
                        {#if (sp.voiced_line_count ?? 0) > 0}
                          <span
                            title={t.dialogue.voice.voicedBadgeTooltip}
                            class="inline-flex items-center gap-0.5 text-[10px] text-muted-foreground/80"
                          >
                            <Volume2 class="size-2.5 shrink-0" aria-hidden="true" />
                            <span>{numberFormatter.format(sp.voiced_line_count ?? 0)}</span>
                            <span class="sr-only">{t.dialogue.voice.voicedLinesSr}</span>
                          </span>
                        {/if}
                      </span>
                    </div>

                    {#if overrides.length > 0 || titles.length > 0}
                      <div
                        lang={primaryLang}
                        class="flex flex-wrap gap-x-1.5 gap-y-0.5 pl-3.5 text-[10px] text-muted-foreground"
                      >
                        {#each overrides as ov (ov.name)}
                          <span class="break-words">→ {ov.name}</span>
                        {/each}
                        {#each titles as tl (tl.name)}
                          <span class="break-words opacity-80">{formatTitleVariant(tl.name)}</span>
                        {/each}
                      </div>
                    {/if}

                    {#if bins.length > 0}
                      <div
                        class="mt-0.5 flex h-2.5 w-full items-end gap-px overflow-hidden rounded-xs bg-surface-subtle/90 px-0.5 pt-0.5"
                        aria-hidden="true"
                      >
                        {#each bins as level, binIdx (`sp-${sp.name}-${binIdx}`)}
                          <span
                            class="h-[var(--bar-h)] flex-1 rounded-t-[1px] bg-[var(--bar-bg)] opacity-[var(--bar-op)]"
                            style:--bar-h={level > 0 ? `${Math.round(level * 100)}%` : "0%"}
                            style:--bar-bg={color ?? "var(--muted-foreground)"}
                            style:--bar-op={level > 0
                              ? isSelected
                                ? "0.95"
                                : color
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
      </div>
    </div>
  {:else}
    <div
      id={`bounded-panel-outline-${idPrefix}`}
      role="tabpanel"
      aria-labelledby={`bounded-tab-outline-${idPrefix}`}
      class="min-h-0 flex-1 overflow-y-auto px-2 py-2"
    >
      {#if outline.length > 0}
        <ol class="flex flex-col gap-1">
          {#each outline as step, idx (step.subquestId)}
            <li>
              <button
                type="button"
                onclick={() => {
                  if (isDrawer) {
                    onCloseMobile();
                  }
                  onJumpToSubquest(step.subquestId);
                }}
                class={cn(
                  "flex w-full items-start justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                  step.hasDialogue ? "text-foreground" : "text-muted-foreground/75",
                )}
              >
                <span class="flex min-w-0 items-start gap-1.5">
                  <span
                    class={cn(
                      "shrink-0 font-mono text-[11px]",
                      step.hasDialogue ? "text-muted-foreground" : "text-muted-foreground/65",
                    )}
                  >
                    {idx + 1}.
                  </span>
                  <span lang={primaryLang} class="min-w-0 break-words">
                    {step.label}
                  </span>
                </span>
                {#if step.lineCount > 0}
                  <span class="shrink-0 font-mono text-[11px] text-muted-foreground">
                    {numberFormatter.format(step.lineCount)}
                  </span>
                {:else if step.subtitleCount > 0}
                  <span class="shrink-0 font-mono text-[11px] text-muted-foreground">
                    {formatMessage(t.dialogue.browse.subtitlesCount, { count: step.subtitleCount })}
                  </span>
                {:else if step.redactedLineCount > 0}
                  <span
                    class="inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] text-warning-foreground tabular-nums"
                  >
                    <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                    <span>{numberFormatter.format(step.redactedLineCount)}</span>
                  </span>
                {/if}
              </button>
            </li>
          {/each}
        </ol>
      {/if}
      {#if unattachedSummary !== null && onJumpToUnattached !== undefined}
        <div class={cn(outline.length > 0 ? "mt-1.5 border-t border-border-subtle pt-1.5" : "")}>
          <button
            type="button"
            onclick={() => {
              if (isDrawer) {
                onCloseMobile();
              }
              onJumpToUnattached();
            }}
            class="flex w-full items-start justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-surface-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <span class="min-w-0 font-medium break-words">
              {t.dialogue.reader.unattachedConversations}
            </span>
            {#if unattachedSummary.lineCount > 0}
              <span class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
                {numberFormatter.format(unattachedSummary.lineCount)}
              </span>
            {:else if unattachedSummary.subtitleCount > 0}
              <span class="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
                {formatMessage(t.dialogue.browse.subtitlesCount, {
                  count: unattachedSummary.subtitleCount,
                })}
              </span>
            {:else if unattachedSummary.redactedLineCount > 0}
              <span
                class="inline-flex shrink-0 items-center gap-0.5 font-mono text-[11px] text-warning-foreground tabular-nums"
              >
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>{numberFormatter.format(unattachedSummary.redactedLineCount)}</span>
              </span>
            {/if}
          </button>
        </div>
      {/if}
    </div>
  {/if}
{/snippet}

{#if desktopOpen}
  <aside
    aria-label={t.dialogue.reader.navPanelAriaLabel}
    class="sticky top-[calc(var(--sticky-header-offset)+0.75rem)] hidden max-h-[calc(100dvh-var(--sticky-header-offset)-1.5rem)] w-72 shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs xl:flex"
  >
    {@render panelBody(false)}
  </aside>
{/if}

<dialog
  {@attach syncDrawerModal}
  closedby="any"
  aria-label={t.dialogue.reader.navPanelAriaLabel}
  onclose={() => {
    onHoverSpeaker(null);
    onHoverVoiceCue?.(null);
    if (mobileOpen) {
      onCloseMobile();
    }
  }}
  onpointerdown={(event) => {
    if ("closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    pointerDownOutside =
      event.target === dialog &&
      isOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
  }}
  onpointerup={(event) => {
    if (!pointerDownOutside || "closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    const outside =
      event.target === dialog &&
      isOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
    pointerDownOutside = false;
    if (outside && dialog.open) {
      dialog.close();
    }
  }}
  class="m-0 ml-auto h-dvh max-h-dvh w-full max-w-sm flex-col overflow-hidden border-l border-border bg-card p-0 text-foreground open:flex xl:hidden"
>
  {@render panelBody(true)}
</dialog>
