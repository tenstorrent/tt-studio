// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { memo, useEffect, useMemo, useState } from "react";
import type { Components } from "react-markdown";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@tenstorrent/vesper/button";
import { CaretDown, CaretRight, Search } from "@tenstorrent/vesper/icons";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import { MatrixLoader } from "@/src/vesper/components/matrix-loader";
import {
  RESEARCH_DEPTHS,
  domainOf,
  isLive,
  linkCitations,
  reportForChat,
  safeHref,
  stopResearch,
  useResearchJob,
  withoutSourcesList,
} from "../research";
import { Markdown } from "./markdown";

const linkClass =
  "underline text-vesper-text-link-default hover:text-vesper-text-link-hover";

/**
 * The report's Markdown, safely: a citation opens the sources list and
 * scrolls to its source; other links are clickable only when they point at
 * one of the job's sources (anything else the model wrote is plain text);
 * images from the model or the web are never loaded.
 */
function reportLinks(
  jobId: string,
  reveal: () => void,
  sourceUrls: Set<string>
): Components {
  return {
    a: ({ href, children }) => {
      if (href?.startsWith("#src-")) {
        return (
          <a
            href={href}
            className="text-vesper-text-link-default no-underline text-xs align-super"
            onClick={(e) => {
              e.preventDefault();
              reveal();
              // the list renders on the next frame when it was folded
              requestAnimationFrame(() =>
                document
                  .getElementById(`${jobId}-${href.slice(1)}`)
                  ?.scrollIntoView({ behavior: "smooth", block: "center" })
              );
            }}
          >
            {children}
          </a>
        );
      }
      const safe = safeHref(href, sourceUrls);
      return safe ? (
        <a
          href={safe}
          target="_blank"
          rel="noopener noreferrer"
          className={linkClass}
        >
          {children}
        </a>
      ) : (
        <span>{children}</span>
      );
    },
    img: ({ alt }) => (alt ? <span>{alt}</span> : null),
  };
}

/**
 * A deep research answer: progress while the backend works, then the report
 * and its sources. `onFinished` hands the conversation a summary of the report
 * once, so later chat turns can refer to it.
 */
export const ResearchAnswer = memo(function ResearchAnswer({
  messageId,
  jobId,
  saved,
  onFinished,
}: {
  messageId: string;
  jobId: string;
  /** Whether the summary is already in the conversation. */
  saved: boolean;
  onFinished(messageId: string, text: string): void;
}) {
  const queryClient = useQueryClient();
  const { data: d, error } = useResearchJob(jobId);
  const [showSources, setShowSources] = useState(false);
  const running = !d || isLive(d.job.state);

  useEffect(() => {
    if (!d || saved || isLive(d.job.state)) return;
    if (d.job.state === "done") onFinished(messageId, reportForChat(d));
    else if (d.job.state === "failed")
      onFinished(
        messageId,
        `Deep research didn't finish: ${d.job.error ?? "error"}`
      );
    else onFinished(messageId, "Deep research was stopped.");
  }, [d, saved, onFinished, messageId]);

  const report = useMemo(
    () => (d?.report ? linkCitations(withoutSourcesList(d.report)) : null),
    [d?.report]
  );
  const sourceUrls = useMemo(
    () =>
      new Set(
        (d?.sources ?? [])
          .map((s) => safeHref(s.url))
          .filter((u): u is string => !!u)
      ),
    [d?.sources]
  );
  const links = useMemo(
    () => reportLinks(jobId, () => setShowSources(true), sourceUrls),
    [jobId, sourceUrls]
  );
  const cited = d?.sources.filter((s) => s.relevant) ?? [];
  const depth = RESEARCH_DEPTHS.find((x) => x.id === d?.job.depth)?.label;

  if (error?.status === 404) {
    return (
      <Typography variant="copy-sm" className="text-vesper-text-tertiary">
        This research report is no longer available.
      </Typography>
    );
  }

  const stop = async () => {
    try {
      await stopResearch(jobId);
      await queryClient.invalidateQueries({
        queryKey: ["research-job", jobId],
      });
    } catch (e) {
      addToast({
        variant: "danger",
        content: `Couldn't stop the research: ${(e as Error).message}`,
      });
    }
  };

  return (
    <div className="flex flex-col gap-vesper-3 min-w-0">
      <div className="flex flex-col gap-vesper-1">
        <Typography
          variant="label-xs"
          className="flex items-center gap-vesper-1 text-vesper-text-tertiary"
        >
          <Search width={12} height={12} /> Deep research
          {depth ? ` · ${depth}` : ""}
        </Typography>
        {running && d?.plan?.title && (
          <Typography variant="heading-xs" className="text-vesper-text-primary">
            {d.plan.title}
          </Typography>
        )}
      </div>

      {running && (
        <div
          className="flex items-center gap-vesper-3"
          role="status"
          aria-live="polite"
        >
          <MatrixLoader />
          <Typography
            variant="copy-sm"
            className="flex-1 min-w-0 truncate text-vesper-text-secondary"
          >
            {d?.job.stopping
              ? "Stopping"
              : d?.job.step ||
                (d?.job.state === "queued" ? "Waiting its turn" : "Starting")}
            …
          </Typography>
          {d && (
            <Typography
              variant="label-xs-mono"
              className="text-vesper-text-tertiary"
            >
              {d.counts.read} read · {d.counts.relevant} useful
            </Typography>
          )}
          <Button
            size="xs"
            variant="tertiary"
            disabled={!!d?.job.stopping}
            onClick={() => void stop()}
          >
            {d?.job.stopping ? "Stopping…" : "Stop"}
          </Button>
        </div>
      )}
      {running && (d?.plan?.sub_questions ?? []).length > 0 && (
        <ul className="list-disc pl-vesper-6 flex flex-col gap-vesper-1 text-vesper-text-tertiary">
          {d!.plan!.sub_questions!.map((q) => (
            <Typography as="li" variant="copy-sm" key={q}>
              {q}
            </Typography>
          ))}
        </ul>
      )}

      {report && <Markdown text={report} overrides={links} />}
      {d?.job.state === "failed" && (
        <Typography variant="copy-sm" className="text-vesper-text-error">
          {d.job.error ?? "The research stopped with an error."}
        </Typography>
      )}
      {d?.job.state === "stopped" && !report && (
        <Typography variant="copy-sm" className="text-vesper-text-tertiary">
          Stopped.
        </Typography>
      )}

      {!running && cited.length > 0 && (
        <div className="flex flex-col gap-vesper-2">
          <button
            type="button"
            className="self-start text-left"
            aria-expanded={showSources}
            onClick={() => setShowSources((v) => !v)}
          >
            <Typography
              as="span"
              variant="label-sm-bold"
              className="flex items-center gap-vesper-1 text-vesper-text-secondary"
            >
              {showSources ? (
                <CaretDown width={14} height={14} />
              ) : (
                <CaretRight width={14} height={14} />
              )}
              {cited.length} source
              {cited.length === 1 ? "" : "s"}
            </Typography>
          </button>
          {showSources && (
            <ol className="list-decimal pl-vesper-6 flex flex-col gap-vesper-1">
              {cited.map((s) => {
                const href = safeHref(s.url);
                return (
                  <Typography
                    as="li"
                    variant="copy-sm"
                    key={s.n}
                    id={`${jobId}-src-${s.n}`}
                    value={s.n}
                    className="text-vesper-text-primary"
                  >
                    {href ? (
                      <a
                        href={href}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={linkClass}
                      >
                        {s.title || s.url}
                      </a>
                    ) : (
                      (s.title ?? s.url)
                    )}
                    <span className="text-vesper-text-tertiary">
                      {" "}
                      · {domainOf(s.url)}
                    </span>
                  </Typography>
                );
              })}
            </ol>
          )}
        </div>
      )}
      {d && !running && (
        <Typography
          variant="label-xs-mono"
          className="text-vesper-text-tertiary"
        >
          {d.counts.read} pages read
          {d.job.model ? ` · ${d.job.model.split("/").pop()}` : ""}
        </Typography>
      )}
    </div>
  );
});
