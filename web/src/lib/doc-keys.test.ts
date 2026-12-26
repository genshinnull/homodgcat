import { it } from "vitest";

import { computeDocKeysWindow } from "@/lib/doc-keys";
import { rows, same } from "@/test-helpers.ts";

const CASES = [
  "5,5,73,500,73,68,68,0,0;73,5,73,500,73,0,0,0,0;5,5,145,500,145,140,95,0,0;100,5,145,500,145,45,45,0,0;5,5,7277,500,500,495,95,1,0",
  "400,5,7277,500,500,100,100,1,0;500,5,7277,500,500,0,0,1,1;200,5,1000,225,225,25,25,1,0;5,5,20,3,5,0,0,1,1;500,5,7277,null,7277,6777,100,0,0",
].flatMap(rows);
it.each(CASES)("window(%s)", (row) => {
  const [l, i, tot, cap, bTot, bRem, next, trunc, reached] = row.split(",");
  const g = computeDocKeysWindow(+l!, +i!, +tot!, cap === "null" ? null : +cap!);
  same([g.browsableTotal, g.browsableRemaining, g.nextBatchSize], [+bTot!, +bRem!, +next!]);
  same([g.isTruncatedByCap, g.isCapReached], [trunc === "1", reached === "1"]);
});
