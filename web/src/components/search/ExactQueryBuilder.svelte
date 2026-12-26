<script lang="ts">
  import Info from "@lucide/svelte/icons/info";
  import Plus from "@lucide/svelte/icons/plus";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import Trash from "@lucide/svelte/icons/trash";
  import X from "@lucide/svelte/icons/x";

  import { ErrorAlert, SegmentedToggle, StatusBadge } from "@/components/shared";
  import { Button } from "@/components/ui/button";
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

  let {
    builder,
    locale,
    caseSensitive,
    maxTerms,
    maxChars,
    onchange,
    onCaseSensitiveChange,
    onSubmit,
  }: Props = $props();

  let composing = false;
  const e = $derived(i18n.t.search.exact);
  const innerJoinLabel = $derived(builder.outerOp === "and" ? e.joinOr : e.joinAnd);
  const termPlaceholder = $derived(i18n.fmt(e.termPlaceholder, { locale }));
  const excludePlaceholder = $derived(i18n.fmt(e.excludePlaceholder, { locale }));
  const termCount = $derived(countBuilderTerms(builder));
  const validationMessage = $derived.by(() => {
    const code = validateExactBuilder(builder, locale, caseSensitive, maxTerms, maxChars);
    if (code === null) return null;
    return code === "too_many_terms"
      ? i18n.fmt(e.errors.too_many_terms, { max: maxTerms })
      : code === "term_too_long"
        ? i18n.fmt(e.errors.term_too_long, { max: maxChars })
        : e.errors[code];
  });
  const outerOptions = $derived([
    { value: "and" as const, label: e.outerAnd },
    { value: "or" as const, label: e.outerOr },
  ]);

  const patchGroups = (fn: (groups: ExactBuilderState["groups"]) => ExactBuilderState["groups"]) =>
    onchange({ ...builder, groups: fn(builder.groups) });
  const patchExclude = (fn: (terms: readonly string[]) => readonly string[]) =>
    onchange({ ...builder, exclude: [...fn(builder.exclude)] });
  const mapGroupTerms = (groupId: string, fn: (terms: readonly string[]) => readonly string[]) =>
    patchGroups((gs) => gs.map((g) => (g.id === groupId ? { ...g, terms: [...fn(g.terms)] } : g)));

  function handleTermKeydown(event: KeyboardEvent): void {
    if (event.key === "Enter" && !composing && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      onSubmit();
    }
  }
</script>

{#snippet termField(
  value: string,
  placeholder: string,
  canRemove: boolean,
  onUpdate: (next: string) => void,
  onRemove: () => void,
)}
  <div class="inline-flex min-w-0 items-center gap-1">
    <input
      type="text"
      {value}
      {placeholder}
      aria-label={placeholder}
      oninput={(ev) => onUpdate(ev.currentTarget.value)}
      oncompositionstart={() => (composing = true)}
      oncompositionend={(ev) => {
        composing = false;
        onUpdate(ev.currentTarget.value);
      }}
      onblur={() => (composing = false)}
      onkeydown={handleTermKeydown}
      class="h-8 w-44 max-w-full rounded-md border border-input bg-card px-2.5 text-base text-foreground outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 sm:w-52 md:text-sm md:placeholder:text-sm"
    />
    {#if canRemove}
      <button
        type="button"
        aria-label={e.removeTerm}
        title={e.removeTerm}
        onclick={onRemove}
        class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
      >
        <X class="size-3.5" aria-hidden="true" />
      </button>
    {/if}
  </div>
{/snippet}

{#snippet addTermBtn(op: string, onclick: () => void)}
  <button
    type="button"
    {onclick}
    class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 font-mono text-xs font-medium text-foreground transition-colors hover:bg-muted"
  >
    <Plus class="size-3" aria-hidden="true" /><span>{i18n.fmt(e.addTerm, { op })}</span>
  </button>
{/snippet}

{#if builder.unsupportedCustomExpr !== null}
  <div
    class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle p-3 text-xs text-muted-foreground"
  >
    <div class="flex min-w-0 items-start gap-2">
      <Info class="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
      <p class="leading-relaxed text-foreground">{e.customExprBanner}</p>
    </div>
    <Button
      type="button"
      variant="outline"
      size="sm"
      class="shrink-0"
      onclick={() => onchange(createEmptyExactBuilderState())}
    >
      <RotateCcw class="size-3.5" aria-hidden="true" />
      <span>{e.resetBuilder}</span>
    </Button>
  </div>
{:else}
  <div class="flex flex-col gap-2.5">
    {#if builder.groups.length >= 2 || builder.outerOp === "or"}
      <SegmentedToggle
        options={outerOptions}
        value={builder.outerOp}
        onSelect={(outerOp: ExactOuterOp) => onchange({ ...builder, outerOp })}
        ariaLabel={e.matchBadge}
        size="md"
        class="w-fit"
      />
    {/if}

    <div class="divide-y divide-border-subtle rounded-lg border border-border bg-surface-subtle">
      {#each builder.groups as group (group.id)}
        <div class="flex flex-wrap items-center gap-2 p-2.5">
          <span
            class="inline-flex shrink-0 items-center rounded-sm bg-accent px-2 py-0.5 font-mono text-xs font-semibold text-accent-foreground"
          >
            {e.matchBadge}
          </span>
          <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
            {#each group.terms as term, idx (idx)}
              {#if idx > 0}
                <span class="font-mono text-xs font-medium text-muted-foreground select-none">
                  {innerJoinLabel}
                </span>
              {/if}
              {@render termField(
                term,
                termPlaceholder,
                group.terms.length > 1,
                (val) => mapGroupTerms(group.id, (ts) => ts.map((t, i) => (i === idx ? val : t))),
                () =>
                  mapGroupTerms(group.id, (ts) =>
                    ts.length > 1 ? ts.filter((_, i) => i !== idx) : ts,
                  ),
              )}
            {/each}
            {@render addTermBtn(innerJoinLabel, () => mapGroupTerms(group.id, (ts) => [...ts, ""]))}
          </div>
          {#if builder.groups.length > 1}
            <button
              type="button"
              aria-label={e.removeGroup}
              title={e.removeGroup}
              onclick={() => patchGroups((gs) => gs.filter((g) => g.id !== group.id))}
              class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
            >
              <Trash class="size-3.5" aria-hidden="true" />
            </button>
          {/if}
        </div>
      {/each}

      {#if builder.exclude.length > 0}
        <div class="flex flex-wrap items-center gap-2 p-2.5">
          <span
            class="inline-flex shrink-0 items-center rounded-sm border border-diff-del-border bg-diff-del px-2 py-0.5 font-mono text-xs font-semibold text-diff-del-foreground"
          >
            {e.notBadge}
          </span>
          <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
            {#each builder.exclude as term, idx (idx)}
              {@render termField(
                term,
                excludePlaceholder,
                true,
                (val) => patchExclude((ts) => ts.map((t, i) => (i === idx ? val : t))),
                () => patchExclude((ts) => ts.filter((_, i) => i !== idx)),
              )}
            {/each}
            {@render addTermBtn(e.notBadge, () => patchExclude((ts) => [...ts, ""]))}
          </div>
        </div>
      {/if}
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex flex-wrap items-center gap-2">
        {#each [{ label: e.addGroup, onclick: () => patchGroups( (gs) => [...gs, { id: createGroupId(), terms: [""] }] ) }, ...(builder.exclude.length === 0 ? [{ label: e.addExclude, onclick: () => patchExclude( (ts) => [...ts, ""] ) }] : [])] as act (act.label)}
          <button
            type="button"
            onclick={act.onclick}
            class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-card px-2.5 font-medium text-foreground transition-colors hover:bg-muted"
          >
            <Plus class="size-3.5" aria-hidden="true" /><span>{act.label}</span>
          </button>
        {/each}
        <label
          class={cn(
            "inline-flex items-center gap-1.5 select-none",
            locale === "CHS"
              ? "cursor-not-allowed text-muted-foreground"
              : "cursor-pointer text-foreground",
          )}
        >
          <input
            type="checkbox"
            checked={caseSensitive && locale === "EN"}
            disabled={locale === "CHS"}
            onchange={(ev) => onCaseSensitiveChange(ev.currentTarget.checked)}
            class="size-3.5 rounded-xs border border-input accent-primary disabled:cursor-not-allowed"
          />
          <span>{e.caseSensitive}</span>
        </label>
      </div>
      <StatusBadge tone={termCount > maxTerms ? "del" : "neutral"} mono class="py-0.5 text-xs">
        {i18n.fmt(e.termCount, { count: termCount, max: maxTerms })}
      </StatusBadge>
    </div>

    {#if validationMessage !== null}
      <ErrorAlert compact message={validationMessage} />
    {/if}
  </div>
{/if}
