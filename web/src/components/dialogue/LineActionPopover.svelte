<script lang="ts" module>
  export interface LineActionTarget {
    readonly copyLineId: string;
    readonly copyLinkId: string;
    readonly onCopyLine: () => void;
    readonly onCopyPermalink: () => void;
    readonly onOpenHistory: () => void;
  }
</script>

<script lang="ts">
  import Link2 from "@lucide/svelte/icons/link-2";

  import { AnchoredPopover } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";

  const ROW =
    "ui-row-btn justify-start border-0 px-2 font-medium text-foreground hover:bg-accent hover:text-accent-foreground";

  let p: {
    copiedId: string | null;
  } = $props();
  let pop: AnchoredPopover<LineActionTarget> | undefined;
  const rt = $derived(i18n.t.dialogue.reader);
  const cm = $derived(i18n.t.common);
  export const open = (el: HTMLElement, next: LineActionTarget, kb = false) =>
    pop?.open(el, next, kb);
</script>

<AnchoredPopover
  bind:this={pop}
  align="end"
  showClose
  title={rt.lineActions}
  ariaLabel={rt.lineActions}
  headerClass="px-2"
  class="w-52 max-w-[calc(100dvw-1rem)] p-1.5"
>
  {#snippet children(t: LineActionTarget, { close })}
    {const copiedLine = $derived(p.copiedId === t.copyLineId)}
    {const copiedLink = $derived(p.copiedId === t.copyLinkId)}
    <div class="flex flex-col gap-0.5 text-xs">
      <button type="button" data-popover-action="" onclick={t.onCopyLine} class={ROW}>
        {#if copiedLine}
          <Ic.Check class="size-3.5 shrink-0 text-diff-add-foreground" />
        {:else}
          <Ic.Copy class="size-3.5 shrink-0 text-muted-foreground" />
        {/if}
        <span>{copiedLine ? cm.copied : rt.copyLine}</span>
      </button>
      <button type="button" onclick={t.onCopyPermalink} class={ROW}>
        {#if copiedLink}
          <Ic.Check class="size-3.5 shrink-0 text-diff-add-foreground" />
        {:else}
          <Link2 class="size-3.5 shrink-0 text-muted-foreground" />
        {/if}
        <span>{copiedLink ? cm.copied : rt.copyPermalink}</span>
      </button>
      <button type="button" onclick={() => (close(false), t.onOpenHistory())} class={ROW}>
        <Ic.Clock class="size-3.5 shrink-0 text-muted-foreground" />
        <span>{i18n.t.search.results.historyButton}</span>
      </button>
    </div>
  {/snippet}
</AnchoredPopover>
