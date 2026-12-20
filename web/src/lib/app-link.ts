export interface LinkClickEventLike {
  readonly defaultPrevented: boolean;
  readonly altKey: boolean;
  readonly ctrlKey: boolean;
  readonly metaKey: boolean;
  readonly shiftKey: boolean;
  readonly button: number;
  readonly target: EventTarget | null;
  readonly currentTarget: EventTarget | null;
}

export function shouldInterceptLinkClick(event: LinkClickEventLike): boolean {
  if (event.defaultPrevented) {
    return false;
  }
  if (
    typeof HTMLElement !== "undefined" &&
    event.target instanceof HTMLElement &&
    event.target.isContentEditable
  ) {
    return false;
  }
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) {
    return false;
  }
  if (
    typeof HTMLAnchorElement !== "undefined" &&
    event.currentTarget instanceof HTMLAnchorElement
  ) {
    const anchorTarget = event.currentTarget.target;
    if (anchorTarget !== "" && anchorTarget !== "_self") {
      return false;
    }
    if (event.currentTarget.hasAttribute("download")) {
      return false;
    }
  }
  return true;
}
