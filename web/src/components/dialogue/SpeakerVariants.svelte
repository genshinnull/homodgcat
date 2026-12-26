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

  let p: Props = $props();
  const items = $derived([
    ...(p.overrides ?? []).map((v) => ({
      key: `o:${v.name}`,
      text: `→ ${v.name}`,
      count: v.line_count,
      isTitle: false,
    })),
    ...(p.titles ?? []).map((v) => ({
      key: `t:${v.name}`,
      text: formatTitleVariant(v.name, p.locale),
      count: v.line_count,
      isTitle: true,
    })),
  ]);
</script>

{#if items.length > 0}
  <div
    lang={localeToHtmlLang(p.locale)}
    class={cn(
      "flex flex-wrap text-muted-foreground",
      p.boxed ? "items-center gap-1.5 text-[11px]" : "gap-x-1.5 gap-y-0.5 text-[10px]",
      p.class,
    )}
  >
    {#each items as item (item.key)}
      <span
        class={p.boxed
          ? cn(
              "rounded border border-border-subtle px-1.5 py-px",
              item.isTitle ? "bg-card" : "bg-surface-subtle",
            )
          : cn("break-words", item.isTitle && "opacity-80")}
      >
        {item.text}{#if p.boxed}
          <span class="font-mono opacity-75">({item.count})</span>{/if}
      </span>
    {/each}
  </div>
{/if}
