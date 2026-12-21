// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, type Ref } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { Spinner } from "@tenstorrent/vesper/icons";
import { TextArea } from "@tenstorrent/vesper/text-area";
import { Typography } from "@tenstorrent/vesper/typography";

/**
 * The prompt box pinned to the bottom of a generation page: a text area and a
 * button that starts the generation. Enter generates, Shift + Enter adds a
 * line. The button says why it can't be used yet when no model is ready.
 */
export function PromptComposer({
  value,
  onChange,
  onSubmit,
  label,
  placeholder,
  actionLabel,
  busyLabel,
  busy,
  modelReady,
  textAreaRef,
}: {
  value: string;
  onChange(value: string): void;
  onSubmit(): void;
  /** Accessible name of the text area */
  label: string;
  placeholder: string;
  /** Button text when ready, e.g. "Generate image" */
  actionLabel: string;
  /** Button text while a generation is running, e.g. "Generating image" */
  busyLabel: string;
  busy: boolean;
  /** False until a model has been picked; generating is disabled meanwhile */
  modelReady: boolean;
  textAreaRef?: Ref<HTMLTextAreaElement>;
}) {
  const innerRef = useRef<HTMLTextAreaElement | null>(null);
  const canSubmit = modelReady && !busy && value.trim().length > 0;

  // the box is disabled while generating, which drops focus: take it back so
  // the next prompt can be typed straight away
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) innerRef.current?.focus();
    wasBusy.current = busy;
  }, [busy]);

  const setRefs = (node: HTMLTextAreaElement | null) => {
    innerRef.current = node;
    if (typeof textAreaRef === "function") textAreaRef(node);
    else if (textAreaRef) textAreaRef.current = node;
  };

  return (
    <div className="shrink-0 w-full max-w-3xl mx-auto flex flex-col gap-vesper-3 px-vesper-6 pb-vesper-6 pt-vesper-2">
      <TextArea
        ref={setRefs}
        aria-label={label}
        height={88}
        autoFocus
        placeholder={placeholder}
        value={value}
        disabled={busy}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (canSubmit) onSubmit();
          }
        }}
      />
      <div className="flex items-center justify-between gap-vesper-4">
        <Typography
          as="span"
          variant="label-xs"
          className="text-vesper-text-tertiary"
        >
          <strong className="font-medium text-vesper-text-secondary">
            Enter
          </strong>{" "}
          to generate ·{" "}
          <strong className="font-medium text-vesper-text-secondary">
            Shift + Enter
          </strong>{" "}
          for a new line
        </Typography>
        <Button
          type="button"
          size="md"
          disabled={!canSubmit}
          iconLeft={busy && <Spinner className="animate-spin" />}
          onClick={onSubmit}
        >
          {busy ? busyLabel : modelReady ? actionLabel : "Waiting for a model"}
        </Button>
      </div>
    </div>
  );
}
