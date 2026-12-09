// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useSyncExternalStore } from "react";
import { safeGetItem, safeSetItem } from "@/src/lib/storage";

/** Catalog ids of the models starred in the catalog, newest first. */
export const FAVORITE_MODELS_KEY = "tt-studio.catalog-favorites.v1";

const MAX_FAVORITES = 200;
const listeners = new Set<() => void>();
let cached: string[] | null = null;

function read(): string[] {
  if (cached === null) {
    const stored = safeGetItem<unknown>(FAVORITE_MODELS_KEY, []);
    cached = Array.isArray(stored)
      ? stored.filter((id): id is string => typeof id === "string")
      : [];
  }
  return cached;
}

function write(next: string[]) {
  cached = next.slice(0, MAX_FAVORITES);
  safeSetItem(FAVORITE_MODELS_KEY, cached);
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  // stars changed in another tab
  const onStorage = (event: StorageEvent) => {
    if (event.key === FAVORITE_MODELS_KEY) {
      cached = null;
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/**
 * Models starred in the catalog. Kept in this browser (like the rest of the
 * UI's preferences) and shared by every star on the page and in other tabs.
 */
export function useFavoriteModels() {
  const favorites = useSyncExternalStore(subscribe, read);
  const isFavorite = useCallback(
    (id: string) => favorites.includes(id),
    [favorites]
  );
  const toggleFavorite = useCallback((id: string) => {
    const current = read();
    write(
      current.includes(id) ? current.filter((f) => f !== id) : [id, ...current]
    );
  }, []);
  return { favorites, isFavorite, toggleFavorite };
}
