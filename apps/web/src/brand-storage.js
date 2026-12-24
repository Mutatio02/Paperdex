// Copy old branded settings lazily on the same browser origin. Preserve the
// original key, and prefer a Paperdex value once the user has changed it.
export function readStoredValue(storage, key, legacyKeys = []) {
  const current = storage?.getItem(key);
  if (current != null) return current;
  for (const legacyKey of legacyKeys) {
    const previous = storage?.getItem(legacyKey);
    if (previous == null) continue;
    try { storage?.setItem(key, previous); } catch { /* Reading can still work when writes are blocked. */ }
    return previous;
  }
  return null;
}
