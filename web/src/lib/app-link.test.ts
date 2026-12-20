import { describe, expect, it } from "vitest";

import { shouldInterceptLinkClick, type LinkClickEventLike } from "./app-link.ts";

function makeClickEvent(overrides: Partial<LinkClickEventLike> = {}): LinkClickEventLike {
  return {
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    button: 0,
    target: null,
    currentTarget: null,
    ...overrides,
  };
}

describe("app-link helpers", () => {
  it("intercepts unmodified primary-button clicks", () => {
    expect(shouldInterceptLinkClick(makeClickEvent())).toBe(true);
  });

  it("does not intercept prevented, modified, or non-primary clicks", () => {
    expect(shouldInterceptLinkClick(makeClickEvent({ defaultPrevented: true }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ altKey: true }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ ctrlKey: true }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ metaKey: true }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ shiftKey: true }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ button: 1 }))).toBe(false);
    expect(shouldInterceptLinkClick(makeClickEvent({ button: 2 }))).toBe(false);
  });
});
