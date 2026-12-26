<script lang="ts">
  import Info from "@lucide/svelte/icons/info";
  import Plus from "@lucide/svelte/icons/plus";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import Trash from "@lucide/svelte/icons/trash";
  import X from "@lucide/svelte/icons/x";

  import { ErrorAlert, SegmentedToggle, StatusBadge } from "@/components/shared";
  import { isImeKey } from "@/components/shared/combobox.svelte.ts";
  import {
    countBuilderTerms,
    createEmptyExactBuilderState,
    createGroupId,
    validateExactBuilder,
    type ExactBuilderState,
    type ExactOuterOp,
  } from "@/lib/exact-query.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    builder: ExactBuilderState;
    locale: Locale;
    caseSensitive: boolean;
    maxTerms: number;
    maxChars: number;
    onchange: (next: ExactBuilderState) => void;
    onCaseSensitiveChange: (next: boolean) => void;
    onSubmit: () => void;
  }

  let p: Props = $props();
  let composing = false;

  const e = $derived(i18n.t.search.exact);
  const joinLabel = $derived(p.builder.outerOp === "and" ? e.joinOr : e.joinAnd);
  const termPh = $derived(i18n.fmt(e.termPlaceholder, { locale: p.locale }));
  const excludePh = $derived(i18n.fmt(e.excludePlaceholder, { locale: p.locale }));
  const termCount = $derived(countBuilderTerms(p.builder));
  const validationError = $derived.by(() => {
    const code = validateExactBuilder(p.builder, p.locale, p.caseSensitive, p.maxTerms, p.maxChars);
    if (code === null) return null;
    if (code === "too_many_terms") return i18n.fmt(e.errors.too_many_terms, { max: p.maxTerms });
    if (code === "term_too_long") return i18n.fmt(e.errors.term_too_long, { max: p.maxChars });
    return e.errors[code];
  });
  const outerOptions = $derived([
    { value: "and" as const, label: e.outerAnd },
    { value: "or" as const, label: e.outerOr },
  ]);

  const patchGroups = (fn: (gs: ExactBuilderState["groups"]) => ExactBuilderState["groups"]) =>
    p.onchange({ ...p.builder, groups: fn(p.builder.groups) });
  const patchExclude = (fn: (ts: readonly string[]) => readonly string[]) =>
    p.onchange({ ...p.builder, exclude: [...fn(p.builder.exclude)] });
  const mapGroup = (id: string, fn: (ts: readonly string[]) => readonly string[]) =>
    patchGroups((gs) => gs.map((g) => (g.id === id ? { ...g, terms: [...fn(g.terms)] } : g)));

  function handleKeydown(ev: KeyboardEvent): void {
    if (ev.key === "Enter" && !isImeKey(composing, ev)) {
      ev.preventDefault();
      p.onSubmit();
    }
  }
</script>

{#snippet termRow(
  badge: string,
  badgeCls: string,
  terms: readonly string[],
  placeholder: string,
  joiner: string | null,
  addOp: string,
  minKeep: number,
  onPatch: (fn: (ts: readonly string[]) => readonly string[]) => void,
  onRemoveGroup?: () => void,
)}
  <div class="flex flex-wrap items-center gap-2 p-2.5">
    <span
      class={cn(
        "inline-flex shrink-0 items-center rounded-sm px-2 py-0.5 font-mono text-xs font-semibold",
        badgeCls,
      )}
    >
      {badge}
    </span>
    <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
      {#each terms as term, idx (idx)}
        {#if joiner && idx > 0}<span class="ui-meta font-medium select-none">{joiner}</span>{/if}
        <div class="inline-flex min-w-0 items-center gap-1">
          <input
            type="text"
            value={term}
            {placeholder}
            aria-label={placeholder}
            oninput={(ev) =>
              onPatch((ts) => ts.map((t, i) => (i === idx ? ev.currentTarget.value : t)))}
            oncompositionstart={() => (composing = true)}
            oncompositionend={(ev) => {
              composing = false;
              onPatch((ts) => ts.map((t, i) => (i === idx ? ev.currentTarget.value : t)));
            }}
            onblur={() => (composing = false)}
            onkeydown={handleKeydown}
            class="ui-input w-44 max-w-full rounded-md sm:w-52"
          />
          {#if terms.length > minKeep}
            <button
              type="button"
              aria-label={e.removeTerm}
              title={e.removeTerm}
              onclick={() =>
                onPatch((ts) => (ts.length > minKeep ? ts.filter((_, i) => i !== idx) : ts))}
              data-size="md"
              data-variant="ghost"
              class="ui-icon-btn"
            >
              <X class="size-3.5" aria-hidden="true" />
            </button>
          {/if}
        </div>
      {/each}
      <button
        type="button"
        onclick={() => onPatch((ts) => [...ts, ""])}
        data-size="sm"
        class="ui-btn font-mono"
      >
        <Plus class="size-3" aria-hidden="true" /><span>{i18n.fmt(e.addTerm, { op: addOp })}</span>
      </button>
    </div>
    {#if onRemoveGroup}
      <button
        type="button"
        aria-label={e.removeGroup}
        title={e.removeGroup}
        onclick={onRemoveGroup}
        data-size="md"
        data-variant="ghost"
        class="ui-icon-btn hover:bg-destructive/10 hover:text-destructive"
      >
        <Trash class="size-3.5" aria-hidden="true" />
      </button>
    {/if}
  </div>
{/snippet}

{#if p.builder.unsupportedCustomExpr !== null}
  <div
    class="ui-panel-subtle flex flex-wrap items-center justify-between gap-3 border-border p-3 text-xs"
  >
    <div class="flex min-w-0 items-start gap-2">
      <Info class="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
      <p class="leading-relaxed text-foreground">{e.customExprBanner}</p>
    </div>
    <button
      type="button"
      data-size="sm"
      onclick={() => p.onchange(createEmptyExactBuilderState())}
      class="ui-btn"
    >
      <RotateCcw class="size-3.5" aria-hidden="true" /><span>{e.resetBuilder}</span>
    </button>
  </div>
{:else}
  <div class="flex flex-col gap-2.5">
    {#if p.builder.groups.length >= 2 || p.builder.outerOp === "or"}
      <SegmentedToggle
        options={outerOptions}
        value={p.builder.outerOp}
        onSelect={(outerOp: ExactOuterOp) => p.onchange({ ...p.builder, outerOp })}
        ariaLabel={e.matchBadge}
        size="md"
        class="w-fit"
      />
    {/if}

    <div class="ui-panel-subtle divide-y divide-border-subtle border-border">
      {#each p.builder.groups as group (group.id)}
        {@render termRow(
          e.matchBadge,
          "bg-accent text-accent-foreground",
          group.terms,
          termPh,
          joinLabel,
          joinLabel,
          1,
          (fn) => mapGroup(group.id, fn),
          p.builder.groups.length > 1
            ? () => patchGroups((gs) => gs.filter((g) => g.id !== group.id))
            : undefined,
        )}
      {/each}
      {#if p.builder.exclude.length > 0}
        {@render termRow(
          e.notBadge,
          "border border-diff-del-border bg-diff-del text-diff-del-foreground",
          p.builder.exclude,
          excludePh,
          null,
          e.notBadge,
          0,
          patchExclude,
        )}
      {/if}
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-size="sm"
          onclick={() => patchGroups((gs) => [...gs, { id: createGroupId(), terms: [""] }])}
          class="ui-btn px-2.5"
        >
          <Plus class="size-3.5" aria-hidden="true" /><span>{e.addGroup}</span>
        </button>
        {#if p.builder.exclude.length === 0}
          <button
            type="button"
            data-size="sm"
            onclick={() => patchExclude((ts) => [...ts, ""])}
            class="ui-btn px-2.5"
          >
            <Plus class="size-3.5" aria-hidden="true" /><span>{e.addExclude}</span>
          </button>
        {/if}
        <label
          class={cn(
            "inline-flex items-center gap-1.5 select-none",
            p.locale === "CHS"
              ? "cursor-not-allowed text-muted-foreground"
              : "cursor-pointer text-foreground",
          )}
        >
          <input
            type="checkbox"
            checked={p.caseSensitive && p.locale === "EN"}
            disabled={p.locale === "CHS"}
            onchange={(ev) => p.onCaseSensitiveChange(ev.currentTarget.checked)}
            class="size-3.5 rounded-xs border border-input accent-primary disabled:cursor-not-allowed"
          />
          <span>{e.caseSensitive}</span>
        </label>
      </div>
      <StatusBadge tone={termCount > p.maxTerms ? "del" : "neutral"} mono class="py-0.5 text-xs">
        {i18n.fmt(e.termCount, { count: termCount, max: p.maxTerms })}
      </StatusBadge>
    </div>

    {#if validationError !== null}<ErrorAlert compact message={validationError} />{/if}
  </div>
{/if}
