const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object";

export function buildInertiaHistoryState(
  prev: unknown,
  nextUrl: string,
  nextState: unknown,
): unknown {
  if (!isPlainObject(prev)) return prev;
  const rawPage = prev.page;
  if (!isPlainObject(rawPage) || rawPage instanceof ArrayBuffer) return prev;
  const nextProps = isPlainObject(rawPage.props)
    ? { ...rawPage.props, state: nextState }
    : rawPage.props;
  return { ...prev, page: { ...rawPage, url: nextUrl, props: nextProps } };
}

export function replaceInertiaUrlState(nextUrl: string, nextState: unknown): void {
  if (typeof window === "undefined") return;
  if (`${window.location.pathname}${window.location.search}` === nextUrl) return;
  window.history.replaceState(
    buildInertiaHistoryState(window.history.state, nextUrl, nextState),
    "",
    nextUrl,
  );
}
