// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Deep research in Chat: a question goes to the backend's research engine
// (model_control/research.py), which plans it, searches the web, reads the
// pages and writes a report with every claim linked to a numbered source.

import { useQuery } from "@tanstack/react-query";

export type ResearchDepth = "quick" | "standard" | "deep";

export const RESEARCH_DEPTHS: {
  id: ResearchDepth;
  label: string;
  about: string;
}[] = [
  { id: "quick", label: "Quick", about: "About a dozen pages, one round." },
  {
    id: "standard",
    label: "Standard",
    about: "Around 30 pages, with a second round to fill gaps.",
  },
  {
    id: "deep",
    label: "Deep",
    about: "Up to 60 pages over three rounds. Slowest, most thorough.",
  },
];

export interface ResearchJob {
  id: string;
  question: string;
  depth: ResearchDepth;
  model: string | null;
  state: "queued" | "running" | "done" | "failed" | "stopped";
  step: string;
  error: string | null;
  summary: string | null;
  /** Asked to stop; it ends at its next checkpoint. */
  stopping?: boolean;
}

export interface ResearchSource {
  n: number;
  url: string;
  title: string | null;
  status: string;
  relevant: boolean;
}

export interface ResearchDetail {
  job: ResearchJob;
  plan: { title?: string; sub_questions?: string[] } | null;
  report: string | null;
  sources: ResearchSource[];
  counts: { found: number; read: number; relevant: number; failed: number };
}

/** Whether research can run on a model now, and why not. */
export interface ResearchStatus {
  ok: boolean;
  level: "ok" | "warn" | "block";
  why: string;
  model: string | null;
  context: number | null;
}

const BASE = "/models-api/research";

class ResearchApiError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

async function call<T>(
  path: string,
  init?: Parameters<typeof fetch>[1]
): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
    signal: init?.signal ?? AbortSignal.timeout(30_000),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new ResearchApiError(
      body?.error ?? `Research request failed (${res.status})`,
      res.status
    );
  }
  return body as T;
}

export const isLive = (state?: string) =>
  state === "running" || state === "queued";

export const startResearch = (
  question: string,
  depth: ResearchDepth,
  deployId: string
) =>
  call<{ job: ResearchJob }>("/", {
    method: "POST",
    body: JSON.stringify({ question, depth, deploy_id: deployId }),
  }).then((r) => r.job);

export const stopResearch = (id: string) =>
  call<{ job: ResearchJob }>(`/${encodeURIComponent(id)}/stop/`, {
    method: "POST",
  });

/**
 * Removes a report from the backend (when its conversation is deleted). Best
 * effort: a running job is stopped first, and deleting it is refused (409)
 * until it has wound down, so this retries for about a minute.
 */
export async function forgetResearch(id: string): Promise<void> {
  for (let tries = 0; tries < 20; tries++) {
    try {
      await call(`/${encodeURIComponent(id)}/`, { method: "DELETE" });
      return;
    } catch (e) {
      if (!(e instanceof ResearchApiError) || e.status !== 409) return;
      if (tries === 0) await stopResearch(id).catch(() => undefined);
      await new Promise((r) => window.setTimeout(r, 3000));
    }
  }
}

export function useResearchStatus(deployId: string | null, enabled: boolean) {
  return useQuery<ResearchStatus>({
    queryKey: ["research-status", deployId],
    queryFn: () =>
      call<ResearchStatus>(
        `/status/?deploy_id=${encodeURIComponent(deployId ?? "")}`
      ),
    enabled: enabled && !!deployId,
    refetchInterval: 30_000,
  });
}

/** One job, polled while it runs. */
export function useResearchJob(id: string) {
  return useQuery<ResearchDetail, ResearchApiError>({
    queryKey: ["research-job", id],
    queryFn: () => call<ResearchDetail>(`/${encodeURIComponent(id)}/`),
    refetchInterval: (query) =>
      query.state.error?.status === 404
        ? false
        : !query.state.data || isLive(query.state.data.job.state)
          ? 3000
          : false,
    retry: (count, error) => error.status !== 404 && count < 3,
  });
}

/** What a finished report contributes to the conversation the chat model sees: its summary, else its opening. */
export function reportForChat(d: ResearchDetail): string {
  const summary = d.job.summary?.trim();
  if (summary) return `Deep research report summary: ${summary}`;
  const text = (d.report ?? "").trim();
  return text.length > 4000 ? `${text.slice(0, 4000)}…` : text;
}

/** The report without its trailing "## Sources" list (the answer shows its own, linked one). */
export function withoutSourcesList(md: string): string {
  const at = md.lastIndexOf("\n## Sources");
  return at === -1 ? md : md.slice(0, at).trimEnd();
}

/** Citations `[3]` become links to the source list (`#src-3`); real links are left alone. */
export const linkCitations = (md: string) =>
  md.replace(/\[(\d{1,3})\](?!\()/g, (_, n) => `[[${n}]](#src-${n})`);

/**
 * `href` when it is an http(s) URL, else null: model- and web-derived links
 * go nowhere else. With `allowed`, only those URLs (a job's sources) pass.
 */
export function safeHref(
  href: string | undefined,
  allowed?: Set<string>
): string | null {
  if (!href) return null;
  try {
    const url = new URL(href);
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    return !allowed || allowed.has(url.href) ? url.href : null;
  } catch {
    return null;
  }
}

export const domainOf = (url: string) => {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
};
