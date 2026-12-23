const DOC_KEYS_INITIAL_TARGET = 100;
const DOC_KEYS_BATCH_SIZE = 100;
export const DOC_KEYS_DEFER_AFTER_INDEX = 12;

interface DocKeysWindowSummary {
  readonly browsableTotal: number;
  readonly browsableRemaining: number;
  readonly nextBatchSize: number;
  readonly isTruncatedByCap: boolean;
  readonly isCapReached: boolean;
}

export function computeDocKeysWindow(
  loadedCount: number,
  seedCount: number,
  totalCount: number,
  maxDocKeysOffset: number | null,
): DocKeysWindowSummary {
  const safeTotal = Math.max(0, totalCount);
  const safeSeed = Math.max(0, seedCount);
  const safeLoaded = Math.max(0, loadedCount);
  const effectiveCap =
    maxDocKeysOffset === null ? null : Math.max(safeSeed, Math.max(0, maxDocKeysOffset));
  const browsableTotal = effectiveCap === null ? safeTotal : Math.min(safeTotal, effectiveCap);
  const isTruncatedByCap = effectiveCap !== null && safeTotal > effectiveCap;
  const browsableRemaining = Math.max(0, browsableTotal - safeLoaded);
  const isCapReached = isTruncatedByCap && browsableRemaining === 0;
  const targetStep =
    safeLoaded < DOC_KEYS_INITIAL_TARGET
      ? DOC_KEYS_INITIAL_TARGET - safeLoaded
      : DOC_KEYS_BATCH_SIZE;
  const nextBatchSize =
    browsableRemaining === 0 ? 0 : Math.min(DOC_KEYS_BATCH_SIZE, targetStep, browsableRemaining);

  return {
    browsableTotal,
    browsableRemaining,
    nextBatchSize,
    isTruncatedByCap,
    isCapReached,
  };
}
