<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Clock from "@lucide/svelte/icons/clock";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import { AppLink, CopyButton, StatusBadge } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type {
    DialogueLineRef,
    HydratedKey,
    SecondaryText,
    TextSearchQueryState,
  } from "@/generated/types";
  import { isPoolCollectionKind } from "@/lib/dialogue-filter.ts";
  import { buildSpeakerTooltip } from "@/lib/dialogue-script.ts";
  import { buildDialogueRefUrl, getCollectionKindLabel, getPoolLabel } from "@/lib/dialogue-url.ts";
  import { buildExcelRefUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker, shouldShowKeyVersionSpan } from "@/lib/text-render.ts";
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
  const r = $derived(i18n.t.search.results);
  const keyCopyId = $derived(`key:${keyItem.text_key}`);
  const altCopyId = $derived(`alt:${keyItem.text_key}`);

  function formatDialogueContainer(ref: DialogueLineRef): string {
    if (isPoolCollectionKind(ref.collection_kind)) return getPoolLabel(ref.collection_id, i18n.t);
    const title = ref.collection_title?.trim() ?? "";
    if (
      ref.collection_kind === "homeworld" ||
      ref.collection_kind === "gcg" ||
      ref.collection_kind === "role_combat"
    ) {
      return `${getCollectionKindLabel(ref.collection_kind, i18n.t)} · ${title || ref.collection_id}`;
    }
    const ch = [ref.chapter_num?.trim(), ref.chapter_title?.trim()].filter(Boolean).join(" ");
    if (ch && title && title !== ch && title !== (ref.chapter_title?.trim() ?? "")) {
      return `${title} · ${ch}`;
    }
    return ch || title || ref.activity_title || ref.collection_id;
  }

  const refChips = $derived([
    ...(keyItem.excel_refs ?? []).map((ref, i) => ({
      id: `excel-${i}-${ref.filename}-${ref.first_line}`,
      kind: "excel" as const,
      href: buildExcelRefUrl(ref, { channel, locale, secondaryLocale }),
      label: i18n.fmt(r.excelRefBadge, { filename: ref.filename, line: ref.first_line }),
      matchCount: ref.match_count ?? 1,
    })),
    ...(keyItem.dialogue_refs ?? []).map((ref, i) => {
      const speaker = formatDialogueSpeaker(ref);
      const dupKey =
        ref.dialog_node_id != null ? `${ref.collection_id}#${ref.dialog_node_id}` : null;
      return {
        id: `dlg-${i}-${ref.collection_id}-${ref.dialog_node_id ?? ref.conversation_key ?? i}`,
        kind: "dialogue" as const,
        href: buildDialogueRefUrl(ref, {
          channel,
          locale,
          secondaryLocale,
          textKey: keyItem.text_key,
          disambiguateConv: dupKey !== null && duplicateNodeKeys.has(dupKey),
        }),
        speaker,
        speakerTooltip: buildSpeakerTooltip(speaker, i18n.lang, i18n.t),
        container: formatDialogueContainer(ref),
        containerIsUiLabel: isPoolCollectionKind(ref.collection_kind),
      };
    }),
  ]);

  const visibleChips = $derived(expandedRefs ? refChips : refChips.slice(0, 3));
  const altMod = $derived(altSecondary?.change?.kind === "modified" ? altSecondary.change : null);
  const altDiff = $derived(altMod?.diff ?? []);
  const showAltDiff = $derived(changelog !== null && diffViewMode === "diff" && altDiff.length > 0);
</script>

<li
  class={cn(
    "flex flex-col gap-1.5 rounded-lg border border-border-subtle bg-surface-subtle px-3 py-2",
    deferred && "deferred-row",
  )}
>
  <div class="flex flex-wrap items-center justify-between gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <code lang="en" class="font-mono text-xs font-semibold break-all text-foreground">
        {keyItem.text_key}
      </code>
      <CopyButton
        copied={copiedId === keyCopyId}
        onclick={() => onCopy(keyCopyId, keyItem.text_key)}
        label={r.copyKey}
        copiedLabel={r.copiedKey}
      />
      {#if shouldShowKeyVersionSpan(keyItem, valueFirstSeen, channel)}
        <span
          class="font-mono text-xs text-muted-foreground"
          title={i18n.fmt(r.keySpanTooltip, { version: keyItem.pair_first_seen })}
        >
          {i18n.fmt(r.keySpan, { spans: keyItem.version_spans })}
        </span>
      {/if}
    </div>

    <Button variant="outline" size="xs" onclick={() => onOpenHistory(keyItem.text_key)}>
      <Clock class="size-3" aria-hidden="true" />
      <span>{r.historyButton}</span>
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
            <span>{i18n.fmt(r.altSecondaryLabel, { locale: secondaryLocale })}</span>
            {#if altSecondary.change?.kind === "added" || altSecondary.change?.kind === "modified"}
              <StatusBadge
                tone={altSecondary.change.kind === "added" ? "add" : "mod"}
                class="px-1.5 font-sans"
              >
                {altSecondary.change.kind === "added" ? r.changeAdded : r.changeModified}
              </StatusBadge>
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
        <CopyButton
          copied={copiedId === altCopyId}
          onclick={() => onCopy(altCopyId, altSecondary.text)}
          label={i18n.fmt(r.copyLocaleText, { locale: secondaryLocale })}
          copiedLabel={r.copiedText}
          variant="ghost"
          class="rounded-sm"
        />
      </div>
      {#if showAltDiff}
        <DiffView
          blocks={altDiff}
          text={altSecondary.text}
          rubies={altSecondary.rubies}
          oldRubies={altMod?.old_rubies}
          oldHighlights={altMod?.old_text_highlights ?? []}
          lang={secondaryLang}
          textSize="xs"
        />
      {/if}
    </div>
  {/if}

  {#if refChips.length > 0}
    <div class="flex flex-wrap items-center gap-1.5">
      {#each visibleChips as chip (chip.id)}
        <AppLink
          href={chip.href}
          prefetch={chip.kind === "excel"}
          class="group inline-flex max-w-full flex-wrap items-center gap-x-1 gap-y-0.5 rounded-md border border-border-subtle bg-card px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:bg-accent/40 hover:text-foreground"
        >
          {#if chip.kind === "excel"}
            <Table2
              class="size-3 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            <span lang="en" class="min-w-0 font-mono font-medium break-all text-foreground">
              {chip.label}
            </span>
            {#if chip.matchCount > 1}
              <span
                lang="en"
                class="shrink-0 rounded-sm bg-surface-subtle px-1 py-px font-mono text-[10px] text-muted-foreground"
              >
                ×{chip.matchCount}
              </span>
            {/if}
          {:else}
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
          {/if}
          <ArrowUpRight
            class="size-3 shrink-0 text-muted-foreground/70 transition-colors group-hover:text-primary"
            aria-hidden="true"
          />
        </AppLink>
      {/each}

      {#if refChips.length > 3}
        <button
          type="button"
          aria-expanded={expandedRefs}
          onclick={() => (expandedRefs = !expandedRefs)}
          class="inline-flex items-center rounded-md border border-border-subtle bg-card px-2 py-0.5 text-xs font-medium text-primary transition-colors hover:bg-accent hover:text-accent-foreground"
        >
          {expandedRefs ? r.lessRefs : i18n.fmt(r.moreRefs, { count: refChips.length - 3 })}
        </button>
      {/if}
    </div>
  {/if}
</li>
