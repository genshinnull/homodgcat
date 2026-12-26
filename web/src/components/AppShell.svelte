<script lang="ts">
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
  import { AppLink, BackToTop, StatusBadge } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { BundleInfo } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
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

  type ActiveNav = "home" | "excel" | "text" | "dialogue" | "changelog" | "none";

  interface Props {
    bundle: BundleInfo;
    channel: Channel;
    channelSelected?: boolean;
    locale?: Locale;
    activeNav: ActiveNav;
    requiresDialogue?: boolean;
    onChannelSwitch: (next: Channel) => void;
    children: Snippet;
  }

  let {
    bundle,
    channel,
    channelSelected = true,
    locale,
    activeNav,
    requiresDialogue = false,
    onChannelSwitch,
    children,
  }: Props = $props();

  const nt = $derived(i18n.t.nav);
  const ft = $derived(i18n.t.footer);
  const navLocale = $derived<Locale>(locale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"));
  const isDark = $derived(theme.resolved === "dark");
  const themeLabel = $derived(
    isDark ? i18n.t.controls.themeSwitchToLight : i18n.t.controls.themeSwitchToDark,
  );
  const sources = $derived(visibleDataSources(bundle.has_beta));
  const dialogueNavChannel = $derived<Channel>(
    channelHasDialogue(bundle, channel)
      ? channel
      : channel === "REL" && bundle.has_beta_dialogue
        ? "BETA"
        : "REL",
  );
  const unavailableTip = (ch: Channel) =>
    i18n.fmt(nt.dialogueUnavailableTooltip, { channel: i18n.t.channels[ch] });

  const mainNav = $derived([
    ["excel", buildChannelNavUrl("/excel", channel, navLocale), nt.excel, Table2, undefined],
    ["text", buildChannelNavUrl("/text", channel, navLocale), nt.text, Search, undefined],
    [
      "dialogue",
      buildChannelNavUrl("/dialogue", dialogueNavChannel, navLocale, {
        allowBetaDialogue: bundle.has_beta_dialogue,
      }),
      nt.dialogue,
      MessagesSquare,
      !channelHasDialogue(bundle, channel) ? unavailableTip(channel) : undefined,
    ],
  ] as const);

  const footerLinks = $derived([
    [
      PROJECT_LINKS.telegramUrl,
      Send,
      ft.releaseChannelLabel,
      undefined,
      PROJECT_LINKS.telegramHandle,
    ],
    [PROJECT_LINKS.githubUrl, CodeXml, ft.githubLabel, "en", PROJECT_LINKS.licenseName],
    [
      PROJECT_LINKS.bundleDownloadUrl,
      Download,
      ft.bundleDownloadLabel,
      undefined,
      PROJECT_LINKS.bundleFormatLabel,
    ],
  ] as const);

  const [attrPrefix = "", attrSuffix = ""] = $derived(ft.projectAttribution.split("{project}"));
  const prefixSep = $derived(i18n.lang === "en" ? " " : "");
  const manifestShaTooltip = $derived(
    i18n.fmt(ft.manifestShaTooltip, { sha: bundle.manifest_sha256 }),
  );
  const formattedBuiltAt = $derived.by(() => {
    const d = new Date(bundle.built_at_utc);
    return Number.isNaN(d.getTime())
      ? bundle.built_at_utc
      : new Intl.DateTimeFormat(i18n.lang, {
          dateStyle: "medium",
          timeStyle: "short",
          timeZone: "UTC",
        }).format(d);
  });
</script>

{#snippet channelPillLabel(name: string, version: string | null)}
  <span class="inline-flex items-baseline gap-1">
    <span
      lang={i18n.lang === "en" ? "en" : undefined}
      class={i18n.lang === "en" ? "font-mono" : ""}
    >
      {name}
    </span>
    {#if version}<span lang="en" class="font-mono">{version}</span>{/if}
  </span>
{/snippet}

<div class="relative flex min-h-screen flex-col bg-background text-foreground">
  <a
    href="#main-content"
    class="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring"
  >
    {nt.skipToContent}
  </a>

  <header
    class="border-b border-border bg-background/90 backdrop-blur-md lg:sticky lg:top-0 lg:z-30"
  >
    <div
      class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-3 gap-y-2 px-3 py-2 sm:px-6 sm:py-2.5 lg:flex-nowrap lg:justify-start"
    >
      <AppLink
        href={buildChannelNavUrl("/", channel)}
        aria-current={activeNav === "home" ? "page" : undefined}
        class="order-1 inline-flex shrink-0 items-center gap-2 text-base font-semibold tracking-tight text-foreground transition-opacity hover:opacity-80 focus-visible:rounded-sm focus-visible:outline-offset-2"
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
        <span lang="en">{i18n.t.siteName}</span>
      </AppLink>

      <nav
        aria-label={nt.ariaLabel}
        class="order-3 flex w-full items-center gap-0.5 overflow-x-auto border-t border-border-subtle pt-1.5 sm:gap-1 lg:order-2 lg:ms-4 lg:w-auto lg:border-t-0 lg:pt-0"
      >
        {#each mainNav as [id, href, label, Icon, title] (id)}
          <AppLink
            {href}
            prefetch
            aria-current={activeNav === id ? "page" : undefined}
            {title}
            class={cn(
              "inline-flex min-h-8 shrink-0 items-center gap-1 border-b-2 px-1.5 py-1 text-xs transition-colors focus-visible:rounded-sm focus-visible:outline-offset-2 sm:gap-1.5 sm:px-2.5 sm:text-sm",
              activeNav === id
                ? "border-primary font-semibold text-foreground"
                : "border-transparent font-medium text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon class="size-3.5 sm:size-4" aria-hidden="true" />
            <span>{label}</span>
          </AppLink>
        {/each}

        <span class="mx-0.5 h-4 w-px shrink-0 bg-border sm:mx-1" aria-hidden="true"></span>

        <AppLink
          href={buildChannelNavUrl("/changelog", channel, navLocale)}
          prefetch
          aria-current={activeNav === "changelog" ? "page" : undefined}
          class={cn(
            "inline-flex h-7 shrink-0 items-center gap-1 rounded-full border px-2 text-xs transition-colors focus-visible:outline-offset-2 sm:gap-1.5 sm:px-2.5",
            activeNav === "changelog"
              ? "border-primary/40 bg-accent font-semibold text-accent-foreground"
              : "border-border bg-surface-subtle font-medium text-muted-foreground hover:border-primary/40 hover:bg-muted hover:text-foreground",
          )}
        >
          <FileDiff class="size-3.5" aria-hidden="true" />
          <span>{nt.changelog}</span>
        </AppLink>
      </nav>

      <div
        class="order-2 flex shrink-0 flex-wrap items-center gap-1.5 sm:gap-2 lg:order-3 lg:ms-auto lg:flex-nowrap"
      >
        <div
          role="group"
          aria-label={nt.channelGroupLabel}
          class={cn(
            "inline-flex h-8 items-center rounded-lg border border-border bg-surface-subtle text-xs",
            bundle.has_beta ? "gap-0.5 p-0.5" : "px-2.5 font-medium text-foreground",
          )}
        >
          {#if bundle.has_beta}
            {#each [["REL", bundle.latest_rel], ["BETA", bundle.latest_beta]] as const as [chId, ver] (chId)}
              {const disabled = $derived(requiresDialogue && !channelHasDialogue(bundle, chId))}
              {const active = $derived(channelSelected && channel === chId && !disabled)}
              <button
                type="button"
                aria-pressed={active}
                {disabled}
                title={disabled ? unavailableTip(chId) : undefined}
                onclick={() => {
                  if (!disabled && (!channelSelected || channel !== chId)) onChannelSwitch(chId);
                }}
                class={cn(
                  "inline-flex h-full items-center rounded-md border px-2 transition-colors",
                  disabled
                    ? "cursor-not-allowed border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground"
                    : active
                      ? chId === "BETA"
                        ? "border-beta-channel-border bg-beta-channel font-semibold text-beta-channel-foreground"
                        : "border-transparent bg-primary font-semibold text-primary-foreground"
                      : "border-transparent text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {@render channelPillLabel(i18n.t.channels[chId], ver)}
              </button>
            {/each}
          {:else}
            {@render channelPillLabel(i18n.t.channels.REL, bundle.latest_rel)}
          {/if}
        </div>

        <Button
          variant="outline"
          size="sm"
          class="h-8"
          onclick={i18n.toggle}
          aria-label={i18n.t.controls.langSwitchAriaLabel}
        >
          <Languages class="size-4" aria-hidden="true" />
          <span class="inline-flex items-baseline gap-1">
            <span lang="en">EN</span><span lang="en" aria-hidden="true">/</span><span
              lang="zh-Hans"
            >
              中文
            </span>
          </span>
        </Button>

        <Button
          variant="outline"
          size="icon"
          onclick={toggleTheme}
          aria-label={themeLabel}
          title={themeLabel}
        >
          {#if isDark}
            <Sun class="size-4" aria-hidden="true" />
          {:else}
            <Moon class="size-4" aria-hidden="true" />
          {/if}
        </Button>
      </div>
    </div>
  </header>

  <main
    id="main-content"
    tabindex="-1"
    class="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 px-4 pt-5 pb-16 focus:outline-none sm:px-6 sm:pb-10"
  >
    {@render children()}
  </main>

  <footer class="border-t border-border bg-card">
    <div class="mx-auto flex max-w-6xl flex-col gap-2.5 px-4 py-4 sm:px-6">
      <div
        class="flex flex-col gap-2 border-b border-border-subtle pb-3 text-xs lg:flex-row lg:items-center lg:justify-between"
      >
        <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span lang="en" class="font-semibold text-foreground">{i18n.t.siteName}</span>
          <span class="text-muted-foreground" aria-hidden="true">·</span>
          <span class="inline-flex flex-wrap items-center text-muted-foreground">
            {#if attrPrefix}<span class="whitespace-pre-wrap">{attrPrefix}</span>{/if}
            <a
              href={PROJECT_LINKS.leakflowUrl}
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex min-h-6 items-center font-mono font-medium text-foreground underline decoration-border underline-offset-4 transition-colors hover:text-primary hover:decoration-primary focus-visible:rounded-sm focus-visible:outline-offset-2"
            >
              <span lang="en">{PROJECT_LINKS.leakflowHandle}</span>
            </a>
            {#if attrSuffix}<span class="whitespace-pre-wrap">{attrSuffix}</span>{/if}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          {#each footerLinks as [href, Icon, label, labelLang, badge] (href)}
            <a
              {href}
              target="_blank"
              rel="noopener noreferrer"
              class="group inline-flex min-h-7 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-foreground transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-offset-2"
            >
              <Icon
                class="size-3.5 shrink-0 text-muted-foreground transition-colors group-hover:text-primary"
                aria-hidden="true"
              />
              <span lang={labelLang}>{label}</span>
              <span lang="en" class="archival-code bg-card py-0.5 leading-none">{badge}</span>
            </a>
          {/each}
        </div>
      </div>

      <div
        class="flex flex-col gap-1.5 rounded-lg border border-border-subtle bg-surface-subtle px-3.5 py-2 text-xs leading-relaxed text-muted-foreground"
      >
        {#each [[ft.disclaimerPrefix, ft.disclaimerBody], [ft.humanOnlyPrefix, ft.humanOnlyBody]] as [prefix, body], i (i)}
          <p class={i > 0 ? "border-t border-border-subtle pt-1.5" : undefined}>
            <strong class="font-semibold text-foreground">{prefix}</strong>{prefixSep}{body}
          </p>
        {/each}
      </div>

      <dl
        class="grid grid-cols-1 gap-y-1 text-xs sm:grid-cols-[auto_1fr] sm:items-baseline sm:gap-x-4 sm:gap-y-1"
      >
        <dt class="font-medium text-muted-foreground">{ft.sourcesLabel}</dt>
        <dd class="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-muted-foreground">
          {#each sources as src, index (src.id)}
            {#if index > 0}<span class="text-border" aria-hidden="true">·</span>{/if}
            <a
              href={src.url}
              target="_blank"
              rel="noopener noreferrer"
              class="group inline-flex items-baseline gap-1 text-foreground transition-colors hover:text-primary focus-visible:rounded-sm focus-visible:outline-offset-2"
            >
              <span
                lang="en"
                class="underline decoration-border underline-offset-4 transition-colors group-hover:decoration-primary"
              >
                {src.name}
              </span>
              <span class="text-muted-foreground">({ft.sourceScopes[src.id]})</span>
            </a>
          {/each}
        </dd>

        <dt class="pt-1 font-medium text-muted-foreground sm:pt-0">{ft.bundleLabel}</dt>
        <dd
          class="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-muted-foreground"
        >
          {#if bundle.dev_mode}
            <StatusBadge tone="beta" lang="en" mono class="rounded-md px-1.5 py-0.5 font-semibold">
              DEV
            </StatusBadge>
          {/if}
          <span lang="en" title={manifestShaTooltip} class="archival-code rounded-md py-0.5">
            {bundle.short_sha}
          </span>
          <time datetime={bundle.built_at_utc} title={manifestShaTooltip}>
            {i18n.fmt(ft.provenanceUpdatedAt, { time: formattedBuiltAt })}
          </time>
        </dd>
      </dl>
    </div>
  </footer>

  <BackToTop />
</div>
