<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import type { TextSearchPageProps } from "@/generated/types";
  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    channelHasDialogue,
    switchTextSearchChannel,
    type Channel,
  } from "@/lib/search-url.ts";

  let {
    bundle,
    versions,
    state: queryState,
    response,
    error,
    active_container_label,
    max_exact_terms,
    max_query_chars,
    max_search_offset,
    max_doc_keys_offset,
  }: TextSearchPageProps = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const pageTitle = $derived.by(() => {
    if (queryState.mode === "fuzzy" && queryState.q.trim().length > 0) {
      return `${queryState.q.trim().slice(0, 48)} — ${t.search.pageTitle} — ${t.siteName}`;
    }
    if (queryState.mode === "key" && queryState.key.trim().length > 0) {
      return `#${queryState.key.trim()} — ${t.search.pageTitle} — ${t.siteName}`;
    }
    return `${t.search.pageTitle} — ${t.siteName}`;
  });

  function handleChannelSwitch(next: Channel): void {
    const nextState = switchTextSearchChannel(queryState, next, { versions, bundle });
    router.get(
      buildTextSearchUrl(nextState, {
        changelogMode: false,
        hasChannelDialogue: channelHasDialogue(bundle, next),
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
  locale={queryState.locale}
  activeNav="text"
  onChannelSwitch={handleChannelSwitch}
>
  <div class="flex flex-col gap-4">
    <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
      <h1 class="text-xl font-semibold tracking-tight">{t.search.pageTitle}</h1>
    </div>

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
      changelogMode={false}
    />
  </div>
</AppShell>
