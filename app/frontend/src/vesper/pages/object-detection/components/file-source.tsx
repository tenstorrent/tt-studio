// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState } from "react";
import { useDropzone } from "react-dropzone";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Close, Spinner, Upload } from "@tenstorrent/vesper/icons";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { describeRequestError } from "@/src/vesper/utils/errors";
import { runInference } from "../run-inference";
import type { Detection, DetectionResult } from "../types";
import { DetectionOverlay } from "./detection-overlay";

const NO_RESULT: DetectionResult = { boxes: [], metadata: null };

/**
 * Upload a picture (drop it or browse) and detect the objects in it. The
 * picture is sent to the model as soon as it is added, and again if the model
 * is switched.
 */
export function FileSource({
  modelID,
  boxes,
  hoveredIndex,
  onHover,
  onResult,
}: {
  /** Deploy id of the picked model, or null to use the cloud endpoint */
  modelID: string | null;
  boxes: Detection[];
  hoveredIndex: number | null;
  onHover(index: number | null): void;
  onResult(result: DetectionResult): void;
}) {
  const [image, setImage] = useState<{ file: File; url: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // bumped to send the same picture again
  const [attempt, setAttempt] = useState(0);
  const imageRef = useRef<HTMLImageElement>(null);

  // release the previous picture's object URL
  useEffect(
    () => () => {
      if (image) URL.revokeObjectURL(image.url);
    },
    [image]
  );

  useEffect(() => {
    const element = imageRef.current;
    if (!image || !element) return;
    let cancelled = false;
    setBusy(true);
    setError(null);
    const run = async () => {
      try {
        // the picture's real size is needed to report it, so wait for it
        if (!element.complete) await element.decode().catch(() => undefined);
        await runInference(
          { deploy_id: modelID, imageSource: image.file },
          element,
          (data) => {
            if (!cancelled) onResult(data);
          }
        );
      } catch (err) {
        if (cancelled) return;
        onResult(NO_RESULT);
        setError(describeRequestError(err));
      } finally {
        if (!cancelled) setBusy(false);
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, [image, modelID, attempt, onResult]);

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    accept: { "image/*": [] },
    multiple: false,
    noClick: true,
    noKeyboard: true,
    onDropAccepted: (accepted) => {
      const file = accepted[0];
      if (file) setImage({ file, url: URL.createObjectURL(file) });
    },
    onDropRejected: (rejections) =>
      addToast({
        variant: "warning",
        content: `Not an image: ${rejections.map((r) => r.file.name).join(", ")}`,
        timeout: 6000,
      }),
  });

  const remove = () => {
    setImage(null);
    setBusy(false);
    setError(null);
    onHover(null);
    onResult(NO_RESULT);
  };

  if (!image) {
    return (
      <div
        {...getRootProps()}
        className={cn(
          "flex flex-col items-center gap-vesper-6 px-vesper-6 py-vesper-12 rounded-vesper-4 border border-dashed text-center",
          "bg-vesper-background-secondary transition-colors duration-vesper-fast",
          isDragActive
            ? "border-vesper-border-accent-base bg-vesper-background-accent-subtle"
            : "border-vesper-border-primary"
        )}
      >
        <input {...getInputProps()} aria-label="Upload an image" />
        <span className="w-8 h-8 flex items-center justify-center rounded-vesper-1 bg-vesper-tint-neutral-300">
          <Upload className="w-5 h-5 text-vesper-icon-primary" aria-hidden />
        </span>
        <div className="flex flex-col gap-vesper-2">
          <Typography variant="copy-lg" className="text-vesper-text-primary">
            {isDragActive ? "Drop to detect objects" : "Drag and drop an image"}
          </Typography>
          <Typography variant="copy-xs" className="text-vesper-text-secondary">
            Objects are detected as soon as the image is added.
          </Typography>
        </div>
        <Button type="button" variant="subtle" onClick={open}>
          Choose an image
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-vesper-4">
      <div className="flex items-center justify-between gap-vesper-3">
        <Typography
          variant="label-sm-mono"
          className="truncate text-vesper-text-secondary"
        >
          {image.file.name}
        </Typography>
        <Button
          type="button"
          size="sm"
          variant="subtle"
          iconLeft={<Close />}
          onClick={remove}
        >
          Remove image
        </Button>
      </div>
      {error && (
        <Admonition
          variant="danger"
          size="sm"
          cta={{
            children: "Try again",
            onClick: () => setAttempt((n) => n + 1),
          }}
        >
          Couldn't detect objects: {error}
        </Admonition>
      )}
      <div className="flex justify-center p-vesper-4 rounded-vesper-2 bg-vesper-tint-neutral-100">
        <div className="relative max-w-full">
          <img
            ref={imageRef}
            src={image.url}
            alt={`Uploaded: ${image.file.name}`}
            className="block max-w-full max-h-[32rem] w-auto h-auto rounded-vesper-1"
          />
          <DetectionOverlay
            detections={boxes}
            hoveredIndex={hoveredIndex}
            onHover={onHover}
          />
          {busy && (
            <div className="absolute inset-0 flex items-center justify-center gap-vesper-2 rounded-vesper-1 bg-vesper-background-primary/70">
              <Spinner className="w-4 h-4 animate-spin text-vesper-icon-primary" />
              <Typography
                variant="label-sm"
                className="text-vesper-text-primary"
              >
                Detecting objects
              </Typography>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
