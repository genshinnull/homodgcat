<script lang="ts">
  import Volume2 from "@lucide/svelte/icons/volume-2";

  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    count: number;
    title?: string;
    iconClass?: string;
    class?: string;
  }

  let {
    count,
    title,
    iconClass = "size-3 shrink-0 opacity-80",
    class: className,
  }: Props = $props();
</script>

<span
  title={title ?? i18n.t.dialogue.voice.scriptedTooltip}
  class={cn(
    "inline-flex items-center gap-1 font-mono text-xs text-muted-foreground tabular-nums",
    className,
  )}
>
  <Volume2 class={iconClass} aria-hidden="true" />
  <span>{i18n.num(count)}</span>
  <span class="sr-only">{i18n.t.dialogue.voice.voicedLinesSr}</span>
</span>
