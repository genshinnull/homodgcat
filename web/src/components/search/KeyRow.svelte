<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Clock from "@lucide/svelte/icons/clock";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import { changeBadge } from "@/components/search/KeyHistoryDrawer.svelte";
  import { AppLink, CopyButton } from "@/components/shared";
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

  let p: Props = $props();
  let expandedRefs = $state(false);

  const r = $derived(i18n.t.search.results);
  const secLoc = $derived(p.secondaryLocale ?? null);
  const secLang = $derived(p.secondaryLang ?? "en");
  const keyCopyId = $derived(`key:${p.keyItem.text_key}`);
  const altCopyId = $derived(`alt:${p.keyItem.text_key}`);

  function formatContainer(ref: DialogueLineRef): string {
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
    if (ch && title && title !== ch && title !== (ref.chapter_title?.trim() ?? ""))
      return `${title} · ${ch}`;
    return ch || title || ref.activity_title || ref.collection_id;
  }

  const refChips = $derived([
    ...(p.keyItem.excel_refs ?? []).map((ref, i) => ({
      id: `excel-${i}-${ref.filename}-${ref.first_line}`,
      kind: "excel" as const,
      href: buildExcelRefUrl(ref, {
        channel: p.channel,
        locale: p.locale,
        secondaryLocale: secLoc,
      }),
      label: i18n.fmt(r.excelRefBadge, { filename: ref.filename, line: ref.first_line }),
      matchCount: ref.match_count ?? 1,
    })),
    ...(p.keyItem.dialogue_refs ?? []).map((ref, i) => {
      const speaker = formatDialogueSpeaker(ref);
      const dupKey =
        ref.dialog_node_id != null ? `${ref.collection_id}#${ref.dialog_node_id}` : null;
      return {
        id: `dlg-${i}-${ref.collection_id}-${ref.dialog_node_id ?? ref.conversation_key ?? i}`,
        kind: "dialogue" as const,
        href: buildDialogueRefUrl(ref, {
          channel: p.channel,
          locale: p.locale,
          secondaryLocale: secLoc,
          textKey: p.keyItem.text_key,
          disambiguateConv: dupKey !== null && p.duplicateNodeKeys.has(dupKey),
        }),
        speaker,
        speakerTooltip: buildSpeakerTooltip(speaker, i18n.lang, i18n.t),
        container: formatContainer(ref),
        containerIsUiLabel: isPoolCollectionKind(ref.collection_kind),
      };
    }),
  ]);

  const visibleChips = $derived(expandedRefs ? refChips : refChips.slice(0, 3));
  const altMod = $derived(
    p.altSecondary?.change?.kind === "modified" ? p.altSecondary.change : null,
  );
  const altDiff = $derived(altMod?.diff ?? []);
  const showAltDiff = $derived(
    (p.changelog ?? null) !== null && (p.diffViewMode ?? "diff") === "diff" && altDiff.length > 0,
  );
</script>

{#snippet chipLink(chip: (typeof refChips)[number])}
  <AppLink
    href={chip.href}
    prefetch={chip.kind === "excel"}
    class="group ui-chip max-w-full flex-wrap gap-x-1 gap-y-0.5 rounded-md bg-card px-2 py-0.5 text-xs text-muted-foreground hover:border-primary/50 hover:bg-accent/40 hover:text-foreground"
  >
    {#if chip.kind === "excel"}
      <Table2
        class="size-3 shrink-0 transition-colors group-hover:text-primary"
        aria-hidden="true"
      />
      <span lang="en" class="min-w-0 font-mono font-medium break-all text-foreground">
        {chip.label}
      </span>
      {#if chip.matchCount > 1}
        <span
          lang="en"
          class="shrink-0 rounded-sm bg-surface-subtle px-1 py-px font-mono text-[10px]"
        >
          ×{chip.matchCount}
        </span>
      {/if}
    {:else}
      <MessagesSquare
        class="size-3 shrink-0 transition-colors group-hover:text-primary"
        aria-hidden="true"
      />
      {#if chip.speaker !== null}
        <span
          class="inline-flex min-w-0 flex-wrap items-center gap-x-1 gap-y-0.5"
          title={chip.speakerTooltip}
        >
          {#if chip.speaker.rolePrefix !== null}
            <span lang={p.primaryLang} class="break-words">{chip.speaker.rolePrefix}</span>
            <span class="shrink-0" aria-hidden="true">→</span>
          {/if}
          <span lang={p.primaryLang} class="font-medium break-words text-foreground">
            {chip.speaker.displayName}
          </span>
          {#if chip.speaker.title !== null}
            <span
              lang={p.primaryLang}
              class="rounded-sm bg-surface-subtle px-1.5 py-px text-[11px] break-words"
            >
              {chip.speaker.title}
            </span>
          {/if}
        </span>
        <span class="shrink-0 text-border" aria-hidden="true">|</span>
      {/if}
      <span lang={chip.containerIsUiLabel ? undefined : p.primaryLang} class="min-w-0 break-words">
        {chip.container}
      </span>
    {/if}
    <ArrowUpRight
      class="size-3 shrink-0 text-muted-foreground/70 transition-colors group-hover:text-primary"
      aria-hidden="true"
    />
  </AppLink>
{/snippet}

<li class={cn("ui-panel-subtle flex flex-col gap-1.5 px-3 py-2", p.deferred && "deferred-row")}>
  <div class="flex flex-wrap items-center justify-between gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <code lang="en" class="font-mono text-xs font-semibold break-all text-foreground">
        {p.keyItem.text_key}
      </code>
      <CopyButton
        copied={p.copiedId === keyCopyId}
        onclick={() => p.onCopy(keyCopyId, p.keyItem.text_key)}
        label={r.copyKey}
        copiedLabel={r.copiedKey}
      />
      {#if shouldShowKeyVersionSpan(p.keyItem, p.valueFirstSeen, p.channel)}
        <span
          class="ui-meta"
          title={i18n.fmt(r.keySpanTooltip, { version: p.keyItem.pair_first_seen })}
        >
          {i18n.fmt(r.keySpan, { spans: p.keyItem.version_spans })}
        </span>
      {/if}
    </div>
    <button
      type="button"
      data-size="xs"
      onclick={() => p.onOpenHistory(p.keyItem.text_key)}
      class="ui-btn"
    >
      <Clock class="size-3" aria-hidden="true" /><span>{r.historyButton}</span>
    </button>
  </div>

  {#if p.altSecondary && secLoc !== null}
    <div
      class="flex flex-col gap-1.5 rounded-md border border-border-subtle bg-card px-2.5 py-1.5 text-xs leading-relaxed"
    >
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0 flex-1">
          <span
            class="mr-1.5 inline-flex items-center gap-1.5 font-mono font-medium text-muted-foreground"
          >
            <span>{i18n.fmt(r.altSecondaryLabel, { locale: secLoc })}</span>
            {@render changeBadge(p.altSecondary.change?.kind, "px-1.5 font-sans")}
          </span>
          {#if !showAltDiff}
            <span lang={secLang}>
              <AnnotatedText
                text={p.altSecondary.text}
                rubies={p.altSecondary.rubies}
                class="text-foreground"
              />
            </span>
          {/if}
        </div>
        <CopyButton
          copied={p.copiedId === altCopyId}
          onclick={() => p.onCopy(altCopyId, p.altSecondary!.text)}
          label={i18n.fmt(r.copyLocaleText, { locale: secLoc })}
          copiedLabel={r.copiedText}
          variant="ghost"
          class="rounded-sm"
        />
      </div>
      {#if showAltDiff}
        <DiffView
          blocks={altDiff}
          text={p.altSecondary.text}
          rubies={p.altSecondary.rubies}
          oldRubies={altMod?.old_rubies}
          oldHighlights={altMod?.old_text_highlights ?? []}
          lang={secLang}
          textSize="xs"
        />
      {/if}
    </div>
  {/if}

  {#if refChips.length > 0}
    <div class="flex flex-wrap items-center gap-1.5">
      {#each visibleChips as chip (chip.id)}{@render chipLink(chip)}{/each}
      {#if refChips.length > 3}
        <button
          type="button"
          aria-expanded={expandedRefs}
          onclick={() => (expandedRefs = !expandedRefs)}
          class="ui-chip rounded-md bg-card px-2 py-0.5 text-xs font-medium text-primary hover:bg-accent hover:text-accent-foreground"
        >
          {expandedRefs ? r.lessRefs : i18n.fmt(r.moreRefs, { count: refChips.length - 3 })}
        </button>
      {/if}
    </div>
  {/if}
</li>
