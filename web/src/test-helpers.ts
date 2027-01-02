import { expect } from "vitest";

import type * as T from "@/generated/types";
import type { DiffBlock } from "@/lib/text-render";

type L = T.DialogueLineView;
type C = T.ConversationView;
type S = T.SubquestView;
type Q = T.QuestCollectionContent;
type VR = T.DialogueVoiceRefView;
type Ref = T.DialogueLineRef;
type H = T.KeyHistoryEntry;

export const is = (got: unknown, exp: unknown, msg?: string) => expect(got, msg).toBe(exp);
export const same = (got: unknown, exp: unknown, msg?: string) => expect(got, msg).toEqual(exp);
export const ok = (v: unknown, msg?: string) => expect(v, msg).toBe(true);
export const no = (v: unknown, msg?: string) => expect(v, msg).toBe(false);
export const has = (s: string, ps: string) => ps.split(" ").forEach((p) => expect(s).toContain(p));
export const lacks = (s: string, ps: string) =>
  ps.split(" ").forEach((p) => expect(s).not.toContain(p));
export const rows = (s: string) => s.split(";");

const BL0 = { conversation_key: "quest:1/talk:1:100:0", collection_id: "quest:1", seq_idx: 0 };
const BL1 = { dialog_node_id: 100, text_key: "100", text: "Hello", speaker_name: "赫塔" };
const BL2 = { override_speaker_name: null, title_speaker_name: null, is_choice: false };
const BL: L = { ...BL0, ...BL1, ...BL2, branch_depth: 0, back_edge_ids: [] };
export const mkLine = (o: Partial<L> = {}): L => ({ ...BL, ...o });
export const mkConv = (cid: string, tid: number, lines?: L[], o: Partial<C> = {}): C => {
  const k = o.conversation_key ?? `${cid}/talk:${tid}:${tid}01:0`;
  const l = { conversation_key: k, collection_id: cid, dialog_node_id: tid * 100 + 1 };
  const d = [mkLine({ ...l, speaker_name: "派蒙" })];
  return { conversation_key: k, collection_id: cid, source_kind: "talk", lines: lines ?? d, ...o };
};
export const mkSub = (c: number, k: string, o: Partial<T.SubtitleView> = {}): T.SubtitleView =>
  Object.assign({ cutscene_id: c, text_key: k, text: k }, o);
const BSQ = { step_desc: "", conversations: [], subtitles: [], redacted_talks: [] };
export const mkSq = (q: number, id: number, ord: number, desc = "", o: Partial<S> = {}): S =>
  Object.assign({ ...BSQ, subquest_id: id, quest_id: q, sub_order: ord, desc }, o);
const BQ = { content_kind: "quest" as const, locale: "CHS" as const };
export const mkQuest = (q: number, subquests: S[], o: Partial<Q> = {}): Q => {
  const base = { ...BQ, unattached_conversations: [], unattached_subtitles: [] };
  return Object.assign(base, { collection_id: `quest:${q}`, quest_id: q, subquests }, o);
};
export const mkRLine = (seq: number, id: number, voices: VR[] = []): T.RedactedLineView =>
  Object.assign({ seq_idx: seq, source_ns: 0, dialog_node_id: id, text_key: `${id}`, voices });
export const mkRTalk = (id: number, cid: string, o: Partial<T.RedactedTalkView> = {}) =>
  Object.assign({ redacted_talk_id: id, collection_id: cid, source_kind: "talk" as const }, o);
const BR0 = { collection_id: "quest:306", collection_kind: "quest" as const };
const BR1 = { jump_kind: "collection" as const, source_kind: "talk" as const };
const BREF: Ref = {
  ...BR0,
  ...BR1,
  conversation_key: "quest:306/talk:30611:3061101:0",
  dialog_node_id: 3061101,
};
export const mkRef = (o: Partial<Ref> = {}): Ref => ({ ...BREF, ...o });
const BH = {
  rubies: [],
  span_ranges: [] as T.VersionSpanRange[],
  in_latest_rel: false,
  in_latest_beta: false,
};
export const mkHist = (doc_id: number, first: string, spans: string, o: Partial<H> = {}): H => {
  const b = { ...BH, doc_id, text: `text-${doc_id}`, pair_first_seen: first, version_spans: spans };
  return Object.assign(b, o);
};
export const mkVersions = (labels: string): T.VersionOption[] =>
  labels.split(" ").map((l, seq_idx) => ({
    label: l,
    channel: l.split(".").length >= 3 ? "BETA" : "REL",
    seq_idx,
  }));
export const eq = (text: string): DiffBlock => ({ kind: "equal", text });
export const del = (text: string): DiffBlock => ({ kind: "delete", text });
export const ins = (text: string): DiffBlock => ({ kind: "insert", text });
type Seg = readonly [T.InlineDiffSegment["op"], string];
export const rep = (...s: Seg[]): DiffBlock =>
  Object.assign({ kind: "replace" as const, segments: s.map(([op, text]) => ({ op, text })) });
export const rb = (o: number, text: string, kind: "D" | "S" = "S"): T.RubyAnnotation =>
  Object.assign({ offset: o, text, kind });
export const hl = (start: number, end: number): T.HighlightSpan => ({ start, end });
export const vref = (f: string, g = 0): VR => ({ source_file: f, gender: g });
export const seq = <X>(n: number, f: (i: number) => X): X[] =>
  Array.from({ length: n }, (_, i) => f(i));
