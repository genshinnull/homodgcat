<script lang="ts">
  import Clock from "@lucide/svelte/icons/clock";

  import { CopyButton } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    copiedId: string | null;
    copyLineId: string;
    copyLinkId: string;
    onCopyLine: () => void;
    onCopyPermalink: () => void;
    onOpenHistory: () => void;
    mode?: "inline" | "choice" | "floating";
    hasVoiceButton?: boolean;
    class?: string;
  }

  let {
    copiedId,
    copyLineId,
    copyLinkId,
    onCopyLine,
    onCopyPermalink,
    onOpenHistory,
    mode = "inline",
    hasVoiceButton = false,
    class: className,
  }: Props = $props();
</script>

<div
  class={cn(
    mode === "floating"
      ? cn(
          "mt-1.5 hidden min-w-0 flex-wrap items-center justify-end gap-1 group-focus-within/line:flex sm:pointer-events-none sm:absolute sm:top-1 sm:z-10 sm:mt-0 sm:flex sm:flex-nowrap sm:rounded-lg sm:border sm:border-border-subtle sm:bg-card/95 sm:p-0.5 sm:opacity-0 sm:shadow-sm sm:backdrop-blur-xs sm:transition-opacity sm:group-hover/line:pointer-events-auto sm:group-hover/line:opacity-100 sm:has-focus-visible:pointer-events-auto sm:has-focus-visible:opacity-100 sm:[@media(hover:none)]:group-focus-within/line:pointer-events-auto sm:[@media(hover:none)]:group-focus-within/line:opacity-100",
          hasVoiceButton ? "sm:right-10" : "sm:right-2",
        )
      : mode === "choice"
        ? "pointer-events-none flex min-w-0 flex-wrap items-center gap-1 opacity-0 transition-opacity group-hover/line:pointer-events-auto group-hover/line:opacity-100 has-focus-visible:pointer-events-auto has-focus-visible:opacity-100 [@media(hover:none)]:group-focus-within/line:pointer-events-auto [@media(hover:none)]:group-focus-within/line:opacity-100"
        : "flex shrink-0 items-center gap-1",
    className,
  )}
>
  <CopyButton
    copied={copiedId === copyLineId}
    onclick={onCopyLine}
    label={i18n.t.dialogue.reader.copyLine}
    copiedLabel={i18n.t.search.results.copiedText}
  />
  <CopyButton
    icon="link"
    copied={copiedId === copyLinkId}
    onclick={onCopyPermalink}
    label={i18n.t.dialogue.reader.copyPermalink}
    copiedLabel={i18n.t.dialogue.reader.copiedPermalink}
  />
  <button
    type="button"
    onclick={onOpenHistory}
    aria-label={i18n.t.search.results.historyButton}
    title={i18n.t.search.results.historyButton}
    class="archival-icon-btn"
  >
    <Clock class="size-3" aria-hidden="true" />
  </button>
</div>
