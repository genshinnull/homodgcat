<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import AppShell from "@/components/AppShell.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { TextSearchPageProps } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as S from "@/lib/search-url.ts";

  const MODE_BTN =
    "ui-btn border-border hover:border-primary/50 hover:bg-accent hover:text-accent-foreground";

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
  const changelogHref = $derived(
    S.buildTextSearchUrl(
      {
        ...s,
        scope: "latest",
        as_of_version: null,
        last_seen_min: null,
        last_seen_max: null,
        changelog: "all",
        page: 1,
      },
      {
        changelogMode: true,
        hasChannelDialogue: S.channelHasDialogue(p.bundle, s.channel),
      },
    ),
  );
  const onChannelSwitch = (next: S.Channel) =>
    router.get(
      S.buildTextSearchUrl(
        S.switchTextSearchChannel(s, next, { versions: p.versions, bundle: p.bundle }),
        {
          changelogMode: false,
          hasChannelDialogue: S.channelHasDialogue(p.bundle, next),
        },
      ),
    );
</script>

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={s.channel}
  locale={s.locale}
  activeNav="text"
  {onChannelSwitch}
>
  <div class="ui-stack gap-2.5 sm:gap-4">
    <div class="ui-between sm:min-h-8.5">
      <h1 class="text-lg leading-tight font-semibold tracking-tight sm:text-xl">
        {i18n.t.search.pageTitle}
      </h1>
      <UI.AppLink href={changelogHref} prefetch data-variant="subtle" class={MODE_BTN}>
        <Ic.FileDiff class="size-3.5" />{i18n.t.search.searchInChangelog}
      </UI.AppLink>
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
