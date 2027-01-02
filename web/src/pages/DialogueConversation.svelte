<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy, tick, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.svelte";
  import LineActionPopover from "@/components/dialogue/LineActionPopover.svelte";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import SpeakerActionPopover from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VoiceRefsList, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsList.svelte";
  import {
    AppLink,
    breadcrumbs,
    localeSwitcher,
    type BreadcrumbItem,
    type HistoryTarget,
  } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { DialogueConversationPageProps } from "@/generated/types";
  import { isPoolCollectionId } from "@/lib/dialogue-filter.ts";
  import { scrollElementIntoViewAsync } from "@/lib/dialogue-script.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  const loadKeyHistoryDrawer = () => import("@/components/search/KeyHistoryDrawer.svelte");
  type KeyHistoryDrawerComp = Awaited<ReturnType<typeof loadKeyHistoryDrawer>>["default"];

  let p: DialogueConversationPageProps = $props();
  let showTechIds = $state(false);
  let secondaryLoading = $state(false);
  let highlightedLineKey = $state<string | null>(null);
  let historyTarget = $state<HistoryTarget | null>(null);
  let HistoryDrawerComp = $state.raw<KeyHistoryDrawerComp | null>(null);
  let historyLoading: Promise<void> | null = null;
  let speakerPop = $state<SpeakerActionPopover | null>(null);
  let linePop = $state<LineActionPopover | null>(null);
  let voicePop = $state<VoiceRefsList | null>(null);
  let lastVoiceScope: string | null = null;
  let lastLandKey: string | null = null;
  let destroyed = false;

  function openHistory(target: HistoryTarget): void {
    historyTarget = target;
    if (!HistoryDrawerComp && !historyLoading) {
      historyLoading = loadKeyHistoryDrawer()
        .then((m) => {
          if (!destroyed) HistoryDrawerComp = m.default;
        })
        .catch(() => {
          historyLoading = null;
        });
    }
  }

  const clip = new ClipboardCopy();
  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => p.voice_config ?? null,
    getVoiceAudio: () => p.voice_audio ?? {},
  });
  const voiceProps = $derived({
    voiceConfig: p.voice_config ?? null,
    voiceAudio: p.voice_audio ?? {},
    voicePlayer,
  });
  const voiceMenu: VoiceMenuController = {
    open: (tr, tgt, kb) => voicePop?.open(tr, tgt, kb),
    pinOpen: (tr, tgt, kb) => voicePop?.pinOpen(tr, tgt, kb),
    preview: (tr, tgt) => voicePop?.preview(tr, tgt),
    scheduleClose: (tr, rel) => voicePop?.scheduleClose(tr, rel),
    close: (rf) => voicePop?.close(rf),
  };
  onDestroy(() => ((destroyed = true), voicePlayer.dispose(), clip.dispose()));

  const d = $derived(p.data);
  const conv = $derived(d.conversation);
  const navBase = $derived({
    channel: p.channel,
    locale: p.locale,
    secondaryLocale: p.secondary_locale,
  });
  const priLang = $derived(localeToHtmlLang(p.locale));
  const secLang = $derived(p.secondary_locale ? localeToHtmlLang(p.secondary_locale) : "en");
  const counterpart = $derived<Locale>(p.locale === "CHS" ? "EN" : "CHS");
  const isPool = $derived(isPoolCollectionId(conv.collection_id));
  const firstNodeId = $derived(conv.lines?.[0]?.dialog_node_id ?? null);
  const subDesc = $derived(d.subquest_desc || d.subquest_step_desc);
  const secSubDesc = $derived(
    p.secondary_locale ? d.secondary?.subquest_desc || d.secondary?.subquest_step_desc : null,
  );
  const colTitle = $derived(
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
    const scope = `${p.channel}:${conv.conversation_key}:${p.locale}`;
    if (lastVoiceScope !== null && lastVoiceScope !== scope) {
      voicePlayer.stop();
      voicePop?.close(false);
    }
    lastVoiceScope = scope;
  });
  $effect(() => {
    const allowed: readonly Locale[] = p.secondary_locale
      ? [p.locale, p.secondary_locale]
      : [p.locale];
    void showTechIds;
    untrack(() => {
      voicePlayer.stopIfLocaleNot(allowed);
      voicePop?.close(false);
    });
  });
  const parentHref = $derived(
    dlgUrl.buildDialogueCollectionUrl(conv.collection_id, {
      ...navBase,
      ...(firstNodeId === null
        ? { conv: null, hash: null }
        : isPool
          ? { node: firstNodeId, hash: `node-${firstNodeId}` }
          : { conv: conv.conversation_key, hash: `node-${firstNodeId}` }),
    }),
  );
  const crumbItems = $derived.by<readonly BreadcrumbItem[]>(() => {
    const bt = i18n.t.dialogue.browse;
    const { tab, sub } = dlgUrl.getParentTabForCollection(conv.collection_id, d.collection_kind);
    const primChap =
      d.chapter_id != null
        ? buildChapterLabel(d.chapter_num, d.chapter_title) ||
          i18n.fmt(bt.untitledChapter, { id: d.chapter_id })
        : "";
    const secChap =
      d.chapter_id != null && p.secondary_locale && d.secondary
        ? buildChapterLabel(d.secondary.chapter_num, d.secondary.chapter_title)
        : "";
    const mid: BreadcrumbItem[] =
      d.chapter_id != null
        ? [
            {
              label: secChap ? `${primChap} / ${secChap}` : primChap,
              href: dlgUrl.buildDialogueChapterUrl(d.chapter_id, p.locale, p.channel),
              lang: !secChap && (d.chapter_title || d.chapter_num) ? priLang : undefined,
            },
          ]
        : d.activity_id != null
          ? [
              {
                label: d.activity_title || i18n.fmt(bt.untitledActivity, { id: d.activity_id }),
                href: dlgUrl.buildDialogueActivityUrl(d.activity_id, p.locale, p.channel),
                lang: d.activity_title ? priLang : undefined,
              },
            ]
          : [];
    return [
      {
        label: i18n.t.nav.dialogue,
        href: dlgUrl.buildDialogueIndexUrl({ channel: p.channel, locale: p.locale, tab, sub }),
      },
      ...mid,
      {
        label: colTitle,
        href: dlgUrl.buildDialogueCollectionUrl(conv.collection_id, navBase),
        lang: isPool ? undefined : priLang,
      },
    ];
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
  async function applyHash(): Promise<void> {
    if (destroyed || typeof window === "undefined") return;
    const raw = window.location.hash.replace(/^#/, "");
    const id = raw.startsWith("node-") ? Number.parseInt(raw.slice(5), 10) : Number.NaN;
    if (!Number.isNaN(id)) await jumpToNode(id);
  }
  const runLanding: Attachment = () => {
    if (conv.conversation_key === lastLandKey) return;
    lastLandKey = conv.conversation_key;
    void tick().then(applyHash);
  };
  function copyPermalink(convKey: string, nodeId: number): void {
    const rel = dlgUrl.buildDialogueConversationUrl(convKey, {
      ...navBase,
      hash: `node-${nodeId}`,
    });
    void clip.copy(
      `link:${convKey}:${nodeId}`,
      typeof window !== "undefined" ? new URL(rel, window.location.origin).toString() : rel,
    );
  }
  function nav(
    opts: { channel?: Channel; locale?: Locale; secondaryLocale?: Locale | null },
    preserve = true,
  ): void {
    const hash =
      preserve && typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    const isSecToggle = opts.secondaryLocale !== undefined && opts.locale === undefined;
    if (isSecToggle) secondaryLoading = true;
    router.get(
      dlgUrl.buildDialogueConversationUrl(conv.conversation_key, { ...navBase, ...opts, hash }),
      {},
      {
        ...(preserve ? { preserveState: true, preserveScroll: true } : {}),
        ...(isSecToggle ? { onFinish: () => (secondaryLoading = false) } : {}),
      },
    );
  }
</script>

<svelte:window onhashchange={() => void applyHash()} />
<svelte:head>
  <title>{colTitle} — {i18n.t.common.dialogueBrowser} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={p.channel}
  locale={p.locale}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={(next) => next !== p.channel && nav({ channel: next }, false)}
>
  <div {@attach runLanding} class="flex flex-col gap-5">
    <header class="ui-page-hdr">
      {@render breadcrumbs(crumbItems)}
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex flex-col gap-1.5">
          <div class="ui-row-sm">
            <span
              class={cn("ui-badge", d.quest_family && "font-mono")}
              data-tone="sec"
              data-size="md"
              lang={d.quest_family ? "en" : undefined}
            >
              {d.quest_family || dlgUrl.getCollectionKindLabel(d.collection_kind, i18n.t)}
            </span>
            <code lang="en" class="ui-meta">{conv.conversation_key}</code>
          </div>
          <h1 lang={isPool ? undefined : priLang} class="ui-h1">{colTitle}</h1>
          {#if p.secondary_locale && !isPool && d.secondary?.collection_title}
            <p lang={secLang} class="text-sm font-medium text-muted-foreground">
              {d.secondary.collection_title}
            </p>
          {/if}
          {#if subDesc}<p lang={priLang} class="text-xs text-muted-foreground">{subDesc}</p>{/if}
          {#if secSubDesc}
            <p lang={secLang} class="text-xs text-muted-foreground/85">
              {secSubDesc}
            </p>
          {/if}
        </div>
        <div class="ui-row">
          {@render localeSwitcher(
            p.locale,
            (loc) =>
              nav({
                locale: loc,
                secondaryLocale: p.secondary_locale ? (loc === "CHS" ? "EN" : "CHS") : null,
              }),
            p.supported_locales,
            {
              secondary: {
                active: p.secondary_locale !== null,
                onToggle: () => nav({ secondaryLocale: p.secondary_locale ? null : counterpart }),
                loading: secondaryLoading,
              },
            },
          )}
          <button
            type="button"
            aria-pressed={showTechIds}
            data-variant={showTechIds ? "accent" : undefined}
            onclick={() => (showTechIds = !showTechIds)}
            class={cn("ui-btn", !showTechIds && "text-muted-foreground hover:text-foreground")}
          >
            <Ic.Hash class="size-3.5" />{i18n.t.dialogue.reader.showTechIds}
          </button>
          <AppLink
            href={parentHref}
            class="ui-btn text-primary hover:border-primary/50 hover:bg-accent/40"
          >
            {isPool
              ? i18n.t.dialogue.reader.conversationViewInPoolWindow
              : i18n.t.dialogue.reader.conversationViewInCollection}
            <Ic.ArrowUpRight class="size-3.5" />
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
      onOpenHistory={openHistory}
      onOpenSpeakerMenu={(tr, tgt) => speakerPop?.open(tr, tgt)}
      onOpenLineMenu={(tr, tgt, kb) => linePop?.open(tr, tgt, kb)}
      {voiceMenu}
      {...voiceProps}
      onJumpToNode={(_k, nodeId) => void jumpToNode(nodeId)}
      onCopyPermalink={copyPermalink}
      onCopyLine={(id, text) => void clip.copy(id, text)}
      copiedId={clip.copiedId}
    />
  </div>
  {#if HistoryDrawerComp}
    <HistoryDrawerComp
      target={historyTarget}
      versions={p.versions}
      shortSha={p.bundle.short_sha}
      onClose={() => (historyTarget = null)}
    />
  {/if}
  <SpeakerActionPopover
    bind:this={speakerPop}
    spotlightHref={(speaker) =>
      dlgUrl.buildDialogueCollectionUrl(conv.collection_id, {
        ...navBase,
        speaker,
      })
    }
  />
  <LineActionPopover bind:this={linePop} copiedId={clip.copiedId} />
  <VoiceRefsList
    asPopover
    bind:this={voicePop}
    copiedId={clip.copiedId}
    onCopyPath={(id, val) => void clip.copy(id, val)}
    {...voiceProps}
  />
</AppShell>
