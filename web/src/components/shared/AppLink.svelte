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
    onpointerdown,
    children,
    ...rest
  }: Props = $props();
  let inFlight = $state(0);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const clear = () => (clearTimeout(timer), (timer = undefined));
  const visitOpts = () => ({ method: "get" as const, replace, preserveScroll, preserveState });
  const firePrefetch = () =>
    router.prefetch(href, visitOpts(), { cacheFor: config.get("prefetch.cacheFor") });
  $effect(() => (void href, void prefetch, clear));
</script>

<a
  {href}
  data-loading={inFlight > 0 ? "" : undefined}
  onmouseenter={(e) => {
    onmouseenter?.(e);
    if (!prefetch) return;
    clear();
    timer = setTimeout(() => {
      timer = undefined;
      firePrefetch();
    }, config.get("prefetch.hoverDelay"));
  }}
  onmouseleave={(e) => (clear(), onmouseleave?.(e))}
  onpointerdown={(e) => {
    onpointerdown?.(e);
    if (!prefetch || e.pointerType === "mouse" || e.button !== 0 || e.isPrimary === false) return;
    clear();
    firePrefetch();
  }}
  onclick={(e) => {
    clear();
    onclick?.(e);
    if (!shouldInterceptLinkClick(e)) return;
    e.preventDefault();
    router.visit(href, {
      ...visitOpts(),
      onStart: () => (inFlight += 1),
      onFinish: () => (inFlight = Math.max(0, inFlight - 1)),
    });
  }}
  {...rest}
>
  {@render children?.()}
</a>
