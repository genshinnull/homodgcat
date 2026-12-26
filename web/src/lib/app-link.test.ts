import { it } from "vitest";

import { no, ok } from "@/test-helpers.ts";

import { shouldInterceptLinkClick, type LinkClickEventLike } from "./app-link.ts";

const b0 = { defaultPrevented: false, altKey: false, ctrlKey: false, metaKey: false };
const base: LinkClickEventLike = {
  ...b0,
  shiftKey: false,
  button: 0,
  target: null,
  currentTarget: null,
};

it("intercepts unmodified primary clicks and ignores prevented, modified, or non-primary clicks", () => {
  ok(shouldInterceptLinkClick(base));
  for (const k of ["defaultPrevented", "altKey", "ctrlKey", "metaKey", "shiftKey"] as const) {
    no(shouldInterceptLinkClick({ ...base, [k]: true }));
  }
  no(shouldInterceptLinkClick({ ...base, button: 1 }));
  no(shouldInterceptLinkClick({ ...base, button: 2 }));
});
