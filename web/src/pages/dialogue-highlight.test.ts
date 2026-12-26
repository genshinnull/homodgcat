import { it } from "vitest";

import type { FlatScriptLine } from "@/lib/dialogue-script.ts";
import * as dc from "@/pages/DialogueCollection.svelte";
import { is, mkLine, rows, same } from "@/test-helpers.ts";

type Src = Parameters<typeof dc.resolveSpeakerToggleTransition>[2];
const TOG =
  "|派蒙|cast-sidebar|派蒙|1100|;|派蒙|cast-drawer|派蒙|1110|;派蒙|旅行者|cast-sidebar|派蒙,旅行者|0000|;派蒙|旅行者|cast-drawer|派蒙,旅行者|0000|;派蒙,旅行者|派蒙|cast-drawer|旅行者|0000|派蒙;旅行者|旅行者|chip||0000|旅行者;|派蒙|inline-popover|派蒙|1001|;派蒙|旅行者|inline-popover|派蒙,旅行者|0000|;派蒙|派蒙|inline-popover||0000|派蒙";
it.each(rows(TOG))("toggle %s", (row) => {
  const [cur = "", spk = "", src = "", next = "", fl = "", rm = ""] = row.split("|");
  const g = dc.resolveSpeakerToggleTransition(cur ? cur.split(",") : [], spk, src as Src);
  const f = [
    g.isFirstHighlight,
    g.shouldAutoScroll,
    g.shouldCloseMobileDrawer,
    g.shouldSyncMatchToAnchor,
  ];
  const got = `${g.nextSpeakers.join(",")}|${f.map(Number).join("")}|${g.removedSpeaker ?? ""}`;
  is(got, `${next}|${fl}|${rm}`);
});

const [c1, c2] = ["quest:1/talk:1:100:0", "quest:1/talk:2:500:0"];
const m = (convKey: string, nodeId: number) => ({ convKey, nodeId });
const matches = [m(c1, 500), m(c1, 501), m(c2, 500), m(c2, 502)];
const M_ROWS = `1|${c1}|500|0;1|${c2}|500|2;1|${c2}|502|3;1|quest:1/talk:3:999:0|500|0;1|${c1}|999|0;1|null||0;1|undef||0;0|${c1}|500|0`;
it.each(rows(M_ROWS))("match index #%#", (r) => {
  const [use, k = "", n = "", exp = "0"] = r.split("|");
  const a = k === "null" ? null : k === "undef" ? undefined : m(k, +n);
  is(dc.resolveSpeakerMatchIndex(use === "1" ? matches : [], a), +exp);
});

it("lands on speaker's first changed line and syncs change index", () => {
  const bf = { subquestId: null, subquestLabel: null, isUnattached: false };
  type CK = "added" | "modified" | null;
  const mkF = (i: number, ck: string, id: number, ch: CK): FlatScriptLine => {
    const l0 = {
      conversation_key: ck,
      collection_id: "quest:70100",
      seq_idx: i,
      dialog_node_id: id,
    };
    const line = mkLine({ ...l0, text_key: `${id}`, text: "text", speaker_name: "薇斯纳" });
    return { globalIndex: i, convKey: ck, nodeId: id, line, ...bf, changeKind: ch };
  };
  const [k1, k2] = ["quest:70100/talk:1:100:0", "quest:70100/talk:2:100:0"];
  const m0 = [mkF(0, k1, 100, null), mkF(3, k1, 103, null)];
  const spM = [...m0, mkF(10, k2, 100, "added"), mkF(12, k2, 102, "modified")];
  const ln = (convKey: string, nodeId: number): dc.ChangeJumpTarget =>
    Object.assign({ kind: "line" as const, convKey, nodeId });
  const sub: dc.ChangeJumpTarget = { kind: "subtitle", domId: "subtitle-1-999" };
  const ts = [ln(k1, 100), ln(k1, 101), ln(k2, 100), ln(k2, 102), sub];
  same(dc.resolveSpeakerChangeLandingTarget(spM, ts), { matchIdx: 2, changeIdx: 2, match: spM[2] });
  const unch = [mkF(0, k1, 100, null), mkF(1, k1, 101, null)];
  const r2 = dc.resolveSpeakerChangeLandingTarget(unch, ts);
  same(r2, { matchIdx: 0, changeIdx: null, match: unch[0] });
  is(dc.resolveSpeakerChangeLandingTarget([], ts), null);
});
