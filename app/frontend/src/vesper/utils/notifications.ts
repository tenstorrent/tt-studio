// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// The pure part of the notifications bell: merging polled events, what is
// listed, what counts as unread, and the read marker kept in localStorage.

/** One event from `GET /docker-api/events/`. */
export interface NotificationEvent {
  seq: number;
  /** Unix seconds */
  at: number;
  kind: string;
  title: string;
  body: string;
  link: string | null;
}

export interface NotificationFeed {
  events: NotificationEvent[];
  latest: number;
  /** Changes when the server's feed is recreated (seq numbering restarts) */
  feedId: string;
}

/** What this browser has read and set aside, in which feed. */
export interface ReadState {
  readUpTo: number;
  dismissed: number[];
  /** The feed the markers belong to; null until this browser first sees one */
  feedId: string | null;
}

/** The server keeps this many; so does the client. */
export const FEED_CAP = 200;
/** At most this many are listed. */
export const MAX_LISTED = 30;
/** Only the last day is listed. */
export const KEEP_SECONDS = 24 * 60 * 60;

/** Kinds worth a toast when they arrive. */
export const HIGH_SEVERITY = new Set([
  "model_failed",
  "model_stopped_unexpectedly",
  "chips_hot",
  "board_reset_failed",
]);

const isInt = (v: unknown): v is number =>
  typeof v === "number" && Number.isSafeInteger(v) && v >= 0;

/** Keep only well-formed events (the response is still data from the network). */
export function parseFeed(raw: unknown): NotificationFeed {
  const data = (raw ?? {}) as {
    events?: unknown;
    latest?: unknown;
    feed_id?: unknown;
  };
  const events = Array.isArray(data.events)
    ? data.events.flatMap((e): NotificationEvent[] => {
        const ev = (e ?? {}) as Record<string, unknown>;
        if (!isInt(ev.seq) || !isInt(ev.at) || typeof ev.title !== "string")
          return [];
        return [
          {
            seq: ev.seq,
            at: ev.at,
            kind: typeof ev.kind === "string" ? ev.kind : "",
            title: ev.title,
            body: typeof ev.body === "string" ? ev.body : "",
            link: safeLink(ev.link),
          },
        ];
      })
    : [];
  return {
    events,
    latest: isInt(data.latest) ? data.latest : 0,
    feedId: typeof data.feed_id === "string" ? data.feed_id : "",
  };
}

/** An in-app path, or null: never another origin. */
export function safeLink(link: unknown): string | null {
  return typeof link === "string" && /^\/(?!\/)/.test(link) ? link : null;
}

/**
 * Previously polled events plus the new ones, by seq, newest kept. A different
 * feed (recreated on the server) replaces what was there.
 */
export function mergeFeed(
  prev: NotificationFeed | undefined,
  next: NotificationFeed
): NotificationFeed {
  if (prev && prev.feedId !== next.feedId) prev = undefined;
  const bySeq = new Map<number, NotificationEvent>();
  for (const e of prev?.events ?? []) bySeq.set(e.seq, e);
  for (const e of next.events) bySeq.set(e.seq, e);
  const events = [...bySeq.values()]
    .sort((a, b) => a.seq - b.seq)
    .slice(-FEED_CAP);
  return {
    events,
    latest: Math.max(prev?.latest ?? 0, next.latest),
    feedId: next.feedId,
  };
}

/** What the dropdown lists: the last day, not dismissed, newest first. */
export function visibleEvents(
  events: NotificationEvent[],
  dismissed: number[],
  nowSeconds: number
): NotificationEvent[] {
  const hidden = new Set(dismissed);
  return events
    .filter((e) => !hidden.has(e.seq) && nowSeconds - e.at < KEEP_SECONDS)
    .sort((a, b) => b.seq - a.seq)
    .slice(0, MAX_LISTED);
}

export function unreadCount(
  visible: NotificationEvent[],
  readUpTo: number
): number {
  return visible.filter((e) => e.seq > readUpTo).length;
}

/** The badge: nothing at zero, "9+" past nine. */
export function badgeText(count: number): string | null {
  if (count <= 0) return null;
  return count > 9 ? "9+" : String(count);
}

export function bellLabel(count: number): string {
  if (count === 0) return "Notifications";
  return `Notifications: ${count} unread`;
}

/**
 * The read markers to use with this feed: a browser seeing its first feed starts
 * with everything read (no "9+" on first visit); a recreated feed, or a marker
 * ahead of the feed, starts over with nothing read. Returns null when unchanged.
 */
export function reconcileReadState(
  state: ReadState,
  feed: NotificationFeed
): ReadState | null {
  if (state.feedId === null)
    return { readUpTo: feed.latest, dismissed: [], feedId: feed.feedId };
  if (state.feedId !== feed.feedId || state.readUpTo > feed.latest)
    return { readUpTo: 0, dismissed: [], feedId: feed.feedId };
  return null;
}

/** "just now", "5m ago", "3h ago", "2d ago". */
export function relativeTime(atSeconds: number, nowSeconds: number): string {
  const s = Math.max(0, nowSeconds - atSeconds);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

const STORAGE_KEY = "tt-studio.notifications.v1";

export function loadReadState(): ReadState {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
    return {
      readUpTo: isInt(raw?.readUpTo) ? raw.readUpTo : 0,
      dismissed: Array.isArray(raw?.dismissed)
        ? raw.dismissed.filter(isInt).slice(-FEED_CAP)
        : [],
      feedId: typeof raw?.feedId === "string" ? raw.feedId : null,
    };
  } catch {
    return { readUpTo: 0, dismissed: [], feedId: null };
  }
}

export function saveReadState(state: ReadState): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        readUpTo: state.readUpTo,
        dismissed: state.dismissed.slice(-FEED_CAP),
        feedId: state.feedId,
      })
    );
  } catch {
    // storage unavailable (private mode): the marker lasts for this tab only
  }
}

export const READ_STATE_STORAGE_KEY = STORAGE_KEY;
