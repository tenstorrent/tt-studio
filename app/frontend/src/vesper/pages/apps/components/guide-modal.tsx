// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useRef } from "react";
import { CodeBlock } from "@tenstorrent/vesper/code-block";
import { ArrowUpRight } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Typography } from "@tenstorrent/vesper/typography";
import type { MarketplaceApp } from "@/src/api/marketplaceApis";
import type { Guide } from "@/src/lib/marketplaceGuides";
import { AppLogo } from "./app-logo";

/**
 * How to connect an app TT-Studio can't launch itself: numbered steps, each
 * with the commands or settings to paste.
 */
export function GuideModal({
  app,
  guide,
  onClose,
}: {
  /** The app to show the guide for; the modal is open while this is set */
  app: MarketplaceApp | null;
  guide: Guide | null;
  onClose(): void;
}) {
  // keep showing the app while the modal animates closed
  const appRef = useRef(app);
  if (app) appRef.current = app;
  const shown = app ?? appRef.current;

  const guideRef = useRef(guide);
  if (guide) guideRef.current = guide;
  const shownGuide = app ? guide : guideRef.current;

  return (
    <Modal
      open={app !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={
        <span className="flex items-center gap-vesper-3">
          {shown && <AppLogo app={shown} className="w-9 h-9" />}
          <span>{shownGuide?.title ?? `Connect ${shown?.name}`}</span>
        </span>
      }
      description={
        shownGuide?.intro ?? "Point this app at the TT-Studio model gateway."
      }
      width={880}
      closeOnClickOutside
      className="text-left"
    >
      {/* scrolls once the steps would outgrow the viewport; spans the modal's
          full width so the scrollbar sits at its edge */}
      <div className="-mx-vesper-6 px-vesper-6 overflow-y-auto max-h-[calc(100vh-18rem)]">
        <ol className="flex flex-col gap-vesper-6 pt-vesper-2">
          {shownGuide?.snippets.map((snippet, index) => (
            <li
              key={snippet.label}
              className="grid grid-cols-[1.5rem_minmax(0,1fr)] gap-x-vesper-3 gap-y-vesper-3"
            >
              <Typography
                as="span"
                variant="label-xs-mono"
                className="flex w-6 h-6 items-center justify-center rounded-full bg-vesper-tint-neutral-300 text-vesper-text-primary"
              >
                {index + 1}
              </Typography>
              <Typography
                as="span"
                variant="label-md-bold"
                className="self-center text-vesper-text-primary"
              >
                {snippet.label}
              </Typography>
              <div className="col-start-2 flex flex-col gap-vesper-3 min-w-0">
                {snippet.note && (
                  <Typography
                    variant="copy-sm"
                    className="text-vesper-text-secondary"
                  >
                    {snippet.note}
                  </Typography>
                )}
                <CodeBlock
                  lang={snippet.language}
                  className="text-left [&_.vesper-code-block-pre]:min-w-0 [&_.vesper-code-block-pre]:whitespace-pre-wrap [&_.vesper-code-block-pre]:break-words"
                >
                  {snippet.code}
                </CodeBlock>
              </div>
            </li>
          ))}
        </ol>
      </div>
      {shown && (
        <div className="flex justify-end mt-vesper-6">
          <TextButton
            as="a"
            size="md"
            href={shown.docs_url}
            target="_blank"
            rel="noreferrer"
            iconRight={<ArrowUpRight />}
          >
            {shown.name} documentation
          </TextButton>
        </div>
      )}
    </Modal>
  );
}
