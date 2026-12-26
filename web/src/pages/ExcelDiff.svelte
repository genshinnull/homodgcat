<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import ExcelDiffView from "@/components/excel/ExcelDiffView.svelte";
  import ExcelPageLayout from "@/components/excel/ExcelPageLayout.svelte";
  import type { ExcelDiffPageProps } from "@/generated/types";
  import { buildExcelDiffUrl } from "@/lib/excel-url.ts";
  import type { Locale } from "@/lib/search-url.ts";

  let p: ExcelDiffPageProps = $props();
  const s = $derived(p.state);
  const flip = (l: Locale): Locale => (l === "CHS" ? "EN" : "CHS");
  const go = (patch: Parameters<typeof buildExcelDiffUrl>[1], keepFilters = true) =>
    router.get(
      buildExcelDiffUrl(p.filename, {
        channel: s.channel,
        locale: s.locale,
        secondaryLocale: s.secondary_locale,
        ...(keepFilters ? { kind: s.kind, field: s.field, q: s.q, limit: s.limit } : {}),
        ...patch,
      }),
    );
</script>

<ExcelPageLayout
  bundle={p.bundle}
  versions={p.versions}
  supportedLocales={p.supported_locales}
  filename={p.filename}
  channel={s.channel}
  locale={s.locale}
  secondaryLocale={s.secondary_locale}
  activeTab="diff"
  meta={p.file_meta}
  diffCounts={p.diff?.counts ?? null}
  onChannelSwitch={(channel) => go({ channel }, false)}
  onLocaleSwitch={(locale) =>
    go({ locale, secondaryLocale: s.secondary_locale ? flip(locale) : null, page: 1 })}
  onSecondaryToggle={() =>
    go({ secondaryLocale: s.secondary_locale ? null : flip(s.locale), page: s.page })}
>
  {#snippet children(openHistory)}
    <ExcelDiffView
      bundle={p.bundle}
      filename={p.filename}
      state={s}
      diff={p.diff}
      counterpartDiff={p.counterpart_diff}
      error={p.error}
      onOpenHistory={openHistory}
    />
  {/snippet}
</ExcelPageLayout>
