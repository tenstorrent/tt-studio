// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { type SVGProps, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Badge } from "@tenstorrent/vesper/badge";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Close } from "@tenstorrent/vesper/icons";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { addToast } from "@tenstorrent/vesper/toast";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { useNotifications } from "@/src/vesper/hooks/use-notifications";
import {
  HIGH_SEVERITY,
  badgeText,
  bellLabel,
  relativeTime,
  type NotificationEvent,
} from "@/src/vesper/utils/notifications";

/** Vesper has no bell; this one follows its icons (24 grid, one stroke). */
function Bell(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      {...props}
    >
      <path
        d="M12 3.5C9.24 3.5 7 5.74 7 8.5V12.5L5.5 16.5H18.5L17 12.5V8.5C17 5.74 14.76 3.5 12 3.5Z"
        stroke="currentColor"
        strokeLinejoin="round"
      />
      <path
        d="M10 19C10.35 19.9 11.1 20.5 12 20.5C12.9 20.5 13.65 19.9 14 19"
        stroke="currentColor"
        strokeLinecap="round"
      />
    </svg>
  );
}

/**
 * The header's bell: an unread count and a dropdown of the last day's events
 * (deploys, crashes, hot chips, resets). Escape or a click outside closes it.
 * New high-severity events also pop a toast once.
 */
export function NotificationBell() {
  const {
    events,
    unread,
    readUpTo,
    latest,
    feedId,
    loaded,
    error,
    markAllRead,
    dismiss,
  } = useNotifications();
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const location = useLocation();

  // The bell button (found in the wrapper, so the tooltip's trigger handling
  // can't swallow a ref).
  const focusBell = () =>
    wrap.current?.querySelector<HTMLButtonElement>("button")?.focus();
  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) focusBell();
  };

  // Escape and clicks outside close it; going somewhere else does too.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setOpen(false);
        focusBell();
      }
    };
    const onPointer = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onPointer);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onPointer);
    };
  }, [open]);
  useEffect(() => setOpen(false), [location.pathname]);
  useEffect(() => {
    if (open) panel.current?.focus();
  }, [open]);

  // Toast new high-severity events once. What was already there when the
  // page loaded (or when the server's feed was recreated) is not news.
  const toastedUpTo = useRef<number | null>(null);
  const toastedFeed = useRef<string | null>(null);
  useEffect(() => {
    if (!loaded) return;
    if (toastedUpTo.current === null || toastedFeed.current !== feedId) {
      toastedUpTo.current = latest;
      toastedFeed.current = feedId;
      return;
    }
    // Counter went backwards: don't stay ahead of it.
    if (latest < toastedUpTo.current) toastedUpTo.current = latest;
    const since = toastedUpTo.current;
    toastedUpTo.current = Math.max(since, latest);
    events
      .filter(
        (e) => e.seq > since && e.seq > readUpTo && HIGH_SEVERITY.has(e.kind)
      )
      .slice(0, 3)
      .forEach((e) => {
        const link = e.link;
        addToast({
          variant: e.kind === "chips_hot" ? "warning" : "danger",
          content: e.title,
          timeout: 10_000,
          action: link
            ? {
                content: "View",
                handler: () => navigate(link),
                altText: "Open it from the notifications bell in the header",
              }
            : undefined,
        });
      });
  }, [loaded, latest, feedId, events, readUpTo, navigate]);

  const openEvent = (e: NotificationEvent) => {
    close(false);
    if (e.link) navigate(e.link);
  };

  const now = Math.floor(Date.now() / 1000);
  const text = badgeText(unread);
  return (
    <div className="relative inline-flex" ref={wrap}>
      <Tooltip content={bellLabel(unread)} side="bottom">
        <IconButton
          type="button"
          size="sm"
          variant="subtle"
          icon={<Bell />}
          aria-label={bellLabel(unread)}
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-controls={open ? "notifications-panel" : undefined}
          onClick={() => (open ? close(true) : setOpen(true))}
        />
      </Tooltip>
      {text && (
        <Badge
          as="span"
          size="sm"
          variant="danger"
          aria-hidden
          className="pointer-events-none absolute -top-1.5 -right-2 min-w-5 justify-center"
        >
          {text}
        </Badge>
      )}
      {open && (
        <div
          id="notifications-panel"
          ref={panel}
          role="dialog"
          aria-label="Notifications"
          tabIndex={-1}
          className="absolute right-0 top-full mt-2 z-50 w-[min(24rem,calc(100vw-2rem))] max-h-[70vh] flex flex-col rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary shadow-vesper-300 outline-none"
        >
          <div className="flex items-center justify-between px-vesper-4 py-vesper-3 border-b border-vesper-border-tertiary">
            <Typography variant="label-md" className="text-vesper-text-primary">
              Notifications
            </Typography>
            <TextButton
              type="button"
              size="sm"
              variant="subtle"
              disabled={unread === 0}
              onClick={markAllRead}
            >
              Mark all read
            </TextButton>
          </div>
          {error && (
            <Typography
              variant="label-sm"
              className="px-vesper-4 py-vesper-2 text-vesper-text-error"
            >
              Couldn't load notifications. Trying again.
            </Typography>
          )}
          {!loaded ? (
            <Typography
              variant="label-sm"
              className="px-vesper-4 py-vesper-6 text-vesper-text-tertiary"
            >
              Checking…
            </Typography>
          ) : events.length === 0 ? (
            <div className="px-vesper-4 py-vesper-6 flex flex-col gap-vesper-1">
              <Typography
                variant="label-md"
                className="text-vesper-text-primary"
              >
                You're all caught up
              </Typography>
              <Typography
                variant="label-sm"
                className="text-vesper-text-tertiary"
              >
                Models becoming ready or failing, hot chips and board resets
                show up here.
              </Typography>
            </div>
          ) : (
            <ul className="overflow-y-auto" aria-label="Recent notifications">
              {events.map((e) => {
                const isUnread = e.seq > readUpTo;
                return (
                  <li
                    key={e.seq}
                    className="flex items-start gap-vesper-2 px-vesper-4 py-vesper-3 border-b border-vesper-border-tertiary last:border-b-0"
                  >
                    <span
                      aria-hidden
                      className={cn(
                        "mt-1.5 w-2 h-2 shrink-0 rounded-full",
                        isUnread
                          ? HIGH_SEVERITY.has(e.kind)
                            ? "bg-vesper-background-error-base"
                            : "bg-vesper-background-accent-base"
                          : "bg-transparent"
                      )}
                    />
                    <button
                      type="button"
                      onClick={() => openEvent(e)}
                      className="flex-1 min-w-0 text-left rounded-vesper-1 focus-visible:outline-none focus-visible:shadow-vesper-focus-ring"
                      aria-label={`${isUnread ? "Unread: " : ""}${e.title}. ${relativeTime(e.at, now)}`}
                    >
                      <Typography
                        as="span"
                        variant="label-sm-bold"
                        className="block text-vesper-text-primary break-words"
                      >
                        {e.title}
                      </Typography>
                      {e.body && (
                        <Typography
                          as="span"
                          variant="label-sm"
                          className="block text-vesper-text-secondary break-words"
                        >
                          {e.body}
                        </Typography>
                      )}
                      <Typography
                        as="span"
                        variant="label-xs-mono"
                        className="block mt-vesper-1 text-vesper-text-tertiary"
                      >
                        {relativeTime(e.at, now)}
                      </Typography>
                    </button>
                    <IconButton
                      type="button"
                      size="sm"
                      variant="ghost"
                      icon={<Close />}
                      aria-label={`Dismiss: ${e.title}`}
                      onClick={() => dismiss(e.seq)}
                    />
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
