<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueChangelogView from "@/components/dialogue/DialogueChangelogView.svelte";
  import ExcelChangelogView from "@/components/excel/ExcelChangelogView.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import { AppLink } from "@/components/shared";
  import type { ChangelogPageProps } from "@/generated/types";
  import { buildDialogueChangelogUrl } from "@/lib/dialogue-url.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildChannelNavUrl,
    buildTextSearchUrl,
    channelHasDialogue,
    createDefaultSearchState,
    switchTextSearchChannel,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let {
    bundle,
    supported_locales,
    versions,
    active_tab,
    patch_summary,
    state: queryState,
    response,
    error,
    active_container_label,
    max_exact_terms,
    max_query_chars,
    max_search_offset,
    max_doc_keys_offset,
    dialogue_state = null,
    dialogue_changelog = null,
    dialogue_added_speakers = [],
    dialogue_redacted_voice_cues = [],
    dialogue_has_redacted_voice_cues = false,
    dialogue_quest_tags = [],
    excel_state = null,
    excel_changelog = null,
  }: ChangelogPageProps = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  const displayLocale = $derived<Locale>(
    active_tab === "text"
      ? queryState.locale
      : active_tab === "excel" && excel_state !== null
        ? excel_state.locale
        : active_tab === "dialogue" && dialogue_state !== null
          ? dialogue_state.locale
          : uiLang === "zh-Hans"
            ? "CHS"
            : "EN",
  );

  const excelChsTotal = $derived(patch_summary.excel_added_chs + patch_summary.excel_modified_chs);
  const excelEnTotal = $derived(patch_summary.excel_added_en + patch_summary.excel_modified_en);
  const excelTabTotal = $derived(displayLocale === "EN" ? excelEnTotal : excelChsTotal);

  const textTabTotal = $derived(
    displayLocale === "EN"
      ? patch_summary.text_added_en + patch_summary.text_modified_en
      : patch_summary.text_added_chs + patch_summary.text_modified_chs,
  );

  const dialogueTabTotal = $derived<number | null>(
    displayLocale === "EN"
      ? (patch_summary.dialogue_collections_en ?? patch_summary.dialogue_collections)
      : (patch_summary.dialogue_collections_chs ?? patch_summary.dialogue_collections),
  );

  const activeFromVersion = $derived.by(() => {
    if (active_tab === "excel") {
      return patch_summary.excel_from_version ?? patch_summary.from_version;
    }
    if (active_tab === "dialogue") {
      return patch_summary.dialogue_from_version ?? patch_summary.from_version;
    }
    return patch_summary.text_from_version ?? patch_summary.from_version;
  });

  const windowPillText = $derived.by(() => {
    if (activeFromVersion === null || patch_summary.to_version === null) {
      return null;
    }
    return formatMessage(t.changelog.windowLabel, {
      channel: t.channels[patch_summary.channel],
      from: activeFromVersion,
      to: patch_summary.to_version,
    });
  });

  const excelTabUrl = $derived(
    buildChannelNavUrl("/changelog/excel", queryState.channel, displayLocale),
  );
  const textTabUrl = $derived(
    active_tab === "text"
      ? buildTextSearchUrl(queryState, {
          changelogMode: true,
          hasChannelDialogue: channelHasDialogue(bundle, queryState.channel),
        })
      : buildTextSearchUrl(
          createDefaultSearchState({
            channel: queryState.channel,
            locale: displayLocale,
            changelog: "all",
          }),
          {
            changelogMode: true,
            hasChannelDialogue: channelHasDialogue(bundle, queryState.channel),
          },
        ),
  );
  const dialogueTabChannel = $derived<Channel>(
    channelHasDialogue(bundle, queryState.channel)
      ? queryState.channel
      : queryState.channel === "REL" && bundle.has_beta_dialogue
        ? "BETA"
        : "REL",
  );
  const dialogueTabUrl = $derived(
    buildChannelNavUrl("/changelog/dialogue", dialogueTabChannel, displayLocale, {
      allowBetaDialogue: bundle.has_beta_dialogue,
    }),
  );

  const pageTitle = $derived.by(() => {
    if (active_tab === "excel") {
      return `${t.changelog.excelPreviewTitle} — ${t.siteName}`;
    }
    if (active_tab === "dialogue") {
      return `${t.changelog.dialoguePreviewTitle} — ${t.siteName}`;
    }
    if (queryState.mode === "fuzzy" && queryState.q.trim().length > 0) {
      return `${queryState.q.trim().slice(0, 48)} — ${t.changelog.heading} — ${t.siteName}`;
    }
    return `${t.changelog.heading} — ${t.siteName}`;
  });

  function handleChannelSwitch(next: Channel): void {
    if (active_tab === "text") {
      const nextState = switchTextSearchChannel(queryState, next, { versions, bundle });
      router.get(
        buildTextSearchUrl(nextState, {
          changelogMode: true,
          hasChannelDialogue: channelHasDialogue(bundle, next),
        }),
      );
      return;
    }
    if (active_tab === "excel") {
      router.get(buildChannelNavUrl("/changelog/excel", next, displayLocale));
      return;
    }
    if (dialogue_state !== null) {
      const nextView =
        next === "REL" && dialogue_state.view === "redacted_voice"
          ? "collections"
          : dialogue_state.view;
      router.get(buildDialogueChangelogUrl({ ...dialogue_state, channel: next, view: nextView }));
      return;
    }
    router.get(
      buildChannelNavUrl("/changelog/dialogue", next, displayLocale, {
        allowBetaDialogue: bundle.has_beta_dialogue,
      }),
    );
  }
</script>

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell
  {bundle}
  channel={queryState.channel}
  locale={displayLocale}
  activeNav="changelog"
  requiresDialogue={active_tab === "dialogue"}
  onChannelSwitch={handleChannelSwitch}
>
  <div class="flex flex-col gap-4">
    <div class="flex flex-col gap-3 border-b border-border">
      <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
        <h1 class="text-xl font-semibold tracking-tight">{t.changelog.heading}</h1>
        {#if windowPillText !== null}
          <span
            class={cn(
              "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium",
              uiLang === "en" ? "font-mono" : "tabular-nums",
              patch_summary.channel === "BETA"
                ? "border-beta-channel-border bg-beta-channel text-beta-channel-foreground"
                : "border-border bg-secondary text-secondary-foreground",
            )}
          >
            {windowPillText}
          </span>
        {/if}
      </div>

      <nav
        aria-label={t.changelog.subNavAriaLabel}
        class="-mb-px flex items-center gap-1 overflow-x-auto"
      >
        <AppLink
          href={excelTabUrl}
          prefetch
          aria-current={active_tab === "excel" ? "page" : undefined}
          class={cn(
            "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
            active_tab === "excel"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <Table2 class="size-4" aria-hidden="true" />
          <span>{t.nav.excel}</span>
          <span
            class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
          >
            {formatCount(excelTabTotal)}
          </span>
        </AppLink>

        <AppLink
          href={textTabUrl}
          prefetch
          aria-current={active_tab === "text" ? "page" : undefined}
          class={cn(
            "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
            active_tab === "text"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <Search class="size-4" aria-hidden="true" />
          <span>{t.nav.text}</span>
          <span
            class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
          >
            {formatCount(textTabTotal)}
          </span>
        </AppLink>

        <AppLink
          href={dialogueTabUrl}
          prefetch
          aria-current={active_tab === "dialogue" ? "page" : undefined}
          class={cn(
            "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
            active_tab === "dialogue"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <MessagesSquare class="size-4" aria-hidden="true" />
          <span>{t.nav.dialogue}</span>
          {#if dialogueTabTotal !== null}
            <span
              class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
            >
              {formatCount(dialogueTabTotal)}
            </span>
          {:else}
            <span
              class="rounded-full border border-disabled-pill-border bg-disabled-pill px-2 py-0.5 text-xs font-medium text-disabled-pill-foreground"
            >
              {t.changelog.dialogueTabUnavailable}
            </span>
          {/if}
        </AppLink>
      </nav>
    </div>

    {#if active_tab === "text"}
      <TextSearchWorkspace
        {bundle}
        {versions}
        state={queryState}
        {response}
        {error}
        activeContainerLabel={active_container_label}
        maxExactTerms={max_exact_terms}
        maxQueryChars={max_query_chars}
        maxSearchOffset={max_search_offset}
        maxDocKeysOffset={max_doc_keys_offset}
        changelogMode={true}
      />
    {:else if active_tab === "excel" && excel_state !== null && excel_changelog !== null}
      <ExcelChangelogView
        supportedLocales={supported_locales}
        state={excel_state}
        changelog={excel_changelog}
      />
    {:else if active_tab === "excel"}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
      >
        <Table2 class="size-5 text-muted-foreground" aria-hidden="true" />
        <h2 class="text-base font-semibold text-foreground">{t.changelog.excelPreviewTitle}</h2>
        <p class="max-w-md text-sm leading-relaxed text-muted-foreground">
          {formatMessage(t.excel.changelog.emptyNoEntries, { locale: displayLocale })}
        </p>
      </div>
    {:else if dialogue_state !== null && dialogue_changelog !== null}
      <DialogueChangelogView
        shortSha={bundle.short_sha}
        supportedLocales={supported_locales}
        state={dialogue_state}
        changelog={dialogue_changelog}
        addedSpeakers={dialogue_added_speakers ?? []}
        redactedVoiceCues={dialogue_redacted_voice_cues ?? []}
        hasRedactedVoiceCues={Boolean(dialogue_has_redacted_voice_cues)}
        questTags={dialogue_quest_tags ?? []}
      />
    {:else}
      <div
        class="flex flex-col items-center gap-2 rounded-xl border border-dashed border-border bg-card/50 px-6 py-10 text-center"
      >
        <MessagesSquare class="size-5 text-muted-foreground" aria-hidden="true" />
        <h2 class="text-base font-semibold text-foreground">{t.changelog.dialoguePreviewTitle}</h2>
        <p class="max-w-md text-sm leading-relaxed text-muted-foreground">
          {formatMessage(t.changelog.dialogueUnavailableNote, {
            channel: t.channels[queryState.channel],
          })}
        </p>
      </div>
    {/if}
  </div>
</AppShell>
