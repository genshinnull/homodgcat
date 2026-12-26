const isObj = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object";
export function buildInertiaHistoryState(
  prev: unknown,
  nextUrl: string,
  nextState: unknown,
): unknown {
  if (!isObj(prev) || !isObj(prev.page) || prev.page instanceof ArrayBuffer) return prev;
  const props = isObj(prev.page.props) ? { ...prev.page.props, state: nextState } : prev.page.props;
  return { ...prev, page: { ...prev.page, url: nextUrl, props } };
}
export function replaceInertiaUrlState(nextUrl: string, nextState: unknown): void {
  if (
    typeof window === "undefined" ||
    `${window.location.pathname}${window.location.search}` === nextUrl
  )
    return;
  window.history.replaceState(
    buildInertiaHistoryState(window.history.state, nextUrl, nextState),
    "",
    nextUrl,
  );
}
