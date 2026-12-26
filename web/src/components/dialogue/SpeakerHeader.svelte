<script lang="ts">
  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import { buildSpeakerTooltip } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker, type FormattedSpeakerSignals } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    channel: Channel;
    speakerName: string | null;
    spotlightSpeakerName?: string | null;
    overrideSpeakerName: string | null;
    titleSpeakerName: string | null;
    locale: Locale;
    secondaryLocale?: Locale | null;
    accentColor?: string | null;
    showMutedDot?: boolean;
    hideNarratorFallback?: boolean;
    onOpenSpeakerMenu?: (trigger: HTMLElement, target: SpeakerMenuTarget) => void;
  }

  let p: Props = $props();
  const textLang = $derived(p.locale === "CHS" ? "zh-Hans" : "en");
  const hasDot = $derived((p.accentColor ?? null) !== null || Boolean(p.showMutedDot));
  const signals = $derived<FormattedSpeakerSignals | null>(
    formatDialogueSpeaker({
      speaker_name: p.speakerName,
      override_speaker_name: p.overrideSpeakerName,
      title_speaker_name: p.titleSpeakerName,
    }),
  );
  const tooltip = $derived(buildSpeakerTooltip(signals, i18n.lang, i18n.t));
</script>

{#snippet speakerContent(sig: FormattedSpeakerSignals, interactive: boolean)}
  <div class="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
    {#if hasDot}
      <span
        class={cn(
          "mt-1 inline-block size-2 shrink-0 self-start rounded-full",
          (p.accentColor ?? null) !== null ? "bg-[var(--dot-color)]" : "bg-muted-foreground/35",
        )}
        style:--dot-color={p.accentColor ?? undefined}
        aria-hidden="true"
      ></span>
    {/if}
    {#if sig.rolePrefix !== null}
      <span lang={textLang} class="text-xs font-medium break-words text-muted-foreground">
        {sig.rolePrefix}
      </span>
      <span class="shrink-0 text-xs text-muted-foreground" aria-hidden="true">→</span>
    {/if}
    <span
      lang={textLang}
      class={cn(
        "text-sm font-semibold break-words text-foreground",
        interactive &&
          "decoration-primary/50 underline-offset-2 group-hover/spk:text-primary group-hover/spk:underline",
      )}
    >
      {sig.displayName}
    </span>
  </div>
  {#if sig.title !== null}
    <span
      lang={textLang}
      class={cn("text-xs break-words text-muted-foreground", hasDot && "pl-3.5")}
    >
      {sig.title}
    </span>
  {/if}
{/snippet}

{#if signals !== null}
  {#if p.onOpenSpeakerMenu !== undefined}
    <div class="flex min-w-0 flex-col items-start">
      <button
        type="button"
        title={tooltip}
        aria-haspopup="dialog"
        aria-expanded="false"
        aria-label={i18n.fmt(i18n.t.dialogue.reader.speakerMenu.ariaLabel, {
          name: signals.displayName,
        })}
        onclick={(e) =>
          p.onOpenSpeakerMenu?.(e.currentTarget, {
            channel: p.channel,
            speakerName: p.speakerName,
            spotlightSpeakerName: p.spotlightSpeakerName,
            overrideSpeakerName: p.overrideSpeakerName,
            titleSpeakerName: p.titleSpeakerName,
            displayName: signals.displayName,
            locale: p.locale,
            secondaryLocale: p.secondaryLocale ?? null,
          })}
        class="group/spk inline-flex max-w-full cursor-pointer flex-col items-start rounded-md text-left leading-snug focus-visible:outline-offset-2"
      >
        {@render speakerContent(signals, true)}
      </button>
    </div>
  {:else}
    <div class="flex min-w-0 flex-col leading-snug" title={tooltip}>
      {@render speakerContent(signals, false)}
    </div>
  {/if}
{:else if !p.hideNarratorFallback}
  <div class="text-xs text-muted-foreground italic">{i18n.t.dialogue.reader.narratorLabel}</div>
{/if}
