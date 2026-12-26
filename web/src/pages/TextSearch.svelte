<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import type { TextSearchPageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import {
    buildTextSearchUrl,
    channelHasDialogue,
    switchTextSearchChannel,
  } from "@/lib/search-url.ts";

  let p: TextSearchPageProps = $props();
  const s = $derived(p.state);
  const pageTitle = $derived(
    [
      s.mode === "fuzzy"
        ? s.q.trim().slice(0, 48)
        : s.mode === "key" && s.key.trim()
          ? `#${s.key.trim()}`
          : "",
      i18n.t.search.pageTitle,
      i18n.t.siteName,
    ]
      .filter(Boolean)
      .join(" — "),
  );
</script>

<svelte:head><title>{pageTitle}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={s.locale}
  activeNav="text"
  onChannelSwitch={(next) =>
    router.get(
      buildTextSearchUrl(
        switchTextSearchChannel(s, next, { versions: p.versions, bundle: p.bundle }),
        { changelogMode: false, hasChannelDialogue: channelHasDialogue(p.bundle, next) },
      ),
    )}
>
  <div class="flex flex-col gap-4">
    <div class="flex min-h-8.5 flex-wrap items-center justify-between gap-3">
      <h1 class="text-xl font-semibold tracking-tight">{i18n.t.search.pageTitle}</h1>
    </div>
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
      changelogMode={false}
    />
  </div>
</AppShell>
