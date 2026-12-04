// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Eye, Spinner } from "@tenstorrent/vesper/icons";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import {
  describeCameraError,
  describeRequestError,
} from "@/src/vesper/utils/errors";
import { useWebcam } from "../use-webcam";
import type { Detection, DetectionResult } from "../types";
import { DetectionOverlay } from "./detection-overlay";

const noop = () => undefined;

/**
 * Detect objects live: frames from the webcam are sent to the model one after
 * another and the boxes follow the video.
 */
export function WebcamSource({
  modelID,
  boxes,
  hoveredIndex,
  onHover,
  onResult,
}: {
  /** Deploy id of the picked model */
  modelID: string | null;
  boxes: Detection[];
  hoveredIndex: number | null;
  onHover(index: number | null): void;
  onResult(result: DetectionResult): void;
}) {
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleError = useCallback((err: unknown) => {
    setError(
      err instanceof DOMException || err instanceof TypeError
        ? describeCameraError(err)
        : `Detection request failed: ${describeRequestError(err)}`
    );
  }, []);
  const handleFrameOk = useCallback(() => setError(null), []);

  const { isCapturing, handleStartCapture, handleStopCapture, videoRef } =
    useWebcam(
      onResult,
      noop,
      setStarting,
      noop,
      noop,
      modelID ?? "",
      handleError,
      handleFrameOk
    );

  const start = () => {
    setError(null);
    void handleStartCapture();
  };

  return (
    <div className="flex flex-col gap-vesper-4">
      {!isCapturing && (
        <button
          type="button"
          onClick={start}
          className={cn(
            "flex flex-col items-center gap-vesper-6 px-vesper-6 py-vesper-12 rounded-vesper-4 border border-dashed text-center cursor-pointer",
            "border-vesper-border-primary bg-vesper-background-secondary",
            "transition-colors duration-vesper-fast hover:border-vesper-border-strong",
            "focus-visible:outline-none focus-visible:shadow-vesper-focus-ring"
          )}
        >
          <span className="w-8 h-8 flex items-center justify-center rounded-vesper-1 bg-vesper-tint-neutral-300">
            <Eye className="w-5 h-5 text-vesper-icon-primary" aria-hidden />
          </span>
          <span className="flex flex-col gap-vesper-2">
            <Typography
              as="span"
              variant="copy-lg"
              className="text-vesper-text-primary"
            >
              Start webcam
            </Typography>
            <Typography
              as="span"
              variant="copy-xs"
              className="text-vesper-text-secondary"
            >
              Click to activate your camera for object detection
            </Typography>
          </span>
        </button>
      )}

      {isCapturing && (
        <div className="flex items-center justify-between gap-vesper-3">
          {starting ? (
            <Typography
              variant="label-sm"
              className="flex items-center gap-vesper-2 text-vesper-text-secondary"
            >
              <Spinner className="w-4 h-4 animate-spin" />
              Starting camera
            </Typography>
          ) : (
            <StatusIndicator state="ready" label="Live" animated />
          )}
          <Button
            type="button"
            size="sm"
            variant="danger"
            onClick={handleStopCapture}
          >
            Stop capture
          </Button>
        </div>
      )}

      {/* always mounted: the camera stream is attached to it once granted */}
      <div
        className={cn(
          "relative w-full max-w-xl mx-auto",
          !isCapturing && "hidden"
        )}
      >
        <video
          ref={videoRef}
          className="block w-full h-auto rounded-vesper-1 bg-vesper-background-static-black"
          autoPlay
          playsInline
          muted
          aria-label="Webcam preview"
        />
        {isCapturing && (
          <DetectionOverlay
            detections={boxes}
            hoveredIndex={hoveredIndex}
            onHover={onHover}
          />
        )}
      </div>

      {error && (
        <Admonition variant="danger" size="sm">
          {error}
        </Admonition>
      )}
    </div>
  );
}
