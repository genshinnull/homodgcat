<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Search from "@lucide/svelte/icons/search";
  import Table2 from "@lucide/svelte/icons/table-2";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueChangelogView from "@/components/dialogue/DialogueChangelogView.svelte";
  import ExcelChangelogView from "@/components/excel/ExcelChangelogView.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import { AppLink, EmptyState, StatusBadge } from "@/components/shared";
  import type { ChangelogPageProps } from "@/generated/types";
  import { buildDialogueChangelogUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as searchUrl from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  let p: ChangelogPageProps = $props();
  const s = $derived(p.state);
  const ps = $derived(p.patch_summary);
  const cl = $derived(i18n.t.changelog);
  const displayLocale = $derived<searchUrl.Locale>(
    p.active_tab === "text"
      ? s.locale
      : p.active_tab === "excel" && p.excel_state
        ? p.excel_state.locale
        : p.active_tab === "dialogue" && p.dialogue_state
          ? p.dialogue_state.locale
          : i18n.lang === "zh-Hans"
            ? "CHS"
            : "EN",
  );
  const pick = <T>(en: T, chs: T): T => (displayLocale === "EN" ? en : chs);
  const navCl = (path: string, ch: searchUrl.Channel) =>
    searchUrl.buildChannelNavUrl(path, ch, displayLocale, {
      allowBetaDialogue: p.bundle.has_beta_dialogue,
    });
  const fromVer = $derived(
    {
      excel: ps.excel_from_version,
      dialogue: ps.dialogue_from_version,
      text: ps.text_from_version,
    }[p.active_tab] ?? ps.from_version,
  );
  const windowPill = $derived(
    fromVer && ps.to_version
      ? i18n.fmt(cl.windowLabel, {
          channel: i18n.t.channels[ps.channel],
          from: fromVer,
          to: ps.to_version,
        })
      : null,
  );
  const tabs = $derived.by(() => {
    const ch = s.channel;
    const hasDial = searchUrl.channelHasDialogue(p.bundle, ch);
    const dialCh: searchUrl.Channel = hasDial
      ? ch
      : ch === "REL" && p.bundle.has_beta_dialogue
        ? "BETA"
        : "REL";
    return [
      [
        "excel",
        i18n.t.nav.excel,
        Table2,
        navCl("/changelog/excel", ch),
        pick(ps.excel_added_en + ps.excel_modified_en, ps.excel_added_chs + ps.excel_modified_chs),
      ],
      [
        "text",
        i18n.t.nav.text,
        Search,
        searchUrl.buildTextSearchUrl(
          p.active_tab === "text"
            ? s
            : searchUrl.createDefaultSearchState({
                channel: ch,
                locale: displayLocale,
                changelog: "all",
              }),
          { changelogMode: true, hasChannelDialogue: hasDial },
        ),
        pick(ps.text_added_en + ps.text_modified_en, ps.text_added_chs + ps.text_modified_chs),
      ],
      [
        "dialogue",
        i18n.t.nav.dialogue,
        MessagesSquare,
        navCl("/changelog/dialogue", dialCh),
        pick(ps.dialogue_collections_en, ps.dialogue_collections_chs) ?? ps.dialogue_collections,
      ],
    ] as const;
  });

  const pageTitle = $derived(
    p.active_tab === "excel"
      ? `${cl.excelPreviewTitle} — ${i18n.t.siteName}`
      : p.active_tab === "dialogue"
        ? `${cl.dialoguePreviewTitle} — ${i18n.t.siteName}`
        : `${s.mode === "fuzzy" && s.q.trim() ? `${s.q.trim().slice(0, 48)} — ` : ""}${cl.heading} — ${i18n.t.siteName}`,
  );

  function handleChannelSwitch(next: searchUrl.Channel): void {
    router.get(
      p.active_tab === "text"
        ? searchUrl.buildTextSearchUrl(
            searchUrl.switchTextSearchChannel(s, next, { versions: p.versions, bundle: p.bundle }),
            {
              changelogMode: true,
              hasChannelDialogue: searchUrl.channelHasDialogue(p.bundle, next),
            },
          )
        : p.active_tab === "excel"
          ? navCl("/changelog/excel", next)
          : p.dialogue_state
            ? buildDialogueChangelogUrl({
                ...p.dialogue_state,
                channel: next,
                view:
                  next === "REL" && p.dialogue_state.view === "redacted_voice"
                    ? "collections"
                    : p.dialogue_state.view,
              })
            : navCl("/changelog/dialogue", next),
    );
  }
</script>

<svelte:head><title>{pageTitle}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={displayLocale}
  activeNav="changelog"
  requiresDialogue={p.active_tab === "dialogue"}
  onChannelSwitch={handleChannelSwitch}
>
  <div class="flex flex-col gap-4">
    <div class="flex flex-col gap-3 border-b border-border">
      <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
        <h1 class="text-xl font-semibold tracking-tight">{cl.heading}</h1>
        {#if windowPill}
          <StatusBadge
            tone={ps.channel === "BETA" ? "beta" : "neutral"}
            mono={i18n.lang === "en"}
            class={cn(
              "px-2.5 py-0.5 text-xs",
              ps.channel !== "BETA" && "border-border bg-secondary text-secondary-foreground",
            )}
          >
            {windowPill}
          </StatusBadge>
        {/if}
      </div>
      <nav aria-label={cl.subNavAriaLabel} class="-mb-px flex items-center gap-1 overflow-x-auto">
        {#each tabs as [id, label, Icon, href, count] (id)}
          <AppLink
            {href}
            prefetch
            aria-current={p.active_tab === id ? "page" : undefined}
            class={cn(
              "inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm transition-colors focus-visible:rounded-sm",
              p.active_tab === id
                ? "border-primary font-semibold text-foreground"
                : "border-transparent font-medium text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon class="size-4" aria-hidden="true" />
            <span>{label}</span>
            {#if count !== null}
              <span
                class="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-xs text-muted-foreground"
              >
                {i18n.num(count)}
              </span>
            {:else}
              <span
                class="rounded-full border border-disabled-pill-border bg-disabled-pill px-2 py-0.5 text-xs font-medium text-disabled-pill-foreground"
              >
                {cl.dialogueTabUnavailable}
              </span>
            {/if}
          </AppLink>
        {/each}
      </nav>
    </div>

    {#if p.active_tab === "text"}
      <TextSearchWorkspace
        bundle={p.bundle}
        versions={p.versions}
        state={s}
        response={p.response}
        error={p.error}
        activeContainerLabel={p.active_container_label}
        maxExactTerms={p.max_exact_terms}
        maxQueryChars={p.max_query_chars}
        maxSearchOffset={p.max_search_offset}
        maxDocKeysOffset={p.max_doc_keys_offset}
        changelogMode
      />
    {:else if p.active_tab === "excel" && p.excel_state && p.excel_changelog}
      <ExcelChangelogView
        supportedLocales={p.supported_locales}
        state={p.excel_state}
        changelog={p.excel_changelog}
      />
    {:else if p.active_tab === "dialogue" && p.dialogue_state && p.dialogue_changelog}
      <DialogueChangelogView
        shortSha={p.bundle.short_sha}
        supportedLocales={p.supported_locales}
        state={p.dialogue_state}
        changelog={p.dialogue_changelog}
        addedSpeakers={p.dialogue_added_speakers ?? []}
        redactedVoiceCues={p.dialogue_redacted_voice_cues ?? []}
        hasRedactedVoiceCues={Boolean(p.dialogue_has_redacted_voice_cues)}
        questTags={p.dialogue_quest_tags ?? []}
      />
    {:else}
      {const isExcel = $derived(p.active_tab === "excel")}
      {const EmptyIcon = $derived(isExcel ? Table2 : MessagesSquare)}
      <EmptyState
        title={isExcel ? cl.excelPreviewTitle : cl.dialoguePreviewTitle}
        message={isExcel
          ? i18n.fmt(i18n.t.excel.changelog.emptyNoEntries, { locale: displayLocale })
          : i18n.fmt(cl.dialogueUnavailableNote, { channel: i18n.t.channels[s.channel] })}
      >
        <EmptyIcon class="order-first size-5 text-muted-foreground" aria-hidden="true" />
      </EmptyState>
    {/if}
  </div>
</AppShell>
