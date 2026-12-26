export { cn } from "tailwind-variants";

export type WithElementRef<T, U extends HTMLElement = HTMLElement> = T & { ref?: U | null };
export const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

export function pushMap<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const list = map.get(key);
  if (list) list.push(value);
  else map.set(key, [value]);
}

export function findDuplicates<T>(items: Iterable<T>): ReadonlySet<T> {
  const [seen, dups] = [new Set<T>(), new Set<T>()];
  for (const x of items) (seen.has(x) ? dups : seen).add(x);
  return dups;
}
