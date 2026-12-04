// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type KeyboardEvent,
  type PointerEvent,
  type TouchEvent,
  type UIEvent,
  type WheelEvent,
} from "react";

const NEAR_END_PX = 80;

/**
 * Keeps a scrolling list showing its newest entry, like a chat: it follows
 * `trigger` changing and the content growing (an image or video only gets its
 * height once it has loaded), unless the user has scrolled up to look at an
 * earlier entry. Scrolling back down to the end follows again.
 *
 * Spread `scrollProps` on the scrolling element, put `contentRef` on the
 * element that holds the entries and `endRef` on an empty element after the
 * last one.
 */
export function useFollowEnd(trigger: unknown) {
  const contentRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const followingRef = useRef(true);

  const follow = useCallback(() => {
    if (followingRef.current) endRef.current?.scrollIntoView({ block: "end" });
  }, []);

  useEffect(follow, [trigger, follow]);

  useEffect(() => {
    const content = contentRef.current;
    if (!content) return;
    const observer = new ResizeObserver(follow);
    observer.observe(content);
    return () => observer.disconnect();
  }, [follow]);

  // Only the user's own scrolling stops the following. A scroll event also
  // follows from the content changing height, and by the time it is handled
  // the content may have grown again, which would look like being scrolled up.
  const scrollProps = useMemo(() => {
    const stop = (el: HTMLElement) => {
      if (el.scrollTop > 0) followingRef.current = false;
    };
    return {
      onScroll: (e: UIEvent<HTMLElement>) => {
        const el = e.currentTarget;
        if (el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_END_PX)
          followingRef.current = true;
      },
      onWheel: (e: WheelEvent<HTMLElement>) => {
        if (e.deltaY < 0) stop(e.currentTarget);
      },
      onTouchMove: (e: TouchEvent<HTMLElement>) => stop(e.currentTarget),
      // grabbing the scrollbar itself
      onPointerDown: (e: PointerEvent<HTMLElement>) => {
        if (e.target === e.currentTarget) stop(e.currentTarget);
      },
      onKeyDown: (e: KeyboardEvent<HTMLElement>) => {
        if (["ArrowUp", "PageUp", "Home"].includes(e.key))
          stop(e.currentTarget);
      },
    };
  }, []);

  return { contentRef, endRef, scrollProps };
}
