<script lang="ts">
  import CodeXml from "@lucide/svelte/icons/code-xml";
  import Languages from "@lucide/svelte/icons/languages";
  import Send from "@lucide/svelte/icons/send";
  import type { Snippet } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import brandIconUrl from "@/assets/brand-icon.png";
  import { AppLink } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { BundleInfo } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { PROJECT_LINKS as L } from "@/lib/project.ts";
  import * as su from "@/lib/search-url.ts";
  import { visibleDataSources } from "@/lib/sources.ts";
  import { theme, toggleTheme } from "@/lib/theme.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  const EXT = { target: "_blank", rel: "noopener noreferrer" } as const;
  const LOGO = { src: brandIconUrl, alt: "", width: 28, height: 28, decoding: "async" } as const;
  const SKIP_C =
    "sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring";
  const BRAND_C =
    "order-1 inline-flex shrink-0 items-center gap-2 text-base font-semibold tracking-tight text-foreground transition-opacity hover:opacity-80 focus-visible:rounded-sm focus-visible:outline-offset-2";
  const NAV_C =
    "order-3 flex w-full items-center gap-0.5 overflow-x-auto border-t border-border-subtle pt-1.5 sm:gap-1 lg:order-2 lg:ms-4 lg:w-auto lg:border-t-0 lg:pt-0";
  const FTR_A =
    "ui-btn group h-auto min-h-7 border-border py-0.5 hover:border-primary/50 hover:text-primary focus-visible:outline-offset-2";
  const TOP_BASE =
    "fixed right-4 bottom-5 z-30 inline-flex size-11 items-center justify-center rounded-full border border-border bg-card/95 text-foreground shadow-md backdrop-blur-sm hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-offset-2 motion-safe:transition-[opacity,transform,visibility] motion-safe:duration-200 sm:right-6 sm:bottom-6";
  const tip = (s: string) => ({ "aria-label": s, title: s });

  let p: {
    bundle: BundleInfo;
    channel: su.Channel;
    channelSelected?: boolean;
    locale?: su.Locale;
    activeNav: "home" | "excel" | "text" | "dialogue" | "changelog" | "none";
    requiresDialogue?: boolean;
    onChannelSwitch: (next: su.Channel) => void;
    children: Snippet;
  } = $props();
  let topVisible = $state(false);
  let topBtn: HTMLButtonElement | null = null;
  const nt = $derived(i18n.t.nav);
  const ft = $derived(i18n.t.footer);
  const ct = $derived(i18n.t.controls);
  const isEn = $derived(i18n.lang === "en");
  const chSel = $derived(p.channelSelected ?? true);
  const navLoc = $derived<su.Locale>(p.locale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"));
  const isDark = $derived(theme.resolved === "dark");
  const ThemeIcon = $derived(isDark ? Ic.Sun : Ic.Moon);
  const hasDlg = $derived(su.channelHasDialogue(p.bundle, p.channel));
  const navUrl = (path: string, ch = p.channel) =>
    su.buildChannelNavUrl(path, ch, navLoc, { allowBetaDialogue: p.bundle.has_beta_dialogue });
  const unavailTip = (ch: su.Channel) =>
    i18n.fmt(nt.dialogueUnavailableTooltip, { channel: i18n.t.channels[ch] });
  const dlgCh = $derived<su.Channel>(
    hasDlg ? p.channel : p.channel === "REL" && p.bundle.has_beta_dialogue ? "BETA" : "REL",
  );
  const mainNav = $derived([
    ["excel", navUrl("/excel"), nt.excel, Ic.Table2, undefined],
    ["text", navUrl("/text"), nt.text, Ic.Search, undefined],
    [
      "dialogue",
      navUrl("/dialogue", dlgCh),
      nt.dialogue,
      Ic.MessagesSquare,
      hasDlg ? undefined : unavailTip(p.channel),
    ],
  ] as const);
  const footerLinks = $derived([
    [L.telegramUrl, Send, ft.releaseChannelLabel, L.telegramHandle, undefined],
    [L.githubUrl, CodeXml, ft.githubLabel, L.licenseName, "en"],
    [L.bundleDownloadUrl, Ic.Download, ft.bundleDownloadLabel, L.bundleFormatLabel, undefined],
  ] as const);
  const [attrPrefix = "", attrSuffix = ""] = $derived(ft.projectAttribution.split("{project}"));
  const manifestTip = $derived(i18n.fmt(ft.manifestShaTooltip, { sha: p.bundle.manifest_sha256 }));
  const builtAt = $derived(
    Number.isNaN(Date.parse(p.bundle.built_at_utc))
      ? p.bundle.built_at_utc
      : new Intl.DateTimeFormat(i18n.lang, {
          dateStyle: "medium",
          timeStyle: "short",
          timeZone: "UTC",
        }).format(new Date(p.bundle.built_at_utc)),
  );
  const observeTop: Attachment<HTMLDivElement> = (el) => {
    if (typeof IntersectionObserver === "undefined") return;
    const obs = new IntersectionObserver((es) => {
      const e = es.at(-1);
      if (!e) return;
      if (e.isIntersecting && topBtn && document.activeElement === topBtn)
        document.getElementById("main-content")?.focus({ preventScroll: true });
      topVisible = !e.isIntersecting;
    });
    obs.observe(el);
    return () => obs.disconnect();
  };
  const scrollToTop = () =>
    typeof window !== "undefined" &&
    window.scrollTo({
      top: 0,
      behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
  const chBtnA = (id: su.Channel) => {
    const disabled = Boolean(p.requiresDialogue) && !su.channelHasDialogue(p.bundle, id);
    const active = chSel && p.channel === id && !disabled;
    return {
      type: "button" as const,
      "aria-pressed": active,
      disabled,
      title: disabled ? unavailTip(id) : undefined,
      "data-active": active && id === "REL" ? "" : undefined,
      onclick: () => !disabled && (!chSel || p.channel !== id) && p.onChannelSwitch(id),
      class: cn(
        "ui-toggle-chip h-full px-2",
        active
          ? id === "BETA" &&
              "border-beta-channel-border bg-beta-channel font-semibold text-beta-channel-foreground hover:bg-beta-channel"
          : "border-transparent bg-transparent text-muted-foreground hover:text-foreground",
      ),
    };
  };
</script>

{#snippet chLabel(name: string, ver: string | null)}
  <span class="inline-flex items-baseline gap-1">
    <span lang={isEn ? "en" : undefined} class={isEn ? "font-mono" : ""}>{name}</span>
    {#if ver}<span lang="en" class="font-mono">{ver}</span>{/if}
  </span>
{/snippet}

<div class="relative flex min-h-screen flex-col bg-background text-foreground">
  <a href="#main-content" class={SKIP_C}>{nt.skipToContent}</a>
  <header
    class="border-b border-border bg-background/90 backdrop-blur-md lg:sticky lg:top-0 lg:z-30"
  >
    <div
      class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-3 gap-y-2 px-3 py-2 sm:px-6 sm:py-2.5 lg:flex-nowrap lg:justify-start"
    >
      <AppLink
        href={navUrl("/")}
        aria-current={p.activeNav === "home" ? "page" : undefined}
        class={BRAND_C}
      >
        <img {...LOGO} aria-hidden="true" class="size-7 shrink-0 object-contain" />
        <span lang="en">{i18n.t.siteName}</span>
      </AppLink>
      <nav aria-label={nt.ariaLabel} class={NAV_C}>
        {#each mainNav as [id, href, label, Icon, title] (id)}
          <AppLink
            {href}
            prefetch
            {title}
            aria-current={p.activeNav === id ? "page" : undefined}
            data-active={p.activeNav === id ? "" : undefined}
            class="ui-tab min-h-8 gap-1 px-1.5 py-1 text-xs sm:gap-1.5 sm:px-2.5 sm:text-sm"
          >
            <Icon class="size-3.5 sm:size-4" />{label}
          </AppLink>
        {/each}
        <span class="mx-0.5 h-4 w-px shrink-0 bg-border sm:mx-1" aria-hidden="true"></span>
        <AppLink
          href={navUrl("/changelog")}
          prefetch
          aria-current={p.activeNav === "changelog" ? "page" : undefined}
          class={cn(
            "ui-pill gap-1 px-2 focus-visible:outline-offset-2 sm:gap-1.5 sm:px-2.5",
            p.activeNav === "changelog"
              ? "border-primary/40 bg-accent font-semibold text-accent-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Ic.FileDiff class="size-3.5" />{nt.changelog}
        </AppLink>
      </nav>
      <div class="ui-row-sm order-2 shrink-0 sm:gap-2 lg:order-3 lg:ms-auto lg:flex-nowrap">
        <div
          role="group"
          aria-label={nt.channelGroupLabel}
          class={cn(
            "ui-seg h-8 text-xs",
            !p.bundle.has_beta && "px-2.5 font-medium text-foreground",
          )}
        >
          {#if p.bundle.has_beta}
            {#each [["REL", p.bundle.latest_rel], ["BETA", p.bundle.latest_beta]] as const as [id, ver] (id)}
              <button {...chBtnA(id)}>{@render chLabel(i18n.t.channels[id], ver)}</button>
            {/each}
          {:else}
            {@render chLabel(i18n.t.channels.REL, p.bundle.latest_rel)}
          {/if}
        </div>
        <button
          type="button"
          onclick={i18n.toggle}
          aria-label={ct.langSwitchAriaLabel}
          class="ui-btn"
        >
          <Languages class="size-4" />
          <span class="inline-flex items-baseline gap-1">
            <span lang="en">EN</span><span lang="en" aria-hidden="true">/</span><span
              lang="zh-Hans"
            >
              中文
            </span>
          </span>
        </button>
        <button
          type="button"
          data-size="icon"
          onclick={toggleTheme}
          {...tip(isDark ? ct.themeSwitchToLight : ct.themeSwitchToDark)}
          class="ui-btn"
        >
          <ThemeIcon class="size-4" />
        </button>
      </div>
    </div>
  </header>
  <main
    id="main-content"
    tabindex="-1"
    class="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 px-4 pt-5 pb-16 focus:outline-none sm:px-6 sm:pb-10"
  >
    {@render p.children()}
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
              href={L.leakflowUrl}
              {...EXT}
              lang="en"
              class="ui-link inline-flex min-h-6 items-center font-mono font-medium underline decoration-border underline-offset-4 hover:decoration-primary focus-visible:outline-offset-2"
            >
              {L.leakflowHandle}
            </a>
            {#if attrSuffix}<span class="whitespace-pre-wrap">{attrSuffix}</span>{/if}
          </span>
        </div>
        <div class="ui-row">
          {#each footerLinks as [href, Icon, label, badge, lang] (href)}
            <a {href} {...EXT} data-variant="subtle" class={FTR_A}>
              <Icon class="size-3.5 shrink-0 text-muted-foreground group-hover:text-primary" />
              <span {lang}>{label}</span>
              <span lang="en" class="archival-code bg-card py-0.5 leading-none">{badge}</span>
            </a>
          {/each}
        </div>
      </div>
      <div
        class="ui-panel-subtle flex flex-col gap-1.5 px-3.5 py-2 text-xs leading-relaxed text-muted-foreground"
      >
        {#each [0, 2] as nIdx, i (nIdx)}
          <p class={i > 0 ? "border-t border-border-subtle pt-1.5" : undefined}>
            <strong class="font-semibold text-foreground">{ft.notices[nIdx]}</strong>{isEn
              ? " "
              : ""}{ft.notices[nIdx + 1]}
          </p>
        {/each}
      </div>
      <dl
        class="grid grid-cols-1 gap-y-1 text-xs sm:grid-cols-[auto_1fr] sm:items-baseline sm:gap-x-4"
      >
        <dt class="ui-kicker">{ft.sourcesLabel}</dt>
        <dd class="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-muted-foreground">
          {#each visibleDataSources(p.bundle.has_beta) as src, i (src.id)}
            {#if i > 0}<span class="text-border" aria-hidden="true">·</span>{/if}
            <a
              href={src.url}
              {...EXT}
              class="ui-link group inline-flex items-baseline gap-1 hover:no-underline focus-visible:outline-offset-2"
            >
              <span
                lang="en"
                class="underline decoration-border underline-offset-4 group-hover:decoration-primary"
              >
                {src.name}
              </span>
              <span class="text-muted-foreground">({ft.sourceScopes[src.id]})</span>
            </a>
          {/each}
        </dd>
        <dt class="ui-kicker pt-1 sm:pt-0">{ft.bundleLabel}</dt>
        <dd class="ui-meta flex flex-wrap items-center gap-x-2 gap-y-1">
          {#if p.bundle.dev_mode}<span
              data-tone="beta"
              lang="en"
              class="ui-badge rounded-md font-mono font-semibold"
            >
              DEV
            </span>{/if}
          <span lang="en" title={manifestTip} class="archival-code rounded-md py-0.5">
            {p.bundle.short_sha}
          </span>
          <time datetime={p.bundle.built_at_utc} title={manifestTip}>
            {i18n.fmt(ft.provenanceUpdatedAt, { time: builtAt })}
          </time>
        </dd>
      </dl>
    </div>
  </footer>
  <div
    {@attach observeTop}
    aria-hidden="true"
    class="pointer-events-none absolute top-0 left-0 h-[min(640px,100%)] w-px"
  ></div>
  <button
    bind:this={topBtn}
    type="button"
    tabindex={topVisible ? 0 : -1}
    aria-hidden={!topVisible}
    {...tip(ct.backToTop)}
    onclick={scrollToTop}
    class={cn(
      TOP_BASE,
      topVisible
        ? "visible translate-y-0 opacity-100"
        : "pointer-events-none invisible opacity-0 motion-safe:translate-y-2",
    )}
  >
    <Ic.ArrowUp class="size-5" />
  </button>
</div>
