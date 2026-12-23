<script lang="ts">
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Info from "@lucide/svelte/icons/info";
  import Plus from "@lucide/svelte/icons/plus";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import Trash from "@lucide/svelte/icons/trash";
  import X from "@lucide/svelte/icons/x";

  import { Button } from "@/components/ui/button";
  import {
    countBuilderTerms,
    createEmptyExactBuilderState,
    createGroupId,
    validateExactBuilder,
    type ExactBuilderState,
    type ExactOuterOp,
  } from "@/lib/exact-query.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const innerJoinLabel = $derived(
    builder.outerOp === "and" ? t.search.exact.joinOr : t.search.exact.joinAnd,
  );
  const addTermLabel = $derived(formatMessage(t.search.exact.addTerm, { op: innerJoinLabel }));
  const addExcludeTermLabel = $derived(
    formatMessage(t.search.exact.addTerm, { op: t.search.exact.notBadge }),
  );
  const termPlaceholder = $derived(formatMessage(t.search.exact.termPlaceholder, { locale }));
  const excludePlaceholder = $derived(formatMessage(t.search.exact.excludePlaceholder, { locale }));
  const termCount = $derived(countBuilderTerms(builder));
  const validationCode = $derived(
    validateExactBuilder(builder, locale, caseSensitive, maxTerms, maxChars),
  );
  const validationMessage = $derived.by(() => {
    if (validationCode === null) {
      return null;
    }
    if (validationCode === "too_many_terms") {
      return formatMessage(t.search.exact.errors.too_many_terms, { max: maxTerms });
    }
    if (validationCode === "term_too_long") {
      return formatMessage(t.search.exact.errors.term_too_long, { max: maxChars });
    }
    return t.search.exact.errors[validationCode];
  });

  function setOuterOp(outerOp: ExactOuterOp): void {
    if (builder.outerOp !== outerOp) {
      onchange({ ...builder, outerOp });
    }
  }

  function updateGroupTerm(groupId: string, termIndex: number, value: string): void {
    onchange({
      ...builder,
      groups: builder.groups.map((group) =>
        group.id === groupId
          ? {
              ...group,
              terms: group.terms.map((existing, idx) => (idx === termIndex ? value : existing)),
            }
          : group,
      ),
    });
  }

  function addGroupTerm(groupId: string): void {
    onchange({
      ...builder,
      groups: builder.groups.map((group) =>
        group.id === groupId ? { ...group, terms: [...group.terms, ""] } : group,
      ),
    });
  }

  function removeGroupTerm(groupId: string, termIndex: number): void {
    onchange({
      ...builder,
      groups: builder.groups.map((group) =>
        group.id === groupId && group.terms.length > 1
          ? {
              ...group,
              terms: group.terms.filter((_, idx) => idx !== termIndex),
            }
          : group,
      ),
    });
  }

  function addGroup(): void {
    onchange({
      ...builder,
      groups: [...builder.groups, { id: createGroupId(), terms: [""] }],
    });
  }

  function removeGroup(groupId: string): void {
    if (builder.groups.length <= 1) {
      return;
    }
    onchange({
      ...builder,
      groups: builder.groups.filter((group) => group.id !== groupId),
    });
  }

  function updateExcludeTerm(termIndex: number, value: string): void {
    onchange({
      ...builder,
      exclude: builder.exclude.map((existing, idx) => (idx === termIndex ? value : existing)),
    });
  }

  function addExcludeTerm(): void {
    onchange({
      ...builder,
      exclude: [...builder.exclude, ""],
    });
  }

  function removeExcludeTerm(termIndex: number): void {
    onchange({
      ...builder,
      exclude: builder.exclude.filter((_, idx) => idx !== termIndex),
    });
  }

  function handleTermKeydown(event: KeyboardEvent): void {
    if (event.key === "Enter" && !composing && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      onSubmit();
    }
  }

  function handleCaseSensitiveInput(event: Event): void {
    const input = event.currentTarget;
    if (input instanceof HTMLInputElement) {
      onCaseSensitiveChange(input.checked);
    }
  }
</script>

{#if builder.unsupportedCustomExpr !== null}
  <div
    class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle p-3 text-xs text-muted-foreground"
  >
    <div class="flex min-w-0 items-start gap-2">
      <Info class="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
      <p class="leading-relaxed text-foreground">{t.search.exact.customExprBanner}</p>
    </div>
    <Button
      type="button"
      variant="outline"
      size="sm"
      class="shrink-0"
      onclick={() => onchange(createEmptyExactBuilderState())}
    >
      <RotateCcw class="size-3.5" aria-hidden="true" />
      <span>{t.search.exact.resetBuilder}</span>
    </Button>
  </div>
{:else}
  <div class="flex flex-col gap-2.5">
    {#if builder.groups.length >= 2 || builder.outerOp === "or"}
      <div
        role="group"
        aria-label={t.search.exact.matchBadge}
        class="inline-flex w-fit items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
      >
        <button
          type="button"
          aria-pressed={builder.outerOp === "and"}
          onclick={() => setOuterOp("and")}
          class={cn(
            "inline-flex h-7 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            builder.outerOp === "and"
              ? "bg-primary font-semibold text-primary-foreground"
              : "font-medium text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          {t.search.exact.outerAnd}
        </button>
        <button
          type="button"
          aria-pressed={builder.outerOp === "or"}
          onclick={() => setOuterOp("or")}
          class={cn(
            "inline-flex h-7 items-center rounded-md px-2.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
            builder.outerOp === "or"
              ? "bg-primary font-semibold text-primary-foreground"
              : "font-medium text-muted-foreground hover:bg-muted hover:text-foreground",
          )}
        >
          {t.search.exact.outerOr}
        </button>
      </div>
    {/if}

    <div class="divide-y divide-border-subtle rounded-lg border border-border bg-surface-subtle">
      {#each builder.groups as group (group.id)}
        <div class="flex flex-wrap items-center gap-2 p-2.5">
          <span
            class="inline-flex shrink-0 items-center rounded-sm bg-accent px-2 py-0.5 font-mono text-xs font-semibold text-accent-foreground"
          >
            {t.search.exact.matchBadge}
          </span>

          <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
            {#each group.terms as term, termIndex (termIndex)}
              {#if termIndex > 0}
                <span class="font-mono text-xs font-medium text-muted-foreground select-none">
                  {innerJoinLabel}
                </span>
              {/if}
              <div class="inline-flex min-w-0 items-center gap-1">
                <input
                  type="text"
                  value={term}
                  placeholder={termPlaceholder}
                  aria-label={termPlaceholder}
                  oninput={(event) =>
                    updateGroupTerm(group.id, termIndex, event.currentTarget.value)}
                  oncompositionstart={() => {
                    composing = true;
                  }}
                  oncompositionend={(event) => {
                    composing = false;
                    updateGroupTerm(group.id, termIndex, event.currentTarget.value);
                  }}
                  onblur={() => {
                    composing = false;
                  }}
                  onkeydown={handleTermKeydown}
                  class="h-8 w-44 max-w-full rounded-md border border-input bg-card px-2.5 text-base text-foreground outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 sm:w-52 md:text-sm md:placeholder:text-sm"
                />
                {#if group.terms.length > 1}
                  <button
                    type="button"
                    aria-label={t.search.exact.removeTerm}
                    title={t.search.exact.removeTerm}
                    onclick={() => removeGroupTerm(group.id, termIndex)}
                    class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                  >
                    <X class="size-3.5" aria-hidden="true" />
                  </button>
                {/if}
              </div>
            {/each}

            <button
              type="button"
              onclick={() => addGroupTerm(group.id)}
              class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 font-mono text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <Plus class="size-3" aria-hidden="true" />
              <span>{addTermLabel}</span>
            </button>
          </div>

          {#if builder.groups.length > 1}
            <button
              type="button"
              aria-label={t.search.exact.removeGroup}
              title={t.search.exact.removeGroup}
              onclick={() => removeGroup(group.id)}
              class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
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
            {t.search.exact.notBadge}
          </span>

          <div class="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
            {#each builder.exclude as term, termIndex (termIndex)}
              <div class="inline-flex min-w-0 items-center gap-1">
                <input
                  type="text"
                  value={term}
                  placeholder={excludePlaceholder}
                  aria-label={excludePlaceholder}
                  oninput={(event) => updateExcludeTerm(termIndex, event.currentTarget.value)}
                  oncompositionstart={() => {
                    composing = true;
                  }}
                  oncompositionend={(event) => {
                    composing = false;
                    updateExcludeTerm(termIndex, event.currentTarget.value);
                  }}
                  onblur={() => {
                    composing = false;
                  }}
                  onkeydown={handleTermKeydown}
                  class="h-8 w-44 max-w-full rounded-md border border-input bg-card px-2.5 text-base text-foreground outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 sm:w-52 md:text-sm md:placeholder:text-sm"
                />
                <button
                  type="button"
                  aria-label={t.search.exact.removeTerm}
                  title={t.search.exact.removeTerm}
                  onclick={() => removeExcludeTerm(termIndex)}
                  class="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                >
                  <X class="size-3.5" aria-hidden="true" />
                </button>
              </div>
            {/each}

            <button
              type="button"
              onclick={addExcludeTerm}
              class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-border bg-card px-2 font-mono text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <Plus class="size-3" aria-hidden="true" />
              <span>{addExcludeTermLabel}</span>
            </button>
          </div>
        </div>
      {/if}
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onclick={addGroup}
          class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-card px-2.5 font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <Plus class="size-3.5" aria-hidden="true" />
          <span>{t.search.exact.addGroup}</span>
        </button>

        {#if builder.exclude.length === 0}
          <button
            type="button"
            onclick={addExcludeTerm}
            class="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-card px-2.5 font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Plus class="size-3.5" aria-hidden="true" />
            <span>{t.search.exact.addExclude}</span>
          </button>
        {/if}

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
            onchange={handleCaseSensitiveInput}
            class="size-3.5 rounded-xs border border-input accent-primary disabled:cursor-not-allowed"
          />
          <span>{t.search.exact.caseSensitive}</span>
        </label>
      </div>

      <span
        class={cn(
          "inline-flex items-center rounded-full border px-2 py-0.5 font-mono text-xs font-medium",
          termCount > maxTerms
            ? "border-diff-del-border bg-diff-del text-diff-del-foreground"
            : "border-border-subtle bg-surface-subtle text-muted-foreground",
        )}
      >
        {formatMessage(t.search.exact.termCount, { count: termCount, max: maxTerms })}
      </span>
    </div>

    {#if validationMessage !== null}
      <div
        role="alert"
        class="flex items-start gap-2 rounded-md border border-diff-del-border bg-diff-del px-3 py-2 text-xs font-medium text-diff-del-foreground"
      >
        <CircleX class="size-4 shrink-0" aria-hidden="true" />
        <p class="min-w-0 flex-1">{validationMessage}</p>
      </div>
    {/if}
  </div>
{/if}
