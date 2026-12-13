<script lang="ts">
  import { Link } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Check from "@lucide/svelte/icons/check";
  import Clock from "@lucide/svelte/icons/clock";
  import Copy from "@lucide/svelte/icons/copy";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import { Button } from "@/components/ui/button";
  import type {
    DialogueLineRef,
    HydratedKey,
    SecondaryText,
    TextSearchQueryState,
  } from "@/generated/types";
  import { buildDialogueRefUrl, getPoolLabel } from "@/lib/dialogue-url.ts";
  import { getExcelGlossaryLabel } from "@/lib/excel-glossary.ts";
  import { buildExcelRefUrl } from "@/lib/excel-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import {
    formatDialogueSpeaker,
    shouldShowKeyVersionSpan,
    type FormattedSpeakerSignals,
  } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    keyItem: HydratedKey;
    channel: Channel;
    locale: Locale;
    valueFirstSeen: string;
    primaryLang: "zh-Hans" | "en";
    duplicateNodeKeys: ReadonlySet<string>;
    copiedId: string | null;
    onCopy: (id: string, value: string) => void;
    onOpenHistory: (textKey: string) => void;
    secondaryLocale?: Locale | null;
    secondaryLang?: "zh-Hans" | "en";
    altSecondary?: SecondaryText;
    changelog?: TextSearchQueryState["changelog"];
    diffViewMode?: "diff" | "latest";
    deferred?: boolean;
  }

  interface ExcelRefChip {
    readonly id: string;
    readonly kind: "excel";
    readonly href: string;
    readonly glossaryLabel: string | null;
    readonly label: string;
    readonly matchCount: number;
  }

  interface DialogueRefChip {
    readonly id: string;
    readonly kind: "dialogue";
    readonly href: string;
    readonly speaker: FormattedSpeakerSignals | null;
    readonly speakerTooltip: string | undefined;
    readonly container: string;
    readonly containerIsUiLabel: boolean;
  }

  type RefChip = ExcelRefChip | DialogueRefChip;

  let {
    keyItem,
    channel,
    locale,
    valueFirstSeen,
    primaryLang,
    duplicateNodeKeys,
    copiedId,
    onCopy,
    onOpenHistory,
    secondaryLocale = null,
    secondaryLang = "en",
    altSecondary = undefined,
    changelog = null,
    diffViewMode = "diff",
    deferred = false,
  }: Props = $props();

  let expandedRefs = $state(false);

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const keyCopyId = $derived(`key:${keyItem.text_key}`);
  const altCopyId = $derived(`alt:${keyItem.text_key}`);

  function isPoolCollectionKind(kind: DialogueLineRef["collection_kind"]): boolean {
    return kind === "talk_type" || kind === "global_dialog" || kind === "reminder";
  }

  function formatDialogueContainer(ref: DialogueLineRef): string {
    if (isPoolCollectionKind(ref.collection_kind)) {
      return getPoolLabel(ref.collection_id, t);
    }
    const chapterParts: string[] = [];
    if (ref.chapter_num && ref.chapter_num.trim().length > 0) {
      chapterParts.push(ref.chapter_num.trim());
    }
    if (ref.chapter_title && ref.chapter_title.trim().length > 0) {
      chapterParts.push(ref.chapter_title.trim());
    }
    const chapterLabel = chapterParts.join(" ");
    const title = ref.collection_title?.trim() ?? "";
    if (
      chapterLabel.length > 0 &&
      title.length > 0 &&
      title !== chapterLabel &&
      title !== (ref.chapter_title?.trim() ?? "")
    ) {
      return `${title} · ${chapterLabel}`;
    }
    return chapterLabel || title || ref.activity_title || ref.collection_id;
  }

  function buildSpeakerTooltip(speaker: FormattedSpeakerSignals | null): string | undefined {
    if (speaker === null) {
      return undefined;
    }
    const sep = uiLang === "zh-Hans" ? "：" : ": ";
    const parts: string[] = [];
    if (speaker.primary !== null) {
      parts.push(`${t.search.results.speakerRoleLabel}${sep}${speaker.primary}`);
    }
    if (speaker.override !== null) {
      parts.push(`${t.search.results.speakerOverrideLabel}${sep}${speaker.override}`);
    }
    if (speaker.title !== null) {
      parts.push(`${t.search.results.speakerTitleLabel}${sep}${speaker.title}`);
    } else if (speaker.primary === null && speaker.override === null) {
      parts.push(`${t.search.results.speakerTitleLabel}${sep}${speaker.displayName}`);
    }
    return parts.length > 0 ? parts.join(" · ") : undefined;
  }

  const refChips = $derived.by<readonly RefChip[]>(() => {
    const chips: RefChip[] = [];
    const excelRefs = keyItem.excel_refs ?? [];
    for (let i = 0; i < excelRefs.length; i += 1) {
      const ref = excelRefs[i];
      if (!ref) {
        continue;
      }
      chips.push({
        id: `excel-${i}-${ref.filename}-${ref.first_line}`,
        kind: "excel",
        href: buildExcelRefUrl(ref, {
          channel,
          locale,
          secondaryLocale,
        }),
        glossaryLabel: getExcelGlossaryLabel(ref.filename, uiLang),
        label: formatMessage(t.search.results.excelRefBadge, {
          filename: ref.filename,
          line: ref.first_line,
        }),
        matchCount: ref.match_count ?? 1,
      });
    }
    const dialogueRefs = keyItem.dialogue_refs ?? [];
    for (let i = 0; i < dialogueRefs.length; i += 1) {
      const ref = dialogueRefs[i];
      if (!ref) {
        continue;
      }
      const speaker = formatDialogueSpeaker(ref);
      const dupKey =
        ref.dialog_node_id !== null && ref.dialog_node_id !== undefined
          ? `${ref.collection_id}#${ref.dialog_node_id}`
          : null;
      chips.push({
        id: `dlg-${i}-${ref.collection_id}-${ref.dialog_node_id ?? ref.conversation_key ?? i}`,
        kind: "dialogue",
        href: buildDialogueRefUrl(ref, {
          locale,
          secondaryLocale,
          textKey: keyItem.text_key,
          disambiguateConv: dupKey !== null && duplicateNodeKeys.has(dupKey),
        }),
        speaker,
        speakerTooltip: buildSpeakerTooltip(speaker),
        container: formatDialogueContainer(ref),
        containerIsUiLabel: isPoolCollectionKind(ref.collection_kind),
      });
    }
    return chips;
  });

  const visibleChips = $derived(expandedRefs ? refChips : refChips.slice(0, 3));
  const hiddenCount = $derived(refChips.length - visibleChips.length);
  const altDiff = $derived(
    altSecondary?.change?.kind === "modified" ? (altSecondary.change.diff ?? []) : [],
  );
  const showAltDiff = $derived(changelog !== null && diffViewMode === "diff" && altDiff.length > 0);
  const altCopyLabel = $derived(
    secondaryLocale !== null
      ? formatMessage(t.search.results.copyLocaleText, { locale: secondaryLocale })
      : "",
  );
</script>

<li
  class={cn(
    "flex flex-col gap-1.5 rounded-lg border border-border-subtle bg-surface-subtle px-3 py-2",
    deferred && "deferred-key-row",
  )}
>
  <div class="flex flex-wrap items-center justify-between gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <code lang="en" class="font-mono text-xs font-semibold break-all text-foreground">
        {keyItem.text_key}
      </code>

      <button
        type="button"
        onclick={() => onCopy(keyCopyId, keyItem.text_key)}
        aria-label={t.search.results.copyKey}
        title={copiedId === keyCopyId ? t.search.results.copiedKey : t.search.results.copyKey}
        class="inline-flex size-6 items-center justify-center rounded-md border border-border-subtle bg-card text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
      >
        {#if copiedId === keyCopyId}
          <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
        {:else}
          <Copy class="size-3" aria-hidden="true" />
        {/if}
      </button>

      {#if shouldShowKeyVersionSpan(keyItem, valueFirstSeen, channel)}
        <span
          class="font-mono text-xs text-muted-foreground"
          title={formatMessage(t.search.results.keySpanTooltip, {
            version: keyItem.pair_first_seen,
          })}
        >
          {formatMessage(t.search.results.keySpan, { spans: keyItem.version_spans })}
        </span>
      {/if}
    </div>

    <Button variant="outline" size="xs" onclick={() => onOpenHistory(keyItem.text_key)}>
      <Clock class="size-3" aria-hidden="true" />
      <span>{t.search.results.historyButton}</span>
    </Button>
  </div>

  {#if altSecondary && secondaryLocale !== null}
    <div
      class="flex flex-col gap-1.5 rounded-md border border-border-subtle bg-card px-2.5 py-1.5 text-xs leading-relaxed"
    >
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0 flex-1">
          <span
            class="mr-1.5 inline-flex items-center gap-1.5 font-mono font-medium text-muted-foreground"
          >
            <span>
              {formatMessage(t.search.results.altSecondaryLabel, {
                locale: secondaryLocale,
              })}
            </span>
            {#if altSecondary.change?.kind === "added"}
              <span
                class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-1.5 py-px font-sans text-[11px] font-medium text-diff-add-foreground"
              >
                {t.search.results.changeAdded}
              </span>
            {:else if altSecondary.change?.kind === "modified"}
              <span
                class="inline-flex items-center rounded-full border border-diff-mod-border bg-diff-mod px-1.5 py-px font-sans text-[11px] font-medium text-diff-mod-foreground"
              >
                {t.search.results.changeModified}
              </span>
            {/if}
          </span>
          {#if !showAltDiff}
            <span lang={secondaryLang}>
              <AnnotatedText
                text={altSecondary.text}
                rubies={altSecondary.rubies}
                class="text-foreground"
              />
            </span>
          {/if}
        </div>
        <button
          type="button"
          onclick={() => onCopy(altCopyId, altSecondary.text)}
          aria-label={altCopyLabel}
          title={copiedId === altCopyId ? t.search.results.copiedText : altCopyLabel}
          class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if copiedId === altCopyId}
            <Check class="size-3 text-diff-add-foreground" aria-hidden="true" />
          {:else}
            <Copy class="size-3" aria-hidden="true" />
          {/if}
        </button>
      </div>
      {#if showAltDiff}
        <DiffView
          blocks={altDiff}
          text={altSecondary.text}
          rubies={altSecondary.rubies}
          oldRubies={altSecondary.change?.kind === "modified"
            ? altSecondary.change.old_rubies
            : undefined}
          oldHighlights={altSecondary.change?.kind === "modified"
            ? (altSecondary.change.old_text_highlights ?? [])
            : []}
          lang={secondaryLang}
          textSize="xs"
        />
      {/if}
    </div>
  {/if}

  {#if refChips.length > 0}
    <div class="flex flex-wrap items-center gap-1.5">
      {#each visibleChips as chip (chip.id)}
        {#if chip.kind === "excel"}
          <Link
            href={chip.href}
            prefetch
            class="group inline-flex max-w-full flex-wrap items-center gap-x-1 gap-y-0.5 rounded-md border border-border-subtle bg-card px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:bg-accent/40 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Table2
              class="size-3 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            {#if chip.glossaryLabel !== null}
              <span class="min-w-0 font-medium break-words text-foreground">
                {chip.glossaryLabel}
              </span>
              <span class="shrink-0 text-border" aria-hidden="true">|</span>
            {/if}
            <span lang="en" class="min-w-0 font-mono break-all">{chip.label}</span>
            {#if chip.matchCount > 1}
              <span
                lang="en"
                class="shrink-0 rounded-sm bg-surface-subtle px-1 py-px font-mono text-[10px] text-muted-foreground"
              >
                ×{chip.matchCount}
              </span>
            {/if}
            <ArrowUpRight
              class="size-3 shrink-0 text-muted-foreground/70 transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
          </Link>
        {:else}
          <Link
            href={chip.href}
            class="group inline-flex max-w-full flex-wrap items-center gap-x-1 gap-y-0.5 rounded-md border border-border-subtle bg-card px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:bg-accent/40 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <MessagesSquare
              class="size-3 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            {#if chip.speaker !== null}
              <span
                class="inline-flex min-w-0 flex-wrap items-center gap-x-1 gap-y-0.5"
                title={chip.speakerTooltip}
              >
                {#if chip.speaker.rolePrefix !== null}
                  <span lang={primaryLang} class="break-words text-muted-foreground">
                    {chip.speaker.rolePrefix}
                  </span>
                  <span class="shrink-0 text-muted-foreground" aria-hidden="true">→</span>
                {/if}
                <span lang={primaryLang} class="font-medium break-words text-foreground">
                  {chip.speaker.displayName}
                </span>
                {#if chip.speaker.title !== null}
                  <span
                    lang={primaryLang}
                    class="rounded-sm bg-surface-subtle px-1.5 py-px text-[11px] break-words text-muted-foreground"
                  >
                    {chip.speaker.title}
                  </span>
                {/if}
              </span>
              <span class="shrink-0 text-border" aria-hidden="true">|</span>
            {/if}
            <span
              lang={chip.containerIsUiLabel ? undefined : primaryLang}
              class="min-w-0 break-words"
            >
              {chip.container}
            </span>
            <ArrowUpRight
              class="size-3 shrink-0 text-muted-foreground/70 transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
          </Link>
        {/if}
      {/each}

      {#if refChips.length > 3}
        <button
          type="button"
          aria-expanded={expandedRefs}
          onclick={() => {
            expandedRefs = !expandedRefs;
          }}
          class="inline-flex items-center rounded-md border border-border-subtle bg-card px-2 py-0.5 text-xs font-medium text-primary transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          {#if expandedRefs}
            {t.search.results.lessRefs}
          {:else}
            {formatMessage(t.search.results.moreRefs, { count: hiddenCount })}
          {/if}
        </button>
      {/if}
    </div>
  {/if}
</li>
