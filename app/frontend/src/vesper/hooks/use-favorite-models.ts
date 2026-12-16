// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useSyncExternalStore } from "react";
import { safeGetItem, safeSetItem } from "@/src/lib/storage";

/** Favorite keys (see favoriteKey) of the starred models, newest first. */
export const FAVORITE_MODELS_KEY = "tt-studio.catalog-favorites.v1";

const MAX_FAVORITES = 200;
const COMMUNITY_PREFIX = "id_community-";

/**
 * What a star is kept under: the model's catalog id without the parts that
 * change on an update, so a favorite survives a new catalog.
 *
 * - tt-inference-server ids end in the release (`id_tt-metal-Qwen3-32B-v0.16.0`),
 *   which a catalog update bumps, so it is dropped. Only a dotted version is
 *   dropped, so `...-distil-large-v3` stays intact and this is safe to apply
 *   twice (stored keys go through it again when read).
 * - Community ids name a serve profile after `@`, which a bundle's next
 *   release may rename; the bundle itself is what was starred.
 */
export function favoriteKey(id: string) {
  if (id.startsWith(COMMUNITY_PREFIX)) return id.split("@")[0];
  return id.replace(/-v\d+(?:\.\d+)+$/, "");
}
const listeners = new Set<() => void>();
let cached: string[] | null = null;

function read(): string[] {
  if (cached === null) {
    const stored = safeGetItem<unknown>(FAVORITE_MODELS_KEY, []);
    // stars saved by an earlier build hold full ids; key them as today
    cached = Array.isArray(stored)
      ? [
          ...new Set(
            stored
              .filter((id): id is string => typeof id === "string")
              .map(favoriteKey)
          ),
        ]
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
    (id: string) => favorites.includes(favoriteKey(id)),
    [favorites]
  );
  /**
   * Stars or unstars the model with catalog id `id`. `catalogIds` are the ids
   * the catalog lists now: when the list is full, stars for models no longer in
   * it are dropped first, before the oldest star would be.
   */
  const toggleFavorite = useCallback(
    (id: string, catalogIds?: Iterable<string>) => {
      const key = favoriteKey(id);
      let current = read();
      if (current.includes(key)) {
        write(current.filter((f) => f !== key));
        return;
      }
      if (current.length >= MAX_FAVORITES && catalogIds) {
        const known = new Set([...catalogIds].map(favoriteKey));
        current = current.filter((f) => known.has(f));
      }
      write([key, ...current]);
    },
    []
  );
  return { favorites, isFavorite, toggleFavorite };
}
