<script lang="ts">
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import type { Attachment } from "svelte/attachments";

  import { getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  let visible = $state(false);
  let buttonEl: HTMLButtonElement | null = null;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));

  const observeTopSentinel: Attachment<HTMLDivElement> = (sentinel) => {
    if (typeof IntersectionObserver === "undefined") {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries.at(-1);
        if (!entry) {
          return;
        }
        const nextVisible = !entry.isIntersecting;
        if (!nextVisible && buttonEl !== null && document.activeElement === buttonEl) {
          document.getElementById("main-content")?.focus({ preventScroll: true });
        }
        visible = nextVisible;
      },
      { threshold: 0 },
    );
    observer.observe(sentinel);
    return () => {
      observer.disconnect();
    };
  };

  function scrollToTop(): void {
    if (typeof window === "undefined") {
      return;
    }
    const prefersReducedMotion =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({ top: 0, behavior: prefersReducedMotion ? "auto" : "smooth" });
  }
</script>

<div
  {@attach observeTopSentinel}
  aria-hidden="true"
  class="pointer-events-none absolute top-0 left-0 h-[min(640px,100%)] w-px"
></div>

<button
  bind:this={buttonEl}
  type="button"
  tabindex={visible ? 0 : -1}
  aria-hidden={!visible}
  aria-label={t.controls.backToTop}
  title={t.controls.backToTop}
  onclick={scrollToTop}
  class={cn(
    "fixed right-4 bottom-5 z-30 inline-flex size-11 items-center justify-center rounded-full border border-border bg-card/95 text-foreground shadow-md backdrop-blur-sm hover:border-primary/50 hover:bg-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-safe:transition-[opacity,transform,visibility] motion-safe:duration-200 sm:right-6 sm:bottom-6",
    visible
      ? "visible translate-y-0 opacity-100"
      : "pointer-events-none invisible opacity-0 motion-safe:translate-y-2",
  )}
>
  <ArrowUp class="size-5" aria-hidden="true" />
</button>
