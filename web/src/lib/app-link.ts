export type LinkClickEventLike = Readonly<{
  defaultPrevented: boolean;
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  button: number;
  target: EventTarget | null;
  currentTarget: EventTarget | null;
}>;

export function shouldInterceptLinkClick(e: LinkClickEventLike): boolean {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0)
    return false;
  if (
    typeof HTMLElement !== "undefined" &&
    e.target instanceof HTMLElement &&
    e.target.isContentEditable
  )
    return false;
  if (typeof HTMLAnchorElement !== "undefined" && e.currentTarget instanceof HTMLAnchorElement) {
    const t = e.currentTarget.target;
    if ((t && t !== "_self") || e.currentTarget.hasAttribute("download")) return false;
  }
  return true;
}
