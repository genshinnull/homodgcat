const DOC_KEYS_BATCH_SIZE = 100;
export const DOC_KEYS_DEFER_AFTER_INDEX = 12;

export function computeDocKeysWindow(
  loadedCount: number,
  seedCount: number,
  totalCount: number,
  maxDocKeysOffset: number | null,
) {
  const safeTotal = Math.max(0, totalCount);
  const safeSeed = Math.max(0, seedCount);
  const safeLoaded = Math.max(0, loadedCount);
  const effectiveCap =
    maxDocKeysOffset === null ? null : Math.max(safeSeed, Math.max(0, maxDocKeysOffset));
  const browsableTotal = effectiveCap === null ? safeTotal : Math.min(safeTotal, effectiveCap);
  const isTruncatedByCap = effectiveCap !== null && safeTotal > effectiveCap;
  const browsableRemaining = Math.max(0, browsableTotal - safeLoaded);
  const targetStep =
    safeLoaded < DOC_KEYS_BATCH_SIZE ? DOC_KEYS_BATCH_SIZE - safeLoaded : DOC_KEYS_BATCH_SIZE;
  return {
    browsableTotal,
    browsableRemaining,
    nextBatchSize:
      browsableRemaining === 0 ? 0 : Math.min(DOC_KEYS_BATCH_SIZE, targetStep, browsableRemaining),
    isTruncatedByCap,
    isCapReached: isTruncatedByCap && browsableRemaining === 0,
  };
}
