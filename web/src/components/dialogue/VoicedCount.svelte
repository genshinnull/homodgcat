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

  let p: Props = $props();
</script>

<span
  title={p.title ?? i18n.t.dialogue.voice.scriptedTooltip}
  class={cn("ui-meta inline-flex items-center gap-1", p.class)}
>
  <Volume2 class={p.iconClass ?? "size-3 shrink-0 opacity-80"} aria-hidden="true" />
  <span>{i18n.num(p.count)}</span>
  <span class="sr-only">{i18n.t.dialogue.voice.voicedLinesSr}</span>
</span>
