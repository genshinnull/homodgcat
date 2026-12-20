<script lang="ts">
  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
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

  let {
    channel,
    speakerName,
    spotlightSpeakerName,
    overrideSpeakerName,
    titleSpeakerName,
    locale,
    secondaryLocale = null,
    accentColor = null,
    showMutedDot = false,
    hideNarratorFallback = false,
    onOpenSpeakerMenu,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const textLang = $derived(locale === "CHS" ? "zh-Hans" : "en");

  const signals = $derived<FormattedSpeakerSignals | null>(
    formatDialogueSpeaker({
      speaker_name: speakerName,
      override_speaker_name: overrideSpeakerName,
      title_speaker_name: titleSpeakerName,
    }),
  );

  const tooltip = $derived.by(() => {
    if (signals === null) {
      return undefined;
    }
    const sep = uiLang === "zh-Hans" ? "：" : ": ";
    const parts: string[] = [];
    if (signals.primary !== null) {
      parts.push(`${t.search.results.speakerRoleLabel}${sep}${signals.primary}`);
    }
    if (signals.override !== null) {
      parts.push(`${t.search.results.speakerOverrideLabel}${sep}${signals.override}`);
    }
    if (signals.title !== null) {
      parts.push(`${t.search.results.speakerTitleLabel}${sep}${signals.title}`);
    } else if (signals.primary === null && signals.override === null) {
      parts.push(`${t.search.results.speakerTitleLabel}${sep}${signals.displayName}`);
    }
    return parts.length > 0 ? parts.join(" · ") : undefined;
  });
</script>

{#snippet speakerContent(sig: FormattedSpeakerSignals, interactive: boolean)}
  <div class="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
    {#if accentColor !== null}
      <span
        class="mt-1 inline-block size-2 shrink-0 self-start rounded-full bg-[var(--dot-color)]"
        style:--dot-color={accentColor}
        aria-hidden="true"
      ></span>
    {:else if showMutedDot}
      <span
        class="mt-1 inline-block size-2 shrink-0 self-start rounded-full bg-muted-foreground/35"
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
        interactive
          ? "decoration-primary/50 underline-offset-2 group-hover/spk:text-primary group-hover/spk:underline"
          : "",
      )}
    >
      {sig.displayName}
    </span>
  </div>
  {#if sig.title !== null}
    <span
      lang={textLang}
      class={cn(
        "text-xs break-words text-muted-foreground",
        accentColor !== null || showMutedDot ? "pl-3.5" : "",
      )}
    >
      {sig.title}
    </span>
  {/if}
{/snippet}

{#if signals !== null}
  {#if onOpenSpeakerMenu !== undefined}
    <div class="flex min-w-0 flex-col items-start">
      <button
        type="button"
        title={tooltip}
        aria-haspopup="dialog"
        aria-expanded="false"
        aria-label={formatMessage(t.dialogue.reader.speakerMenu.ariaLabel, {
          name: signals.displayName,
        })}
        onclick={(event) =>
          onOpenSpeakerMenu(event.currentTarget, {
            channel,
            speakerName,
            spotlightSpeakerName,
            overrideSpeakerName,
            titleSpeakerName,
            displayName: signals.displayName,
            locale,
            secondaryLocale,
          })}
        class="group/spk inline-flex max-w-full cursor-pointer flex-col items-start rounded-md text-left leading-snug focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        {@render speakerContent(signals, true)}
      </button>
    </div>
  {:else}
    <div class="flex min-w-0 flex-col leading-snug" title={tooltip}>
      {@render speakerContent(signals, false)}
    </div>
  {/if}
{:else if !hideNarratorFallback}
  <div class="text-xs text-muted-foreground italic">
    {t.dialogue.reader.narratorLabel}
  </div>
{/if}
