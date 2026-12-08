// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// What's new: releases, new projects and articles from the Tenstorrent
// ecosystem (tt-awesome's feed), fetched by the backend and shown as plain
// text. TT-Studio releases newer than the running build are called out first.

import { Fragment, useMemo, useState, type ReactNode } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Badge } from "@tenstorrent/vesper/badge";
import { Button } from "@tenstorrent/vesper/button";
import { Chip } from "@tenstorrent/vesper/chip";
import { ArrowUpRight, Reset, Search } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { TabsList, TabsRoot, TabTrigger } from "@tenstorrent/vesper/tabs";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import {
  useNews,
  useRefreshNews,
  type NewsItem,
  type NewsKind,
} from "@/src/vesper/hooks/use-news";
import {
  safeExternalUrl,
  summarySegments,
  timeAgo,
  topicLabel,
} from "@/src/vesper/utils/news";

const KINDS: { kind: NewsKind; label: string; action: string }[] = [
  { kind: "release", label: "Releases", action: "Release notes" },
  { kind: "entry", label: "Projects", action: "Open" },
  { kind: "article", label: "Articles", action: "Read" },
];

type Who = "all" | "official" | "community";
const WHO: { value: Who; label: string }[] = [
  { value: "all", label: "All" },
  { value: "official", label: "Official" },
  { value: "community", label: "Community" },
];

const MAX_TOPIC_FILTERS = 10;

const byDate = (a: NewsItem, b: NewsItem) =>
  (b.date ?? "").localeCompare(a.date ?? "");

/** The feed's light Markdown as text: `code` spans in mono, `**` dropped. */
function Summary({ text }: { text: string }) {
  return (
    <>
      {summarySegments(text).map((part, i) =>
        i % 2 ? (
          <code
            key={i}
            className="font-vesper-mono text-[0.9em] px-1 rounded-vesper-1 bg-vesper-tint-neutral-200"
          >
            {part}
          </code>
        ) : (
          <Fragment key={i}>{part}</Fragment>
        )
      )}
    </>
  );
}

function ExternalLink({ url, children }: { url: string; children: ReactNode }) {
  const href = safeExternalUrl(url);
  if (!href) return null;
  return (
    <TextButton
      as="a"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      size="sm"
      variant="accent"
      iconRight={<ArrowUpRight />}
    >
      {children}
    </TextButton>
  );
}

function NewsCard({
  item,
  onTopic,
}: {
  item: NewsItem;
  onTopic?: (topic: string) => void;
}) {
  const action = KINDS.find((k) => k.kind === item.kind)?.action ?? "Open";
  const meta = [timeAgo(item.date), item.project].filter(Boolean).join(" · ");
  return (
    <article
      className={cn(
        "rounded-vesper-4 bg-vesper-background-secondary p-vesper-5 flex flex-col gap-vesper-3",
        item.update && "ring-1 ring-vesper-border-warning-base"
      )}
    >
      <div className="flex items-start justify-between gap-vesper-4">
        <div className="flex flex-col gap-vesper-1 min-w-0">
          <Typography
            variant="heading-xs"
            as="h3"
            className="text-vesper-text-primary break-words"
          >
            {item.title}
          </Typography>
          {meta && (
            <Typography
              variant="copy-xs"
              className="text-vesper-text-secondary"
              title={item.date ?? undefined}
            >
              {meta}
            </Typography>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-vesper-2">
          {item.update && (
            <Badge size="sm" variant="warning" subtle>
              Update available
            </Badge>
          )}
          <Badge size="sm" variant={item.official ? "info" : "contrast"} subtle>
            {item.official ? "Official" : "Community"}
          </Badge>
        </div>
      </div>
      {item.summary && (
        <Typography
          variant="copy-sm"
          className="text-vesper-text-secondary break-words"
        >
          <Summary text={item.summary} />
        </Typography>
      )}
      <div className="flex flex-wrap items-center justify-between gap-vesper-3">
        <div className="flex flex-wrap gap-vesper-2">
          {item.topics.slice(0, 4).map((topic) =>
            onTopic ? (
              <Chip
                key={topic}
                size="sm"
                variant="contrast"
                onChange={() => onTopic(topic)}
              >
                {topicLabel(topic)}
              </Chip>
            ) : null
          )}
        </div>
        <ExternalLink url={item.url}>{action}</ExternalLink>
      </div>
    </article>
  );
}

export default function WhatsNewPage() {
  const news = useNews();
  const refresh = useRefreshNews();
  const [kind, setKind] = useState<NewsKind>("release");
  const [who, setWho] = useState<Who>("all");
  const [topic, setTopic] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  const feed = news.data;
  const items = useMemo(() => feed?.items ?? [], [feed]);
  const updates = useMemo(
    () => items.filter((item) => item.update === true).sort(byDate),
    [items]
  );

  // the most-used topics among items of this kind
  const topics = useMemo(() => {
    const count = new Map<string, number>();
    for (const item of items) {
      if (item.kind !== kind) continue;
      for (const t of item.topics) count.set(t, (count.get(t) ?? 0) + 1);
    }
    const top = [...count.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, MAX_TOPIC_FILTERS)
      .map(([t]) => t);
    // a topic picked from a card stays visible even if it's not a top one
    return topic && !top.includes(topic) ? [topic, ...top] : top;
  }, [items, kind, topic]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items
      .filter((item) => item.kind === kind)
      .filter((item) => who === "all" || (who === "official") === item.official)
      .filter((item) => !topic || item.topics.includes(topic))
      .filter(
        (item) =>
          !q ||
          `${item.title} ${item.summary} ${item.project ?? ""}`
            .toLowerCase()
            .includes(q)
      )
      .sort(byDate);
  }, [items, kind, who, topic, query]);

  const source = safeExternalUrl(feed?.source);
  const busy = news.isFetching || refresh.isPending || !!feed?.refreshing;

  return (
    <div className="min-h-full flex flex-col gap-vesper-6 px-vesper-16 py-vesper-6 text-left">
      <div className="flex flex-wrap items-end justify-between gap-vesper-4 pt-vesper-10">
        <Typography variant="copy-md" className="text-vesper-text-secondary">
          Releases, new projects and articles from the Tenstorrent ecosystem.
          {feed?.updated ? ` Updated ${timeAgo(feed.updated)}.` : ""}
        </Typography>
        <div className="flex items-center gap-vesper-3">
          {source && (
            <ExternalLink url={source}>Browse tt-awesome</ExternalLink>
          )}
          <Button
            type="button"
            size="sm"
            variant="subtle"
            iconLeft={<Reset className={cn(busy && "animate-spin")} />}
            disabled={busy}
            onClick={() => refresh.mutate()}
          >
            Refresh
          </Button>
        </div>
      </div>

      {feed?.disabled && (
        <Admonition variant="secondary" subtle>
          The news feed is turned off for this installation (TT_NEWS_FEED_URL is
          empty).
        </Admonition>
      )}
      {feed?.stale && items.length > 0 && (
        <Admonition variant="info" subtle>
          Couldn't reach the news feed just now, so this is the copy from{" "}
          {feed.updated ? timeAgo(feed.updated) : "earlier"}.
        </Admonition>
      )}
      {!feed?.disabled &&
        (news.isError || (feed && items.length === 0 && feed.error)) && (
          <Admonition variant="warning" subtle>
            Couldn't load what's new.{" "}
            {feed?.error ??
              "The backend didn't respond; try again in a moment."}{" "}
            TT-Studio needs to reach the internet once to show the feed.
          </Admonition>
        )}

      {updates.length > 0 && (
        <section className="flex flex-col gap-vesper-3">
          <Typography variant="heading-sm" as="h2">
            Update available
          </Typography>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            {feed?.current_version
              ? `You're running TT-Studio ${feed.current_version}. `
              : ""}
            To update, run{" "}
            <code className="font-vesper-mono">
              python run.py --switch {updates[0].version}
            </code>{" "}
            from a git checkout, or{" "}
            <code className="font-vesper-mono">pipx upgrade tt-studio</code> if
            you installed with pipx.
          </Typography>
          {updates.slice(0, 1).map((item) => (
            <NewsCard key={item.id} item={item} />
          ))}
        </section>
      )}

      {(news.isLoading || (feed?.refreshing && items.length === 0)) && (
        <div className="flex flex-col gap-vesper-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-32 rounded-vesper-4" />
          ))}
        </div>
      )}

      {items.length > 0 && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-vesper-4">
            <TabsRoot
              value={kind}
              onValueChange={(value) => {
                setKind(value as NewsKind);
                setTopic(null);
              }}
            >
              <TabsList>
                {KINDS.map(({ kind: k, label }) => (
                  <TabTrigger key={k} value={k}>
                    {`${label} (${items.filter((item) => item.kind === k).length})`}
                  </TabTrigger>
                ))}
              </TabsList>
            </TabsRoot>
            <div className="flex flex-wrap items-center gap-vesper-3">
              <div className="flex gap-vesper-2">
                {WHO.map(({ value, label }) => (
                  <Chip
                    key={value}
                    size="sm"
                    selected={who === value}
                    onChange={() => setWho(value)}
                  >
                    {label}
                  </Chip>
                ))}
              </div>
              <div className="w-60">
                <TextInput
                  size="sm"
                  type="search"
                  value={query}
                  maxLength={100}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search"
                  aria-label="Search what's new"
                  iconLeft={<Search />}
                />
              </div>
            </div>
          </div>

          {topics.length > 0 && (
            <div className="flex flex-wrap gap-vesper-2" aria-label="Topics">
              <Chip
                size="sm"
                selected={topic === null}
                onChange={() => setTopic(null)}
              >
                All topics
              </Chip>
              {topics.map((t) => (
                <Chip
                  key={t}
                  size="sm"
                  selected={topic === t}
                  onChange={() => setTopic(topic === t ? null : t)}
                >
                  {topicLabel(t)}
                </Chip>
              ))}
            </div>
          )}

          <div className="flex flex-col gap-vesper-3">
            {shown.map((item) => (
              <NewsCard
                key={item.id}
                item={item}
                onTopic={(t) => setTopic(t)}
              />
            ))}
            {shown.length === 0 && (
              <Typography
                variant="copy-sm"
                className="text-vesper-text-secondary"
              >
                Nothing matches these filters.
              </Typography>
            )}
          </div>
        </>
      )}
    </div>
  );
}
