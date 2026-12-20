<script lang="ts">
  import { config, router } from "@inertiajs/svelte";
  import type { Snippet } from "svelte";
  import type { HTMLAnchorAttributes } from "svelte/elements";

  import { shouldInterceptLinkClick } from "@/lib/app-link.ts";

  interface Props extends Omit<HTMLAnchorAttributes, "href"> {
    href: string;
    prefetch?: boolean;
    replace?: boolean;
    preserveScroll?: boolean;
    preserveState?: boolean;
    children?: Snippet;
  }

  let {
    href,
    prefetch = false,
    replace = false,
    preserveScroll = false,
    preserveState = false,
    onclick,
    onmouseenter,
    onmouseleave,
    children,
    ...rest
  }: Props = $props();

  let inFlightCount = $state(0);
  let hoverTimeout: ReturnType<typeof setTimeout> | undefined;

  function clearHoverTimeout(): void {
    if (hoverTimeout !== undefined) {
      clearTimeout(hoverTimeout);
      hoverTimeout = undefined;
    }
  }

  $effect(() => {
    void href;
    void prefetch;
    return () => {
      clearHoverTimeout();
    };
  });

  function triggerPrefetch(): void {
    const targetHref = href;
    router.prefetch(
      targetHref,
      {
        method: "get",
        replace,
        preserveScroll,
        preserveState,
      },
      { cacheFor: config.get("prefetch.cacheFor") },
    );
  }

  function handleMouseEnter(
    event: MouseEvent & { currentTarget: EventTarget & HTMLAnchorElement },
  ): void {
    onmouseenter?.(event);
    if (!prefetch) {
      return;
    }
    clearHoverTimeout();
    const delay = config.get("prefetch.hoverDelay");
    hoverTimeout = setTimeout(() => {
      hoverTimeout = undefined;
      triggerPrefetch();
    }, delay);
  }

  function handleMouseLeave(
    event: MouseEvent & { currentTarget: EventTarget & HTMLAnchorElement },
  ): void {
    clearHoverTimeout();
    onmouseleave?.(event);
  }

  function handleClick(
    event: MouseEvent & { currentTarget: EventTarget & HTMLAnchorElement },
  ): void {
    clearHoverTimeout();
    onclick?.(event);
    if (!shouldInterceptLinkClick(event)) {
      return;
    }
    event.preventDefault();
    router.visit(href, {
      method: "get",
      replace,
      preserveScroll,
      preserveState,
      onStart: () => {
        inFlightCount += 1;
      },
      onFinish: () => {
        inFlightCount = Math.max(0, inFlightCount - 1);
      },
    });
  }
</script>

<a
  {href}
  data-loading={inFlightCount > 0 ? "" : undefined}
  onmouseenter={handleMouseEnter}
  onmouseleave={handleMouseLeave}
  onclick={handleClick}
  {...rest}
>
  {@render children?.()}
</a>
