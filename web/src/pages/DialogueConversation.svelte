<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import Hash from "@lucide/svelte/icons/hash";
  import { onDestroy, tick } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import SpeakerActionPopover from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VoiceRefsPopover, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import {
    AppLink,
    BreadcrumbNav,
    LocaleSwitcher,
    SecondaryLocaleToggle,
    type BreadcrumbItem,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueConversationPageProps } from "@/generated/types";
  import { isPoolCollectionId } from "@/lib/dialogue-filter.ts";
  import { scrollElementIntoViewAsync } from "@/lib/dialogue-script.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  let p: DialogueConversationPageProps = $props();
  let showTechIds = $state(false);
  let highlightedLineKey = $state<string | null>(null);
  let historyTarget = $state<HistoryTarget | null>(null);
  let speakerPopover = $state<SpeakerActionPopover | null>(null);
  let voicePopover = $state<VoiceRefsPopover | null>(null);
  let lastVoiceScope: string | null = null;
  let lastLandedKey: string | null = null;
  let destroyed = false;

  const clipboard = new ClipboardCopy();
  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => p.voice_config ?? null,
    getVoiceAudio: () => p.voice_audio ?? {},
    getLocale: () => p.locale,
  });
  const voiceProps = $derived({
    voiceConfig: p.voice_config ?? null,
    voiceAudio: p.voice_audio ?? {},
    voicePlayer,
  });
  const voiceMenu: VoiceMenuController = {
    open: (tr, tgt, kb) => voicePopover?.open(tr, tgt, kb),
    preview: (tr, tgt) => voicePopover?.preview(tr, tgt),
    scheduleClose: (tr, rel) => voicePopover?.scheduleClose(tr, rel),
  };
  onDestroy(() => ((destroyed = true), voicePlayer.dispose(), clipboard.dispose()));

  const d = $derived(p.data);
  const conv = $derived(d.conversation);
  const navBase = $derived({
    channel: p.channel,
    locale: p.locale,
    secondaryLocale: p.secondary_locale,
  });
  const primaryLang = $derived(localeToHtmlLang(p.locale));
  const secondaryLang = $derived(p.secondary_locale ? localeToHtmlLang(p.secondary_locale) : "en");
  const counterpartLocale = $derived<Locale>(p.locale === "CHS" ? "EN" : "CHS");
  const isPool = $derived(isPoolCollectionId(conv.collection_id));
  const firstNodeId = $derived(conv.lines?.[0]?.dialog_node_id ?? null);
  const subDesc = $derived(d.subquest_desc || d.subquest_step_desc);
  const secSubDesc = $derived(
    p.secondary_locale ? d.secondary?.subquest_desc || d.secondary?.subquest_step_desc : null,
  );
  const collectionTitle = $derived(
    dlgUrl.getCollectionDisplayTitle(
      {
        collection_id: conv.collection_id,
        kind: d.collection_kind,
        title: d.collection_title ?? "",
      },
      i18n.t,
    ),
  );

  $effect(() => {
    const scope = `${p.channel}:${conv.conversation_key}`;
    if (lastVoiceScope !== null && lastVoiceScope !== scope) voicePlayer.stop();
    lastVoiceScope = scope;
  });

  const parentCollectionHref = $derived(
    dlgUrl.buildDialogueCollectionUrl(conv.collection_id, {
      ...navBase,
      ...(firstNodeId === null
        ? { conv: null, hash: null }
        : isPool
          ? { node: firstNodeId, hash: `node-${firstNodeId}` }
          : { conv: conv.conversation_key, hash: `node-${firstNodeId}` }),
    }),
  );

  const breadcrumbs = $derived.by<readonly BreadcrumbItem[]>(() => {
    const bt = i18n.t.dialogue.browse;
    const { tab, sub } = dlgUrl.getParentTabForCollection(conv.collection_id, d.collection_kind);
    const items: BreadcrumbItem[] = [
      {
        label: i18n.t.dialogue.chapterPage.breadcrumbRoot,
        href: dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab, sub }),
      },
    ];
    if (d.chapter_id != null) {
      const prim =
        buildChapterLabel(d.chapter_num, d.chapter_title) ||
        i18n.fmt(bt.untitledChapter, { id: d.chapter_id });
      const sec =
        p.secondary_locale && d.secondary
          ? buildChapterLabel(d.secondary.chapter_num, d.secondary.chapter_title)
          : "";
      items.push({
        label: sec ? `${prim} / ${sec}` : prim,
        href: dlgUrl.buildDialogueChapterUrl(d.chapter_id, p.locale, p.channel),
        lang: !sec && (d.chapter_title || d.chapter_num) ? primaryLang : undefined,
      });
    } else if (d.activity_id != null) {
      items.push({
        label: d.activity_title || i18n.fmt(bt.untitledActivity, { id: d.activity_id }),
        href: dlgUrl.buildDialogueActivityUrl(d.activity_id, p.locale, p.channel),
        lang: d.activity_title ? primaryLang : undefined,
      });
    }
    items.push({
      label: collectionTitle,
      href: dlgUrl.buildDialogueCollectionUrl(conv.collection_id, navBase),
      lang: isPool ? undefined : primaryLang,
    });
    return items;
  });

  async function jumpToNode(nodeId: number): Promise<void> {
    const el =
      typeof document !== "undefined"
        ? document.querySelector<HTMLElement>(`[data-node-id="${nodeId}"]`)
        : null;
    if (!el) return;
    highlightedLineKey = `${conv.conversation_key}#${nodeId}`;
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    el.focus({ preventScroll: true });
  }

  async function applyHashLanding(): Promise<void> {
    if (destroyed || typeof window === "undefined") return;
    const raw = window.location.hash.replace(/^#/, "");
    const parsed = raw.startsWith("node-") ? Number.parseInt(raw.slice(5), 10) : Number.NaN;
    if (!Number.isNaN(parsed)) await jumpToNode(parsed);
  }

  const runInitialHashLanding: Attachment = () => {
    if (conv.conversation_key === lastLandedKey) return;
    lastLandedKey = conv.conversation_key;
    void tick().then(applyHashLanding);
  };

  function handleCopyPermalink(convKey: string, nodeId: number): void {
    const rel = dlgUrl.buildDialogueConversationUrl(convKey, {
      ...navBase,
      hash: `node-${nodeId}`,
    });
    void clipboard.copy(
      `link:${convKey}:${nodeId}`,
      typeof window !== "undefined" ? new URL(rel, window.location.origin).toString() : rel,
    );
  }

  function navigate(
    opts: { channel?: Channel; locale?: Locale; secondaryLocale?: Locale | null },
    preserve = true,
  ): void {
    const hash =
      preserve && typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    router.get(
      dlgUrl.buildDialogueConversationUrl(conv.conversation_key, { ...navBase, ...opts, hash }),
      {},
      preserve ? { preserveState: true, preserveScroll: true } : {},
    );
  }
</script>

<svelte:window onhashchange={() => void applyHashLanding()} />
<svelte:head>
  <title>{collectionTitle} — {i18n.t.dialogue.pageTitle} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => {
    if (next !== p.channel) navigate({ channel: next }, false);
  }}
>
  <div {@attach runInitialHashLanding} class="flex flex-col gap-5">
    <header class="flex flex-col gap-3 border-b border-border pb-4">
      <BreadcrumbNav items={breadcrumbs} />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Badge
              variant="secondary"
              class={d.quest_family ? "font-mono" : undefined}
              lang={d.quest_family ? "en" : undefined}
            >
              {d.quest_family || dlgUrl.getCollectionKindLabel(d.collection_kind, i18n.t)}
            </Badge>
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              {conv.conversation_key}
            </code>
          </div>
          <h1 lang={isPool ? undefined : primaryLang} class="text-xl font-semibold tracking-tight">
            {collectionTitle}
          </h1>
          {#if p.secondary_locale && !isPool && d.secondary?.collection_title}
            <p lang={secondaryLang} class="text-sm font-medium text-muted-foreground">
              {d.secondary.collection_title}
            </p>
          {/if}
          {#if subDesc}
            <p lang={primaryLang} class="text-xs text-muted-foreground">{subDesc}</p>
          {/if}
          {#if secSubDesc}
            <p lang={secondaryLang} class="text-xs text-muted-foreground/85">{secSubDesc}</p>
          {/if}
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher
            locales={p.supported_locales}
            value={p.locale}
            onSelect={(loc) =>
              navigate({
                locale: loc,
                secondaryLocale: p.secondary_locale ? (loc === "CHS" ? "EN" : "CHS") : null,
              })}
          />
          <SecondaryLocaleToggle
            {counterpartLocale}
            active={p.secondary_locale !== null}
            onclick={() =>
              navigate({ secondaryLocale: p.secondary_locale ? null : counterpartLocale })}
          />
          <button
            type="button"
            aria-pressed={showTechIds}
            onclick={() => (showTechIds = !showTechIds)}
            class={cn(
              "archival-action h-8 rounded-lg",
              showTechIds
                ? "border-primary/50 bg-accent text-accent-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Hash class="size-3.5" aria-hidden="true" />
            <span>{i18n.t.dialogue.reader.showTechIds}</span>
          </button>
          <AppLink
            href={parentCollectionHref}
            class="archival-action h-8 rounded-lg text-primary hover:bg-accent/40"
          >
            <span>
              {isPool
                ? i18n.t.dialogue.reader.conversationViewInPoolWindow
                : i18n.t.dialogue.reader.conversationViewInCollection}
            </span>
            <ArrowUpRight class="size-3.5" aria-hidden="true" />
          </AppLink>
        </div>
      </div>
    </header>

    <PlayscriptConversation
      channel={p.channel}
      conversation={conv}
      locale={p.locale}
      secondaryLocale={p.secondary_locale}
      {showTechIds}
      {highlightedLineKey}
      onOpenHistory={(target) => (historyTarget = target)}
      onOpenSpeakerMenu={(tr, tgt) => speakerPopover?.open(tr, tgt)}
      {voiceMenu}
      {...voiceProps}
      onJumpToNode={(_k, nodeId) => void jumpToNode(nodeId)}
      onCopyPermalink={handleCopyPermalink}
      onCopyLine={(id, text) => void clipboard.copy(id, text)}
      copiedId={clipboard.copiedId}
    />
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    versions={p.versions}
    shortSha={p.bundle.short_sha}
    onClose={() => (historyTarget = null)}
  />
  <SpeakerActionPopover bind:this={speakerPopover} />
  <VoiceRefsPopover
    bind:this={voicePopover}
    copiedId={clipboard.copiedId}
    onCopyPath={(id, value) => void clipboard.copy(id, value)}
    {...voiceProps}
  />
</AppShell>
