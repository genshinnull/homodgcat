const BATCH = 100;
export const DOC_KEYS_DEFER_AFTER_INDEX = 12;
export function computeDocKeysWindow(
  loadedCount: number,
  seedCount: number,
  totalCount: number,
  maxDocKeysOffset: number | null,
) {
  const [total, seed, loaded] = [
    Math.max(0, totalCount),
    Math.max(0, seedCount),
    Math.max(0, loadedCount),
  ];
  const cap = maxDocKeysOffset === null ? null : Math.max(seed, Math.max(0, maxDocKeysOffset));
  const browsableTotal = cap === null ? total : Math.min(total, cap);
  const isTruncatedByCap = cap !== null && total > cap;
  const browsableRemaining = Math.max(0, browsableTotal - loaded);
  const step = loaded < BATCH ? BATCH - loaded : BATCH;
  return {
    browsableTotal,
    browsableRemaining,
    nextBatchSize: browsableRemaining ? Math.min(BATCH, step, browsableRemaining) : 0,
    isTruncatedByCap,
    isCapReached: isTruncatedByCap && browsableRemaining === 0,
  };
}
