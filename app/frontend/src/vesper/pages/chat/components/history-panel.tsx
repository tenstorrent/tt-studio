// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useRef, useState } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { CircleAdd, Ellipses, Search } from "@tenstorrent/vesper/icons";
import { Menu } from "@tenstorrent/vesper/menu";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { MAX_TITLE_LENGTH, type ChatThread } from "../use-chat";

const RECENT_MS = 7 * 24 * 60 * 60 * 1000;

function ThreadButton({
  thread,
  active,
  onSelect,
  onDelete,
  onRename,
}: {
  thread: ChatThread;
  active: boolean;
  onSelect(): void;
  onDelete(): void;
  onRename(title: string): void;
}) {
  const [editing, setEditing] = useState(false);
  const title = thread.title || "New chat";

  if (editing) {
    return (
      <li className="flex items-center h-10 px-vesper-1 rounded-vesper-2 bg-vesper-tint-neutral-200">
        <RenameInput
          title={title}
          onDone={(name) => {
            setEditing(false);
            if (name !== null && name !== title) onRename(name);
          }}
        />
      </li>
    );
  }

  return (
    <li
      className={cn(
        "group flex items-center rounded-vesper-2",
        active
          ? "bg-vesper-tint-neutral-300"
          : "hover:bg-vesper-tint-neutral-200"
      )}
    >
      <button
        type="button"
        aria-current={active || undefined}
        title="Double-click to rename"
        onClick={onSelect}
        onDoubleClick={() => setEditing(true)}
        className="flex-1 min-w-0 h-10 px-vesper-2 text-left cursor-pointer"
      >
        <Typography
          as="span"
          variant="copy-sm"
          className={cn(
            "block truncate",
            active ? "text-vesper-text-primary" : "text-vesper-text-secondary"
          )}
        >
          {title}
        </Typography>
      </button>
      <Menu
        as={IconButton}
        size="xs"
        variant="ghost"
        icon={<Ellipses />}
        aria-label={`Actions for ${thread.title || "chat"}`}
        className="mr-vesper-1 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
        align="end"
        items={[
          { text: "Rename chat", onSelect: () => setEditing(true) },
          { text: "Delete chat", style: "danger", onSelect: onDelete },
        ]}
      />
    </li>
  );
}

/**
 * Edits a chat's name in place: Enter or leaving the field saves, Escape
 * cancels. An empty name keeps the old one.
 */
function RenameInput({
  title,
  onDone,
}: {
  title: string;
  /** The new name, or null when cancelled */
  onDone(name: string | null): void;
}) {
  const [value, setValue] = useState(title);
  const done = useRef(false);
  const finish = (name: string | null) => {
    // Enter saves and then unmounts the field, which blurs it: save once
    if (done.current) return;
    done.current = true;
    onDone(name === null || !name.trim() ? null : name.trim());
  };
  return (
    <TextInput
      size="sm"
      autoFocus
      aria-label="Chat name"
      value={value}
      maxLength={MAX_TITLE_LENGTH}
      onFocus={(e) => e.currentTarget.select()}
      onChange={(e) => setValue(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          finish(value);
        } else if (e.key === "Escape") {
          e.preventDefault();
          finish(null);
        }
      }}
      onBlur={() => finish(value)}
    />
  );
}

export function HistoryPanel({
  threads,
  currentId,
  onSelect,
  onDelete,
  onRename,
  onNewChat,
}: {
  threads: ChatThread[];
  currentId: string;
  onSelect(id: string): void;
  onDelete(id: string): void;
  onRename(id: string, title: string): void;
  onNewChat(): void;
}) {
  const [query, setQuery] = useState("");

  const { recents, older } = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = threads.filter(
      (t) =>
        !needle ||
        t.title?.toLowerCase().includes(needle) ||
        t.messages?.some((m) => m.text?.toLowerCase().includes(needle))
    );
    const now = Date.now();
    // chats saved before timestamps were recorded count as older
    const isRecent = (t: ChatThread) =>
      (t.updatedAt ?? t.createdAt ?? 0) > now - RECENT_MS ||
      (t.messages ?? []).length === 0;
    return {
      recents: matches.filter(isRecent),
      older: matches.filter((t) => !isRecent(t)),
    };
  }, [threads, query]);

  const group = (title: string, list: ChatThread[]) =>
    list.length > 0 && (
      <div className="flex flex-col gap-vesper-2">
        <Typography
          as="h3"
          variant="label-xs"
          className="px-vesper-2 text-vesper-text-tertiary"
        >
          {title}
        </Typography>
        <ul className="flex flex-col gap-vesper-1">
          {list.map((thread) => (
            <ThreadButton
              key={thread.id}
              thread={thread}
              active={thread.id === currentId}
              onSelect={() => onSelect(thread.id)}
              onDelete={() => onDelete(thread.id)}
              onRename={(title) => onRename(thread.id, title)}
            />
          ))}
        </ul>
      </div>
    );

  return (
    <aside
      aria-label="Chat history"
      className="w-66 shrink-0 h-full flex flex-col gap-vesper-6 p-vesper-4 border-r border-vesper-border-tertiary bg-vesper-background-primary text-left"
    >
      <TextInput
        size="sm"
        aria-label="Search chats"
        placeholder="Search"
        iconLeft={<Search />}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="flex-1 min-h-0 overflow-auto flex flex-col gap-vesper-6">
        {group("Recents", recents)}
        {group("Older", older)}
        {recents.length === 0 && older.length === 0 && (
          <Typography
            variant="copy-sm"
            className="px-vesper-2 text-vesper-text-tertiary"
          >
            No chats match “{query}”.
          </Typography>
        )}
      </div>
      <Button
        type="button"
        size="md"
        variant="subtle"
        className="w-full"
        iconLeft={<CircleAdd />}
        onClick={onNewChat}
      >
        New chat
      </Button>
    </aside>
  );
}
