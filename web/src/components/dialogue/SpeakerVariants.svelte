<script lang="ts">
  import { formatTitleVariant, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import type { SpeakerLineCount } from "@/generated/types";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    locale: Locale;
    overrides?: readonly SpeakerLineCount[];
    titles?: readonly SpeakerLineCount[];
    boxed?: boolean;
    class?: string;
  }

  let { locale, overrides = [], titles = [], boxed = false, class: className }: Props = $props();
</script>

{#if overrides.length > 0 || titles.length > 0}
  <div
    lang={localeToHtmlLang(locale)}
    class={cn(
      "flex flex-wrap text-muted-foreground",
      boxed ? "items-center gap-1.5 text-[11px]" : "gap-x-1.5 gap-y-0.5 text-[10px]",
      className,
    )}
  >
    {#each overrides as ov (ov.name)}
      <span
        class={boxed
          ? "rounded border border-border-subtle bg-surface-subtle px-1.5 py-px"
          : "break-words"}
      >
        → {ov.name}{#if boxed}
          <span class="font-mono opacity-75">({ov.line_count})</span>
        {/if}
      </span>
    {/each}
    {#each titles as tl (tl.name)}
      <span
        class={boxed
          ? "rounded border border-border-subtle bg-card px-1.5 py-px"
          : "break-words opacity-80"}
      >
        {formatTitleVariant(tl.name, locale)}{#if boxed}
          <span class="font-mono opacity-75">({tl.line_count})</span>
        {/if}
      </span>
    {/each}
  </div>
{/if}
