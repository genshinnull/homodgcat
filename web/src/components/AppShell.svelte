<script lang="ts">
  import { Link } from "@inertiajs/svelte";
  import CodeXml from "@lucide/svelte/icons/code-xml";
  import Download from "@lucide/svelte/icons/download";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Languages from "@lucide/svelte/icons/languages";
  import MessagesSquare from "@lucide/svelte/icons/messages-square";
  import Moon from "@lucide/svelte/icons/moon";
  import Search from "@lucide/svelte/icons/search";
  import Send from "@lucide/svelte/icons/send";
  import Sun from "@lucide/svelte/icons/sun";
  import Table2 from "@lucide/svelte/icons/table-2";
  import type { Snippet } from "svelte";

  import brandIconUrl from "@/assets/brand-icon.png";
  import { Button } from "@/components/ui/button";
  import type { BundleInfo } from "@/generated/types";
  import { formatMessage, getMessages, getUiLang, toggleUiLang } from "@/lib/i18n.svelte.ts";
  import { PROJECT_LINKS } from "@/lib/project.ts";
  import {
    buildChannelNavUrl,
    channelHasDialogue,
    type Channel,
    type Locale,
  } from "@/lib/search-url.ts";
  import { visibleDataSources } from "@/lib/sources.ts";
  import { theme, toggleTheme } from "@/lib/theme.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type ActiveNav = "home" | "excel" | "text" | "dialogue" | "changelog";

  interface Props {
    bundle: BundleInfo;
    channel: Channel;
    locale?: Locale;
    activeNav: ActiveNav;
    requiresDialogue?: boolean;
    onChannelSwitch: (next: Channel) => void;
    children: Snippet;
  }

  let {
    bundle,
    channel,
    locale,
    activeNav,
    requiresDialogue = false,
    onChannelSwitch,
    children,
  }: Props = $props();

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const navLocale = $derived<Locale>(locale ?? (uiLang === "zh-Hans" ? "CHS" : "EN"));
  const isDark = $derived(theme.resolved === "dark");
  const themeToggleLabel = $derived(
    isDark ? t.controls.themeSwitchToLight : t.controls.themeSwitchToDark,
  );
  const sources = $derived(visibleDataSources(bundle.has_beta));
  const relDisabled = $derived(requiresDialogue && !channelHasDialogue(bundle, "REL"));
  const betaDisabled = $derived(requiresDialogue && !channelHasDialogue(bundle, "BETA"));
  const showBetaBanner = $derived(channel === "BETA" && !betaDisabled);
  const relDisabledTooltip = $derived(
    relDisabled
      ? formatMessage(t.nav.dialogueUnavailableTooltip, { channel: t.channels.REL })
      : undefined,
  );
  const betaDisabledTooltip = $derived(
    betaDisabled
      ? formatMessage(t.nav.dialogueUnavailableTooltip, { channel: t.channels.BETA })
      : undefined,
  );
  const dialogueNavChannel = $derived<Channel>(
    channelHasDialogue(bundle, channel)
      ? channel
      : channel === "REL" && bundle.has_beta_dialogue
        ? "BETA"
        : "REL",
  );
  const dialogueNavTooltip = $derived(
    !channelHasDialogue(bundle, channel)
      ? formatMessage(t.nav.dialogueUnavailableTooltip, { channel: t.channels[channel] })
      : undefined,
  );

  const betaBannerText = $derived.by(() => {
    const version = bundle.latest_beta ?? "";
    if (bundle.previous_beta_base !== null && bundle.latest_beta !== null) {
      return formatMessage(t.nav.betaBanner, {
        version,
        from: bundle.previous_beta_base,
        to: bundle.latest_beta,
      });
    }
    return formatMessage(t.nav.betaBannerNoDiff, { version }).replace(/\s+/g, " ").trim();
  });

  const [attributionPrefix, attributionSuffix] = $derived.by(() => {
    const [prefix = "", suffix = ""] = t.footer.projectAttribution.split("{project}");
    return [prefix, suffix] as const;
  });

  const prefixSep = $derived(uiLang === "en" ? " " : "");

  const manifestShaTooltip = $derived(
    formatMessage(t.footer.manifestShaTooltip, { sha: bundle.manifest_sha256 }),
  );

  const formattedBuiltAt = $derived.by(() => {
    const parsed = new Date(bundle.built_at_utc);
    if (Number.isNaN(parsed.getTime())) {
      return bundle.built_at_utc;
    }
    return new Intl.DateTimeFormat(uiLang, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "UTC",
    }).format(parsed);
  });

  function handleSelectRel(): void {
    if (!relDisabled && channel !== "REL") {
      onChannelSwitch("REL");
    }
  }

  function handleSelectBeta(): void {
    if (!betaDisabled && channel !== "BETA") {
      onChannelSwitch("BETA");
    }
  }
</script>

{#snippet channelPillLabel(channelName: string, version: string | null)}
  <span class="inline-flex items-baseline gap-1">
    {#if uiLang === "en"}
      <span lang="en" class="font-mono">{channelName}</span>
    {:else}
      <span>{channelName}</span>
    {/if}
    {#if version}
      <span lang="en" class="font-mono">{version}</span>
    {/if}
  </span>
{/snippet}

<div class="flex min-h-screen flex-col bg-background text-foreground">
  <a
    href="#main-content"
    class="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring"
  >
    {t.nav.skipToContent}
  </a>

  <header
    class="border-b border-border bg-background/90 backdrop-blur-md lg:sticky lg:top-0 lg:z-30"
  >
    <div
      class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-3 gap-y-2 px-3 py-2 sm:px-6 sm:py-2.5 lg:flex-nowrap lg:justify-start"
    >
      <div class="order-1 flex min-w-0 shrink-0 items-center gap-2">
        <Link
          href={buildChannelNavUrl("/", channel)}
          aria-current={activeNav === "home" ? "page" : undefined}
          class="inline-flex items-center gap-2 text-base font-semibold tracking-tight text-foreground transition-opacity hover:opacity-80 focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <img
            src={brandIconUrl}
            alt=""
            width="28"
            height="28"
            aria-hidden="true"
            decoding="async"
            class="size-7 shrink-0 object-contain"
          />
          <span lang="en">{t.siteName}</span>
        </Link>
      </div>

      <nav
        aria-label={t.nav.ariaLabel}
        class="order-3 flex w-full items-center gap-0.5 overflow-x-auto border-t border-border-subtle pt-1.5 sm:gap-1 lg:order-2 lg:ms-4 lg:w-auto lg:border-t-0 lg:pt-0"
      >
        <Link
          href={buildChannelNavUrl("/excel", channel, navLocale)}
          prefetch
          aria-current={activeNav === "excel" ? "page" : undefined}
          class={cn(
            "inline-flex min-h-8 shrink-0 items-center gap-1 border-b-2 px-1.5 py-1 text-xs transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:gap-1.5 sm:px-2.5 sm:text-sm",
            activeNav === "excel"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <Table2 class="size-3.5 sm:size-4" aria-hidden="true" />
          <span>{t.nav.excel}</span>
        </Link>

        <Link
          href={buildChannelNavUrl("/text", channel, navLocale)}
          prefetch
          aria-current={activeNav === "text" ? "page" : undefined}
          class={cn(
            "inline-flex min-h-8 shrink-0 items-center gap-1 border-b-2 px-1.5 py-1 text-xs transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:gap-1.5 sm:px-2.5 sm:text-sm",
            activeNav === "text"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <Search class="size-3.5 sm:size-4" aria-hidden="true" />
          <span>{t.nav.text}</span>
        </Link>

        <Link
          href={buildChannelNavUrl("/dialogue", dialogueNavChannel, navLocale, {
            allowBetaDialogue: bundle.has_beta_dialogue,
          })}
          prefetch
          aria-current={activeNav === "dialogue" ? "page" : undefined}
          title={dialogueNavTooltip}
          class={cn(
            "inline-flex min-h-8 shrink-0 items-center gap-1 border-b-2 px-1.5 py-1 text-xs transition-colors focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:gap-1.5 sm:px-2.5 sm:text-sm",
            activeNav === "dialogue"
              ? "border-primary font-semibold text-foreground"
              : "border-transparent font-medium text-muted-foreground hover:text-foreground",
          )}
        >
          <MessagesSquare class="size-3.5 sm:size-4" aria-hidden="true" />
          <span>{t.nav.dialogue}</span>
        </Link>

        <span class="mx-0.5 h-4 w-px shrink-0 bg-border sm:mx-1" aria-hidden="true"></span>

        <Link
          href={buildChannelNavUrl("/changelog", channel, navLocale)}
          prefetch
          aria-current={activeNav === "changelog" ? "page" : undefined}
          class={cn(
            "inline-flex h-7 shrink-0 items-center gap-1 rounded-full border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring sm:gap-1.5 sm:px-2.5",
            activeNav === "changelog"
              ? "border-primary/40 bg-accent font-semibold text-accent-foreground"
              : "border-border bg-surface-subtle font-medium text-muted-foreground hover:border-primary/40 hover:bg-muted hover:text-foreground",
          )}
        >
          <FileDiff class="size-3.5" aria-hidden="true" />
          <span>{t.nav.changelog}</span>
        </Link>
      </nav>

      <div
        class="order-2 flex shrink-0 flex-wrap items-center gap-1.5 sm:gap-2 lg:order-3 lg:ms-auto lg:flex-nowrap"
      >
        {#if bundle.has_beta}
          <div
            role="group"
            aria-label={t.nav.channelGroupLabel}
            class="inline-flex h-8 items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            <button
              type="button"
              aria-pressed={channel === "REL" && !relDisabled}
              disabled={relDisabled}
              title={relDisabledTooltip}
              onclick={handleSelectRel}
              class={cn(
                "inline-flex h-full items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                relDisabled
                  ? "cursor-not-allowed border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground"
                  : channel === "REL"
                    ? "border-transparent bg-primary font-semibold text-primary-foreground"
                    : "border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {@render channelPillLabel(t.channels.REL, bundle.latest_rel)}
            </button>
            <button
              type="button"
              aria-pressed={channel === "BETA" && !betaDisabled}
              disabled={betaDisabled}
              title={betaDisabledTooltip}
              onclick={handleSelectBeta}
              class={cn(
                "inline-flex h-full items-center rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                betaDisabled
                  ? "cursor-not-allowed border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground"
                  : channel === "BETA"
                    ? "border-beta-channel-border bg-beta-channel font-semibold text-beta-channel-foreground"
                    : "border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {@render channelPillLabel(t.channels.BETA, bundle.latest_beta)}
            </button>
          </div>
        {:else}
          <div
            role="group"
            aria-label={t.nav.channelGroupLabel}
            class="inline-flex h-8 items-center rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground"
          >
            {@render channelPillLabel(t.channels.REL, bundle.latest_rel)}
          </div>
        {/if}

        <Button
          variant="outline"
          size="sm"
          class="h-8"
          onclick={toggleUiLang}
          aria-label={t.controls.langSwitchAriaLabel}
        >
          <Languages class="size-4" aria-hidden="true" />
          <span class="inline-flex items-baseline gap-1">
            <span lang="en">EN</span>
            <span lang="en" aria-hidden="true">/</span>
            <span lang="zh-Hans">中文</span>
          </span>
        </Button>

        <Button
          variant="outline"
          size="icon"
          onclick={toggleTheme}
          aria-label={themeToggleLabel}
          title={themeToggleLabel}
        >
          {#if isDark}
            <Sun class="size-4" aria-hidden="true" />
          {:else}
            <Moon class="size-4" aria-hidden="true" />
          {/if}
        </Button>
      </div>
    </div>

    {#if showBetaBanner}
      <div class="border-t border-beta-channel-border bg-beta-channel text-beta-channel-foreground">
        <div
          class="mx-auto flex max-w-6xl items-center justify-center px-4 py-1 text-center text-xs sm:px-6"
        >
          <span class="font-medium">{betaBannerText}</span>
        </div>
      </div>
    {/if}
  </header>

  <main
    id="main-content"
    tabindex="-1"
    class="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 px-4 py-5 focus:outline-none sm:px-6"
  >
    {@render children()}
  </main>

  <footer class="border-t border-border bg-card">
    <div class="mx-auto flex max-w-6xl flex-col gap-2.5 px-4 py-4 sm:px-6">
      <div
        class="flex flex-col gap-2 border-b border-border-subtle pb-3 text-xs lg:flex-row lg:items-center lg:justify-between"
      >
        <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span lang="en" class="font-semibold text-foreground">{t.siteName}</span>
          <span class="text-muted-foreground" aria-hidden="true">·</span>
          <span class="inline-flex flex-wrap items-center text-muted-foreground">
            {#if attributionPrefix}
              <span class="whitespace-pre-wrap">{attributionPrefix}</span>
            {/if}
            <a
              href={PROJECT_LINKS.leakflowUrl}
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex min-h-6 items-center font-mono font-medium text-foreground underline decoration-border underline-offset-4 transition-colors hover:text-primary hover:decoration-primary focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <span lang="en">{PROJECT_LINKS.leakflowHandle}</span>
            </a>
            {#if attributionSuffix}
              <span class="whitespace-pre-wrap">{attributionSuffix}</span>
            {/if}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <a
            href={PROJECT_LINKS.telegramUrl}
            target="_blank"
            rel="noopener noreferrer"
            class="group inline-flex min-h-7 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <Send
              class="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            <span>{t.footer.releaseChannelLabel}</span>
            <span
              lang="en"
              class="rounded border border-border-subtle bg-card px-1.5 py-0.5 font-mono text-[11px] leading-none text-muted-foreground"
            >
              {PROJECT_LINKS.telegramHandle}
            </span>
          </a>

          <a
            href={PROJECT_LINKS.githubUrl}
            target="_blank"
            rel="noopener noreferrer"
            class="group inline-flex min-h-7 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <CodeXml
              class="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            <span lang="en">{t.footer.githubLabel}</span>
            <span
              lang="en"
              class="rounded border border-border-subtle bg-card px-1.5 py-0.5 font-mono text-[11px] leading-none text-muted-foreground"
            >
              {PROJECT_LINKS.licenseName}
            </span>
          </a>

          <a
            href={PROJECT_LINKS.bundleDownloadUrl}
            target="_blank"
            rel="noopener noreferrer"
            class="group inline-flex min-h-7 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <Download
              class="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
              aria-hidden="true"
            />
            <span>{t.footer.bundleDownloadLabel}</span>
            <span
              lang="en"
              class="rounded border border-border-subtle bg-card px-1.5 py-0.5 font-mono text-[11px] leading-none text-muted-foreground"
            >
              {PROJECT_LINKS.bundleFormatLabel}
            </span>
          </a>
        </div>
      </div>

      <div
        class="flex flex-col gap-1.5 rounded-lg border border-border-subtle bg-surface-subtle px-3.5 py-2 text-xs leading-relaxed text-muted-foreground"
      >
        <p>
          <strong class="font-semibold text-foreground">{t.footer.disclaimerPrefix}</strong
          >{prefixSep}{t.footer.disclaimerBody}
        </p>
        <p class="border-t border-border-subtle pt-1.5">
          <strong class="font-semibold text-foreground">{t.footer.humanOnlyPrefix}</strong
          >{prefixSep}{t.footer.humanOnlyBody}
        </p>
      </div>

      <dl
        class="grid grid-cols-1 gap-y-1 text-xs sm:grid-cols-[auto_1fr] sm:items-baseline sm:gap-x-4 sm:gap-y-1"
      >
        <dt class="font-medium text-muted-foreground">{t.footer.sourcesLabel}</dt>
        <dd class="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-muted-foreground">
          {#each sources as src, index (src.id)}
            {#if index > 0}
              <span class="text-border" aria-hidden="true">·</span>
            {/if}
            <a
              href={src.url}
              target="_blank"
              rel="noopener noreferrer"
              class="group inline-flex items-baseline gap-1 text-foreground transition-colors hover:text-primary focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <span
                lang="en"
                class="underline decoration-border underline-offset-4 transition-colors group-hover:decoration-primary"
              >
                {src.name}
              </span>
              <span class="text-muted-foreground">({t.footer.sourceScopes[src.id]})</span>
            </a>
          {/each}
        </dd>

        <dt class="pt-1 font-medium text-muted-foreground sm:pt-0">{t.footer.bundleLabel}</dt>
        <dd
          class="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-muted-foreground"
        >
          {#if bundle.dev_mode}
            <span
              lang="en"
              class="inline-flex items-center rounded-md border border-beta-channel-border bg-beta-channel px-1.5 py-0.5 font-mono text-[11px] font-semibold text-beta-channel-foreground"
            >
              DEV
            </span>
          {/if}
          <span
            lang="en"
            title={manifestShaTooltip}
            class="inline-flex items-center rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
          >
            {bundle.short_sha}
          </span>
          <time datetime={bundle.built_at_utc} title={manifestShaTooltip}>
            {formatMessage(t.footer.provenanceUpdatedAt, { time: formattedBuiltAt })}
          </time>
        </dd>
      </dl>
    </div>
  </footer>
</div>
