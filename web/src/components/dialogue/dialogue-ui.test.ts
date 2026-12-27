import fs from "node:fs";
import path from "node:path";

import { describe, expect, it } from "vitest";

import { countSpeakerVariants } from "@/components/dialogue/dialogue-ui.svelte";

const SRC_ROOT = path.resolve(import.meta.dirname, "../..");
const STATIC_KEY_HISTORY_RE = /^\s*import\b[^;\n]*KeyHistoryDrawer\.svelte/m;

describe("dialogue mobile UX invariants", () => {
  it("counts speaker override and title variants", () => {
    expect(countSpeakerVariants(undefined, undefined)).toBe(0);
    expect(
      countSpeakerVariants(
        [
          { name: "A", line_count: 3 },
          { name: "B", line_count: 1 },
        ],
        [{ name: "Title", line_count: 2 }],
      ),
    ).toBe(3);
  });

  it("keeps KeyHistoryDrawer lazily loaded in dialogue views", () => {
    const files = [
      "pages/DialogueCollection.svelte",
      "pages/DialogueConversation.svelte",
      "components/dialogue/PlayscriptConversation.svelte",
    ];
    for (const rel of files) {
      const src = fs.readFileSync(path.join(SRC_ROOT, rel), "utf8");
      expect(STATIC_KEY_HISTORY_RE.test(src), `unexpected static import in ${rel}`).toBe(false);
    }
    for (const rel of ["pages/DialogueCollection.svelte", "pages/DialogueConversation.svelte"]) {
      const src = fs.readFileSync(path.join(SRC_ROOT, rel), "utf8");
      expect(src).toContain('import("@/components/search/KeyHistoryDrawer.svelte")');
    }
  });
});
