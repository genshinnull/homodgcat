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

  const clearHoverTimeout = (): void => {
    if (hoverTimeout !== undefined) {
      clearTimeout(hoverTimeout);
      hoverTimeout = undefined;
    }
  };

  $effect(() => {
    void href;
    void prefetch;
    return clearHoverTimeout;
  });
</script>

<a
  {href}
  data-loading={inFlightCount > 0 ? "" : undefined}
  onmouseenter={(event) => {
    onmouseenter?.(event);
    if (!prefetch) return;
    clearHoverTimeout();
    hoverTimeout = setTimeout(() => {
      hoverTimeout = undefined;
      router.prefetch(
        href,
        { method: "get", replace, preserveScroll, preserveState },
        { cacheFor: config.get("prefetch.cacheFor") },
      );
    }, config.get("prefetch.hoverDelay"));
  }}
  onmouseleave={(event) => {
    clearHoverTimeout();
    onmouseleave?.(event);
  }}
  onclick={(event) => {
    clearHoverTimeout();
    onclick?.(event);
    if (!shouldInterceptLinkClick(event)) return;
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
  }}
  {...rest}
>
  {@render children?.()}
</a>
