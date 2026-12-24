<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Hash from "@lucide/svelte/icons/hash";
  import { onDestroy, tick } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import SpeakerActionPopover, {
    type SpeakerMenuTarget,
  } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VoiceRefsPopover, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import { AppLink, LocaleSwitcher, SecondaryLocaleToggle } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import type { DialogueConversationPageProps } from "@/generated/types";
  import { scrollElementIntoViewAsync } from "@/lib/dialogue-script.ts";
  import {
    buildDialogueActivityUrl,
    buildDialogueChapterUrl,
    buildDialogueCollectionUrl,
    buildDialogueConversationUrl,
    buildDialogueIndexUrl,
    getCollectionDisplayTitle,
    getCollectionKindLabel,
    getParentTabForCollection,
  } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  let {
    bundle,
    supported_locales,
    versions,
    channel,
    locale,
    secondary_locale,
    data,
    voice_config = null,
    voice_audio = {},
  }: DialogueConversationPageProps = $props();

  let showTechIds = $state(false);
  let highlightedLineKey = $state<string | null>(null);
  let historyTarget = $state<HistoryTarget | null>(null);
  let copiedId = $state<string | null>(null);
  let speakerPopover = $state<SpeakerActionPopover | null>(null);
  let voicePopover = $state<VoiceRefsPopover | null>(null);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let lastVoiceScopeKey: string | null = null;
  let destroyed = false;

  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => voice_config,
    getVoiceAudio: () => voice_audio,
    getLocale: () => locale,
  });

  onDestroy(() => {
    destroyed = true;
    voicePlayer.dispose();
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const primaryLang = $derived(locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLang = $derived(secondary_locale === "CHS" ? "zh-Hans" : "en");
  const counterpartLocale = $derived<Locale>(locale === "CHS" ? "EN" : "CHS");
  const conv = $derived(data.conversation);
  $effect(() => {
    const scopeKey = `${channel}:${conv.conversation_key}`;
    if (lastVoiceScopeKey !== null && lastVoiceScopeKey !== scopeKey) {
      voicePlayer.stop();
    }
    lastVoiceScopeKey = scopeKey;
  });
  const firstNodeId = $derived(conv.lines?.[0]?.dialog_node_id ?? null);
  const isPool = $derived(
    data.collection_kind === "talk_type" ||
      data.collection_kind === "global_dialog" ||
      data.collection_kind === "reminder",
  );
  const collectionTitle = $derived(
    getCollectionDisplayTitle(
      {
        collection_id: conv.collection_id,
        kind: data.collection_kind,
        title: data.collection_title ?? "",
      },
      t,
    ),
  );
  const parentCollectionHref = $derived(
    isPool && firstNodeId !== null
      ? buildDialogueCollectionUrl(conv.collection_id, {
          channel,
          locale,
          secondaryLocale: secondary_locale,
          node: firstNodeId,
          hash: `node-${firstNodeId}`,
        })
      : buildDialogueCollectionUrl(conv.collection_id, {
          channel,
          locale,
          secondaryLocale: secondary_locale,
          conv: firstNodeId !== null ? conv.conversation_key : null,
          hash: firstNodeId !== null ? `node-${firstNodeId}` : null,
        }),
  );

  async function jumpToNode(nodeId: number): Promise<void> {
    if (typeof document === "undefined") {
      return;
    }
    const el = document.querySelector<HTMLElement>(`[data-node-id="${nodeId}"]`);
    if (el === null) {
      return;
    }
    highlightedLineKey = `${conv.conversation_key}#${nodeId}`;
    await scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    el.focus({ preventScroll: true });
  }

  const parentTab = $derived(getParentTabForCollection(conv.collection_id, data.collection_kind));

  async function applyHashLanding(): Promise<void> {
    if (destroyed || typeof window === "undefined") {
      return;
    }
    const rawHash = window.location.hash.replace(/^#/, "");
    if (rawHash.startsWith("node-")) {
      const parsed = Number.parseInt(rawHash.slice(5), 10);
      if (!Number.isNaN(parsed)) {
        await jumpToNode(parsed);
      }
    }
  }

  let lastLandedConvKey: string | null = null;
  const runInitialHashLanding: Attachment = () => {
    const key = conv.conversation_key;
    if (key === lastLandedConvKey) {
      return;
    }
    lastLandedConvKey = key;
    void tick().then(applyHashLanding);
  };

  async function copyText(id: string, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      if (destroyed) {
        return;
      }
      copiedId = id;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedId = null;
        copyTimer = null;
      }, 1800);
    } catch {
      return;
    }
  }

  function handleCopyPermalink(convKey: string, nodeId: number): void {
    const rel = buildDialogueConversationUrl(convKey, {
      channel,
      locale,
      secondaryLocale: secondary_locale,
      hash: `node-${nodeId}`,
    });
    const abs =
      typeof window !== "undefined" ? new URL(rel, window.location.origin).toString() : rel;
    void copyText(`link:${convKey}:${nodeId}`, abs);
  }

  function openSpeakerMenu(trigger: HTMLElement, target: SpeakerMenuTarget): void {
    speakerPopover?.open(trigger, target);
  }

  const voiceMenu: VoiceMenuController = {
    open: (trigger, target, isKeyboard) => voicePopover?.open(trigger, target, isKeyboard),
    preview: (trigger, target) => voicePopover?.preview(trigger, target),
    scheduleClose: (trigger, relatedTarget) => voicePopover?.scheduleClose(trigger, relatedTarget),
  };

  function navigateLocale(nextLocale: Locale, nextSecondary: Locale | null): void {
    const currentHash =
      typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    router.get(
      buildDialogueConversationUrl(conv.conversation_key, {
        channel,
        locale: nextLocale,
        secondaryLocale: nextSecondary,
        hash: currentHash,
      }),
      {},
      { preserveState: true, preserveScroll: true },
    );
  }

  function switchChannel(next: Channel): void {
    if (next === channel) {
      return;
    }
    router.get(
      buildDialogueConversationUrl(conv.conversation_key, {
        channel: next,
        locale,
        secondaryLocale: secondary_locale,
      }),
    );
  }
</script>

<svelte:window onhashchange={() => void applyHashLanding()} />

<svelte:head>
  <title>{collectionTitle} — {t.dialogue.pageTitle} — {t.siteName}</title>
</svelte:head>

<AppShell
  {bundle}
  {channel}
  {locale}
  activeNav="dialogue"
  requiresDialogue={true}
  onChannelSwitch={switchChannel}
>
  <div {@attach runInitialHashLanding} class="flex flex-col gap-5">
    <header class="flex flex-col gap-3 border-b border-border pb-4">
      <nav
        aria-label={t.dialogue.breadcrumbAriaLabel}
        class="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground"
      >
        <AppLink
          href={buildDialogueIndexUrl({
            channel,
            tab: parentTab.tab,
            sub: parentTab.sub,
            locale,
          })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {t.dialogue.chapterPage.breadcrumbRoot}
        </AppLink>
        {#if data.chapter_id !== null && data.chapter_id !== undefined}
          <ChevronRight class="size-3.5" aria-hidden="true" />
          <AppLink
            href={buildDialogueChapterUrl(data.chapter_id, locale, channel)}
            class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <span lang={data.chapter_title || data.chapter_num ? primaryLang : undefined}>
              {[data.chapter_num, data.chapter_title].filter(Boolean).join(" ") ||
                formatMessage(t.dialogue.browse.untitledChapter, { id: data.chapter_id })}
            </span>
            {#if secondary_locale !== null && data.secondary && (data.secondary.chapter_num || data.secondary.chapter_title)}
              <span class="mx-1 opacity-60" aria-hidden="true">/</span>
              <span lang={secondaryLang} class="opacity-85">
                {[data.secondary.chapter_num, data.secondary.chapter_title]
                  .filter(Boolean)
                  .join(" ")}
              </span>
            {/if}
          </AppLink>
        {:else if data.activity_id !== null && data.activity_id !== undefined}
          <ChevronRight class="size-3.5" aria-hidden="true" />
          <AppLink
            href={buildDialogueActivityUrl(data.activity_id, locale, channel)}
            class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <span lang={data.activity_title ? primaryLang : undefined}>
              {data.activity_title ||
                formatMessage(t.dialogue.browse.untitledActivity, { id: data.activity_id })}
            </span>
          </AppLink>
        {/if}
        <ChevronRight class="size-3.5" aria-hidden="true" />
        <AppLink
          href={buildDialogueCollectionUrl(conv.collection_id, {
            channel,
            locale,
            secondaryLocale: secondary_locale,
          })}
          class="hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <span lang={isPool ? undefined : primaryLang}>{collectionTitle}</span>
        </AppLink>
      </nav>

      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            {#if data.quest_family}
              <Badge variant="secondary" class="font-mono" lang="en">
                {data.quest_family}
              </Badge>
            {:else}
              <Badge variant="secondary">
                {getCollectionKindLabel(data.collection_kind, t)}
              </Badge>
            {/if}
            <code lang="en" class="font-mono text-xs text-muted-foreground">
              {conv.conversation_key}
            </code>
          </div>
          <h1 lang={isPool ? undefined : primaryLang} class="text-xl font-semibold tracking-tight">
            {collectionTitle}
          </h1>
          {#if secondary_locale !== null && !isPool && data.secondary?.collection_title}
            <p lang={secondaryLang} class="text-sm font-medium text-muted-foreground">
              {data.secondary.collection_title}
            </p>
          {/if}
          {#if data.subquest_desc || data.subquest_step_desc}
            <p lang={primaryLang} class="text-xs text-muted-foreground">
              {data.subquest_desc || data.subquest_step_desc}
            </p>
          {/if}
          {#if secondary_locale !== null && (data.secondary?.subquest_desc || data.secondary?.subquest_step_desc)}
            <p lang={secondaryLang} class="text-xs text-muted-foreground/85">
              {data.secondary.subquest_desc || data.secondary.subquest_step_desc}
            </p>
          {/if}
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher
            locales={supported_locales}
            value={locale}
            onSelect={(loc) => {
              const nextSec = secondary_locale !== null ? (loc === "CHS" ? "EN" : "CHS") : null;
              navigateLocale(loc, nextSec);
            }}
          />

          <SecondaryLocaleToggle
            {counterpartLocale}
            active={secondary_locale !== null}
            onclick={() =>
              navigateLocale(locale, secondary_locale === null ? counterpartLocale : null)}
          />

          <button
            type="button"
            aria-pressed={showTechIds}
            onclick={() => {
              showTechIds = !showTechIds;
            }}
            class={cn(
              "inline-flex h-8 items-center gap-1 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              showTechIds
                ? "border-primary/50 bg-accent text-accent-foreground"
                : "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <Hash class="size-3.5" aria-hidden="true" />
            <span>{t.dialogue.reader.showTechIds}</span>
          </button>

          <AppLink
            href={parentCollectionHref}
            class="inline-flex h-8 items-center gap-1 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-primary transition-colors hover:border-primary/50 hover:bg-accent/40 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <span>
              {isPool
                ? t.dialogue.reader.conversationViewInPoolWindow
                : t.dialogue.reader.conversationViewInCollection}
            </span>
            <ArrowUpRight class="size-3.5" aria-hidden="true" />
          </AppLink>
        </div>
      </div>
    </header>

    <PlayscriptConversation
      {channel}
      conversation={conv}
      {locale}
      secondaryLocale={secondary_locale}
      {showTechIds}
      {highlightedLineKey}
      onOpenHistory={(target) => {
        historyTarget = target;
      }}
      onOpenSpeakerMenu={openSpeakerMenu}
      {voiceMenu}
      voiceConfig={voice_config}
      voiceAudio={voice_audio}
      {voicePlayer}
      onJumpToNode={(_convKey, nodeId) => {
        void jumpToNode(nodeId);
      }}
      onCopyPermalink={handleCopyPermalink}
      onCopyLine={(id, text) => void copyText(id, text)}
      {copiedId}
    />
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    {versions}
    shortSha={bundle.short_sha}
    onClose={() => {
      historyTarget = null;
    }}
  />

  <SpeakerActionPopover bind:this={speakerPopover} />

  <VoiceRefsPopover
    bind:this={voicePopover}
    {copiedId}
    onCopyPath={(id, value) => void copyText(id, value)}
    voiceConfig={voice_config}
    voiceAudio={voice_audio}
    {voicePlayer}
  />
</AppShell>
