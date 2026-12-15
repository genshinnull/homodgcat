export function buildInertiaHistoryState(
  prev: unknown,
  nextUrl: string,
  nextState: unknown,
): unknown {
  if (prev === null || typeof prev !== "object") {
    return prev;
  }
  const envelope = prev as Record<string, unknown>;
  const rawPage = envelope.page;
  if (rawPage === null || typeof rawPage !== "object" || rawPage instanceof ArrayBuffer) {
    return prev;
  }
  const page = rawPage as Record<string, unknown>;
  const rawProps = page.props;
  const nextProps =
    rawProps !== null && typeof rawProps === "object"
      ? { ...(rawProps as Record<string, unknown>), state: nextState }
      : rawProps;
  return {
    ...envelope,
    page: {
      ...page,
      url: nextUrl,
      props: nextProps,
    },
  };
}

export function replaceInertiaUrlState(nextUrl: string, nextState: unknown): void {
  if (typeof window === "undefined") {
    return;
  }
  if (`${window.location.pathname}${window.location.search}` === nextUrl) {
    return;
  }
  const nextHistoryState = buildInertiaHistoryState(window.history.state, nextUrl, nextState);
  window.history.replaceState(nextHistoryState, "", nextUrl);
}
