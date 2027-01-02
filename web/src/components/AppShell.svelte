<script lang="ts">
  import CodeXml from "@lucide/svelte/icons/code-xml";
  import Languages from "@lucide/svelte/icons/languages";
  import Send from "@lucide/svelte/icons/send";
  import { onDestroy, type Snippet } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import brandIconUrl from "@/assets/brand-icon.png";
  import {
    AnchoredPopover,
    AppLink,
    copyLive,
    DrawerDialog,
    drawerCloseBtn,
    SegmentedToggle,
  } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { BundleInfo } from "@/generated/types";
  import { i18n, type UiLang } from "@/lib/i18n.svelte.ts";
  import { PROJECT_LINKS as L } from "@/lib/project.ts";
  import * as su from "@/lib/search-url.ts";
  import { visibleDataSources } from "@/lib/sources.ts";
  import { theme, toggleTheme } from "@/lib/theme.svelte.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type DisabledChannelHint = Readonly<{ channel: su.Channel; message: string }>;
  const EXT = { target: "_blank", rel: "noopener noreferrer" } as const;
  const LOGO = { src: brandIconUrl, alt: "", width: 28, height: 28, decoding: "async" } as const;
  const SKIP_C =
    "sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring";
  const BRAND_C =
    "inline-flex min-w-0 shrink items-center gap-1 text-[13px] font-semibold tracking-tight text-foreground transition-opacity hover:opacity-80 focus-visible:rounded-sm focus-visible:outline-offset-2 min-[360px]:gap-1.5 min-[360px]:text-sm sm:gap-2 sm:text-base";
  const FTR_A =
    "ui-btn group h-auto min-h-7 border-border py-0.5 hover:border-primary/50 hover:text-primary focus-visible:outline-offset-2";
  const TOP_BASE =
    "ui-fab-bottom fixed right-4 z-30 inline-flex size-11 items-center justify-center rounded-full border border-control-border bg-card/95 text-foreground shadow-md backdrop-blur-sm hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-offset-2 motion-safe:transition-[opacity,transform,visibility] motion-safe:duration-200 sm:right-6";
  const tip = (s: string) => ({ "aria-label": s, title: s });
  const LANG_OPTS = [
    { value: "en" as UiLang, label: "EN", lang: "en" },
    { value: "zh-Hans" as UiLang, label: "中文", lang: "zh-Hans" },
  ] as const;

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
  let footerVisible = $state(false);
  let isDesktop = $state(false);
  let headerHidden = $state(false);
  let headerH = $state(52);
  let menuOpen = $state(false);
  let topBtn: HTMLButtonElement | null = null;
  let chUnavailPop = $state<AnchoredPopover<DisabledChannelHint> | undefined>();
  const shaCopy = new ClipboardCopy();
  onDestroy(() => shaCopy.dispose());

  const nt = $derived(i18n.t.nav);
  const ft = $derived(i18n.t.footer);
  const ct = $derived(i18n.t.controls);
  const cm = $derived(i18n.t.common);
  const isEn = $derived(i18n.lang === "en");
  const chSel = $derived(p.channelSelected ?? true);
  const navLoc = $derived<su.Locale>(p.locale ?? (i18n.lang === "zh-Hans" ? "CHS" : "EN"));
  const isDark = $derived(theme.resolved === "dark");
  const ThemeIcon = $derived(isDark ? Ic.Sun : Ic.Moon);
  const hasDlg = $derived(su.channelHasDialogue(p.bundle, p.channel));
  const shaCopied = $derived(shaCopy.isCopied("sha"));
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
  const drawerNav = $derived([
    ...mainNav,
    ["changelog", navUrl("/changelog"), nt.changelog, Ic.FileDiff, undefined],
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
  const showBackToTop = $derived(
    topVisible && (isDesktop || (!headerHidden && !footerVisible && !menuOpen)),
  );

  $effect(() => {
    if (
      !showBackToTop &&
      topBtn &&
      typeof document !== "undefined" &&
      document.activeElement === topBtn
    )
      document.getElementById("main-content")?.focus({ preventScroll: true });
  });

  $effect(() => {
    if (typeof document === "undefined") return;
    const root = document.documentElement.style;
    if (isDesktop) {
      root.removeProperty("--sticky-header-offset");
    } else {
      const off = headerHidden && !menuOpen ? 0 : headerH;
      root.setProperty("--sticky-header-offset", `${off}px`);
    }
    return () => root.removeProperty("--sticky-header-offset");
  });

  const trackHeader: Attachment<HTMLElement> = (el) => {
    if (typeof window === "undefined") return;
    const mq = window.matchMedia?.("(min-width: 64rem)") ?? null;
    isDesktop = mq?.matches ?? false;
    headerH = el.offsetHeight || 52;
    let lastY = Math.max(0, window.scrollY);
    let accum = 0;
    const onScroll = () => {
      if (mq?.matches) {
        headerHidden = false;
        lastY = Math.max(0, window.scrollY);
        accum = 0;
        return;
      }
      const y = Math.max(0, window.scrollY);
      const dy = y - lastY;
      lastY = y;
      if (y <= 24) {
        headerHidden = false;
        accum = 0;
      } else if (dy > 0) {
        accum = accum > 0 ? accum + dy : dy;
        if (y > 64 && accum > 12) headerHidden = true;
      } else if (dy < 0) {
        accum = accum < 0 ? accum + dy : dy;
        if (accum < -8) headerHidden = false;
      }
    };
    const onMq = (e: MediaQueryListEvent) => {
      isDesktop = e.matches;
      if (e.matches) headerHidden = false;
    };
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            const h = el.offsetHeight;
            if (h > 0) headerH = h;
          })
        : null;
    ro?.observe(el);
    window.addEventListener("scroll", onScroll, { passive: true });
    mq?.addEventListener("change", onMq);
    return () => {
      window.removeEventListener("scroll", onScroll);
      mq?.removeEventListener("change", onMq);
      ro?.disconnect();
    };
  };

  const observeTop: Attachment<HTMLDivElement> = (el) => {
    if (typeof IntersectionObserver === "undefined") return;
    const obs = new IntersectionObserver((es) => {
      const e = es.at(-1);
      if (e) topVisible = !e.isIntersecting;
    });
    obs.observe(el);
    return () => obs.disconnect();
  };

  const observeFooter: Attachment<HTMLElement> = (el) => {
    if (typeof IntersectionObserver === "undefined") return;
    const obs = new IntersectionObserver((es) => {
      const e = es.at(-1);
      if (e) footerVisible = e.isIntersecting;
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
    const msg = disabled ? unavailTip(id) : undefined;
    return {
      type: "button" as const,
      "aria-pressed": disabled ? undefined : active,
      "aria-disabled": disabled ? ("true" as const) : undefined,
      title: msg,
      "data-active": active && id === "REL" ? "" : undefined,
      onclick: (e: MouseEvent & { currentTarget: HTMLButtonElement }) => {
        if (disabled) {
          chUnavailPop?.open(
            e.currentTarget,
            { channel: id, message: unavailTip(id) },
            e.detail === 0,
          );
          return;
        }
        if (!chSel || p.channel !== id) p.onChannelSwitch(id);
      },
      class: cn(
        "ui-toggle-chip h-full gap-1 px-1 text-[11px] whitespace-nowrap min-[360px]:px-2 sm:text-xs",
        active
          ? id === "BETA" &&
              "border-beta-channel-border bg-beta-channel font-semibold text-beta-channel-foreground hover:bg-beta-channel"
          : !disabled &&
              "border-transparent bg-transparent text-muted-foreground hover:text-foreground",
      ),
    };
  };
</script>

{#snippet chLabel(name: string, ver: string | null)}
  <span class="inline-flex items-baseline gap-0.5 sm:gap-1">
    <span lang={isEn ? "en" : undefined} class={isEn ? "font-mono" : ""}>{name}</span>
    {#if ver}<span lang="en" class="font-mono">{ver}</span>{/if}
  </span>
{/snippet}

<div class="relative flex min-h-dvh flex-col bg-background text-foreground">
  {@render copyLive(shaCopy)}
  <a href="#main-content" class={SKIP_C}>{nt.skipToContent}</a>
  <header
    {@attach trackHeader}
    class={cn(
      "sticky top-0 z-30 border-b border-border bg-background/90 backdrop-blur-md motion-safe:transition-transform motion-safe:duration-200",
      headerHidden && !menuOpen ? "-translate-y-full lg:translate-y-0" : "translate-y-0",
    )}
  >
    <div
      class="mx-auto flex max-w-6xl items-center justify-between gap-1 px-2 py-1.5 min-[360px]:gap-1.5 min-[360px]:px-3 sm:gap-3 sm:px-6 lg:justify-start lg:py-2.5"
    >
      <AppLink
        href={navUrl("/")}
        aria-current={p.activeNav === "home" ? "page" : undefined}
        class={BRAND_C}
      >
        <img {...LOGO} aria-hidden="true" class="size-6 shrink-0 object-contain sm:size-7" />
        <span lang="en" class="truncate">{i18n.t.siteName}</span>
      </AppLink>
      <nav aria-label={nt.ariaLabel} class="hidden lg:ms-4 lg:flex lg:items-center lg:gap-1">
        {#each mainNav as [id, href, label, Icon, title] (id)}
          <AppLink
            {href}
            prefetch
            {title}
            aria-current={p.activeNav === id ? "page" : undefined}
            data-active={p.activeNav === id ? "" : undefined}
            class="ui-tab min-h-8 gap-1.5 px-2.5 py-1 text-sm"
          >
            <Icon class="size-4" />{label}
          </AppLink>
        {/each}
        <span class="mx-1 h-4 w-px shrink-0 bg-border" aria-hidden="true"></span>
        <AppLink
          href={navUrl("/changelog")}
          prefetch
          aria-current={p.activeNav === "changelog" ? "page" : undefined}
          class={cn(
            "ui-pill gap-1.5 px-2.5 focus-visible:outline-offset-2",
            p.activeNav === "changelog"
              ? "border-primary/40 bg-accent font-semibold text-accent-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Ic.FileDiff class="size-3.5" />{nt.changelog}
        </AppLink>
      </nav>
      <div class="flex shrink-0 items-center gap-1 min-[360px]:gap-1.5 sm:gap-2 lg:ms-auto">
        <div
          role="group"
          aria-label={nt.channelGroupLabel}
          class={cn(
            "ui-seg h-auto min-h-9 items-stretch text-[11px] sm:text-xs lg:h-8 lg:min-h-8",
            !p.bundle.has_beta && "items-center px-2.5 font-medium text-foreground",
          )}
        >
          {#if p.bundle.has_beta}
            {#each
              [
                ["REL", p.bundle.latest_rel],
                ["BETA", p.bundle.latest_beta],
              ] as const as [id, ver], idx (id)
            }
              {#if idx > 0 && !chSel}
                <span
                  class="my-1.5 w-px self-stretch bg-control-border/70"
                  aria-hidden="true"
                ></span>
              {/if}
              <button {...chBtnA(id)}>{@render chLabel(i18n.t.channels[id], ver)}</button>
            {/each}
          {:else}
            {@render chLabel(i18n.t.channels.REL, p.bundle.latest_rel)}
          {/if}
        </div>
        <button
          type="button"
          onclick={() => void i18n.toggle()}
          aria-label={ct.langSwitchAriaLabel}
          class="ui-btn hidden lg:inline-flex"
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
          class="ui-btn hidden lg:inline-flex"
        >
          <ThemeIcon class="size-4" />
        </button>
        <button
          type="button"
          data-size="icon"
          aria-label={nt.menuOpen}
          title={nt.menuOpen}
          aria-expanded={menuOpen}
          aria-controls="mobile-nav-drawer"
          onclick={() => (menuOpen = true)}
          class="ui-btn size-10 shrink-0 min-[360px]:size-11 lg:hidden"
        >
          <Ic.Menu class="size-5" />
        </button>
      </div>
    </div>
  </header>
  <AnchoredPopover
    bind:this={chUnavailPop}
    align="end"
    showClose
    title={(t: DisabledChannelHint) =>
      i18n.fmt(nt.channelUnavailableTitle, { channel: i18n.t.channels[t.channel] })
    }
    ariaLabel={(t: DisabledChannelHint) => t.message}
    class="w-64 p-3 text-xs"
  >
    {#snippet children(t: DisabledChannelHint)}
      <p class="leading-relaxed text-muted-foreground">{t.message}</p>
    {/snippet}
  </AnchoredPopover>
  <DrawerDialog
    open={menuOpen}
    onClose={() => (menuOpen = false)}
    closeAboveMedia="(min-width: 64rem)"
    ariaLabelledBy="mobile-nav-title"
    class="sm:max-w-sm"
  >
    {#if menuOpen}
      <div id="mobile-nav-drawer" class="flex min-h-0 flex-1 flex-col">
        <div class="ui-drawer-hdr items-center">
          <div class="flex min-w-0 items-center gap-2">
            <img {...LOGO} aria-hidden="true" class="size-7 shrink-0 object-contain" />
            <h2 id="mobile-nav-title" lang="en" class="ui-h2 truncate">{i18n.t.siteName}</h2>
          </div>
          {@render drawerCloseBtn(nt.menuClose)}
        </div>
        <div class="ui-drawer-body flex flex-col gap-5">
          <nav aria-label={nt.ariaLabel} class="flex flex-col gap-1">
            {#each drawerNav as [id, href, label, Icon, note] (id)}
              {const active = $derived(p.activeNav === id)}
              <AppLink
                {href}
                prefetch
                aria-current={active ? "page" : undefined}
                onclick={() => (menuOpen = false)}
                class={cn(
                  "flex min-h-11 items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                  active
                    ? "bg-accent font-semibold text-accent-foreground"
                    : "text-foreground hover:bg-surface-subtle",
                )}
              >
                <Icon class="size-4 shrink-0" />
                <span class="flex min-w-0 flex-1 flex-col">
                  <span>{label}</span>
                  {#if note}
                    <span class="text-xs font-normal text-muted-foreground">
                      {note}
                    </span>
                  {/if}
                </span>
                <Ic.ChevronRight class="size-4 shrink-0 text-muted-foreground" />
              </AppLink>
            {/each}
          </nav>
          <div class="flex flex-col gap-3 border-t border-border-subtle pt-4">
            <div class="flex items-center justify-between gap-3">
              <span class="ui-kicker flex items-center gap-1.5">
                <Languages class="size-3.5" />{nt.languageLabel}
              </span>
              <SegmentedToggle
                options={LANG_OPTS}
                value={i18n.lang}
                onSelect={(next) => void i18n.setLang(next)}
                ariaLabel={ct.langSwitchAriaLabel}
                size="responsive"
              />
            </div>
            <div class="flex items-center justify-between gap-3">
              <span class="ui-kicker flex items-center gap-1.5">
                <ThemeIcon class="size-3.5" />{nt.themeLabel}
              </span>
              <button
                type="button"
                onclick={toggleTheme}
                aria-label={isDark ? ct.themeSwitchToLight : ct.themeSwitchToDark}
                class="ui-btn px-3"
              >
                <ThemeIcon class="size-4" />
                <span>{isDark ? nt.themeDark : nt.themeLight}</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    {/if}
  </DrawerDialog>
  <main
    id="main-content"
    tabindex="-1"
    class="mx-auto flex min-h-[60dvh] w-full max-w-6xl flex-1 flex-col gap-5 px-4 pt-5 pb-16 focus:outline-none sm:px-6 sm:pb-10"
  >
    {@render p.children()}
  </main>
  <footer {@attach observeFooter} class="border-t border-border bg-card">
    <div
      class="ui-footer-pad mx-auto flex max-w-6xl flex-col gap-2 px-4 pt-3 sm:gap-2.5 sm:px-6 sm:pt-4"
    >
      <div
        class="flex flex-col gap-2 border-b border-border-subtle pb-2.5 text-xs sm:pb-3 lg:flex-row lg:items-center lg:justify-between"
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
        class="ui-panel-subtle flex flex-col gap-1.5 px-3 py-2 text-xs leading-relaxed text-muted-foreground sm:px-3.5"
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
        <dd
          class="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5 text-muted-foreground sm:gap-x-2 sm:gap-y-1"
        >
          {#each visibleDataSources(p.bundle.has_beta) as src, i (src.id)}
            {#if i > 0}<span class="hidden text-border sm:inline" aria-hidden="true">·</span>{/if}
            <a
              href={src.url}
              {...EXT}
              class="ui-link ui-hit-expand group inline-flex min-h-6 items-baseline gap-1 py-1 hover:no-underline focus-visible:outline-offset-2"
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
          {#if p.bundle.dev_mode}
            <span data-tone="beta" lang="en" class="ui-badge rounded-md font-mono font-semibold">
              DEV
            </span>
          {/if}
          <button
            type="button"
            lang="en"
            title={shaCopied ? cm.copiedSha : manifestTip}
            aria-label={shaCopied ? cm.copiedSha : cm.copySha}
            onclick={() => void shaCopy.copy("sha", p.bundle.manifest_sha256)}
            class="archival-code ui-hit-expand inline-flex min-h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 transition-colors hover:border-primary/50 hover:text-primary"
          >
            {#if shaCopied}
              <Ic.Check class="size-3 shrink-0 text-diff-add-foreground" />
              <span class="font-sans text-diff-add-foreground">{cm.copiedSha}</span>
            {:else}
              <span>{p.bundle.short_sha}</span>
              <Ic.Copy class="size-3 shrink-0 opacity-70" />
            {/if}
          </button>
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
    tabindex={showBackToTop ? 0 : -1}
    aria-hidden={!showBackToTop}
    {...tip(ct.backToTop)}
    onclick={scrollToTop}
    class={cn(
      TOP_BASE,
      showBackToTop
        ? "visible translate-y-0 opacity-100"
        : "pointer-events-none invisible opacity-0 motion-safe:translate-y-2",
    )}
  >
    <Ic.ArrowUp class="size-5" />
  </button>
</div>
