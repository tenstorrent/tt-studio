// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useState, type RefObject } from "react";
import { Link } from "react-router-dom";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { ArrowRight, Eye, Microphone } from "@tenstorrent/vesper/icons";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import {
  REDIRECT_DELAY_SECONDS,
  type FaceDetection,
  type VerifiedUser,
} from "../use-face-recognition";

const DEFAULT_ASPECT = 4 / 3;

/** Corner marks of a face box, one per corner. */
const CORNERS = [
  "top-0 left-0 border-t-[3px] border-l-[3px]",
  "top-0 right-0 border-t-[3px] border-r-[3px]",
  "bottom-0 left-0 border-b-[3px] border-l-[3px]",
  "bottom-0 right-0 border-b-[3px] border-r-[3px]",
];

function FaceBoxes({
  detections,
  videoSize,
}: {
  detections: FaceDetection[];
  videoSize: { width: number; height: number };
}) {
  if (!videoSize.width || !videoSize.height) return null;
  return (
    <div className="absolute inset-0 pointer-events-none">
      {detections.map((detection, index) => {
        const box = detection.box || detection.bbox;
        if (!box || !Array.isArray(box) || box.length < 4) return null;
        const [x1, y1, x2, y2] = box;
        const known = !!detection.identity && detection.identity !== "Unknown";
        const similarity =
          typeof detection.similarity === "number" ? detection.similarity : 0;
        // keep the name tag inside the picture when the face is at the top
        const tagBelow = y1 / videoSize.height < 0.1;
        return (
          <div
            key={index}
            data-testid="face-box"
            className="absolute"
            style={{
              left: `${(x1 / videoSize.width) * 100}%`,
              top: `${(y1 / videoSize.height) * 100}%`,
              width: `${((x2 - x1) / videoSize.width) * 100}%`,
              height: `${((y2 - y1) / videoSize.height) * 100}%`,
            }}
          >
            {CORNERS.map((corner) => (
              <span
                key={corner}
                className={cn(
                  "absolute w-4 h-4",
                  corner,
                  known
                    ? "border-vesper-border-accent-base"
                    : "border-vesper-border-error-base"
                )}
              />
            ))}
            <Typography
              as="span"
              variant="label-xxs-bold"
              className={cn(
                "absolute left-0 whitespace-nowrap px-vesper-2 py-vesper-half rounded-vesper-1 text-vesper-text-on-color",
                tagBelow ? "top-full mt-vesper-1" : "bottom-full mb-vesper-1",
                known
                  ? "bg-vesper-background-accent-base"
                  : "bg-vesper-background-error-base"
              )}
            >
              {known ? detection.identity : "Unidentified"} ·{" "}
              {(similarity * 100).toFixed(1)}%
            </Typography>
          </div>
        );
      })}
    </div>
  );
}

function VerifiedOverlay({
  user,
  snapshot,
  countdown,
  onProceed,
  onDismiss,
}: {
  user: VerifiedUser;
  snapshot: string | null;
  countdown: number | null;
  onProceed(): void;
  onDismiss(): void;
}) {
  return (
    <div
      role="dialog"
      aria-label="Identity confirmed"
      className="absolute inset-0 z-10 flex items-center justify-center p-vesper-4 bg-vesper-background-static-black/70"
    >
      <div className="w-full max-w-xs flex flex-col items-center gap-vesper-4 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary text-center">
        <div className="w-20 h-20 shrink-0 overflow-hidden rounded-full border-2 border-vesper-border-accent-base bg-vesper-tint-neutral-300">
          {snapshot ? (
            <img
              src={snapshot}
              alt="Captured face"
              className="w-full h-full object-cover"
            />
          ) : (
            <span className="w-full h-full flex items-center justify-center">
              <Typography
                as="span"
                variant="heading-md"
                className="text-vesper-text-accent"
              >
                {user.name.charAt(0).toUpperCase()}
              </Typography>
            </span>
          )}
        </div>
        <div className="flex flex-col gap-vesper-1">
          <Typography
            as="h3"
            variant="heading-xs"
            className="text-vesper-text-primary"
          >
            Identity confirmed
          </Typography>
          <Typography variant="copy-md" className="text-vesper-text-primary">
            {user.name}
          </Typography>
          <Typography variant="copy-xs" className="text-vesper-text-secondary">
            Match confidence {(user.similarity * 100).toFixed(1)}%
          </Typography>
        </div>
        <div className="w-full flex flex-col gap-vesper-2">
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            Opening the Voice Agent in{" "}
            <strong className="font-medium text-vesper-text-primary">
              {countdown ?? REDIRECT_DELAY_SECONDS}s
            </strong>
          </Typography>
          <ProgressBar
            size="sm"
            animated
            value={
              countdown !== null
                ? (countdown / REDIRECT_DELAY_SECONDS) * 100
                : 100
            }
            aria-label="Time until the Voice Agent opens"
          />
        </div>
        <div className="w-full flex gap-vesper-3">
          <Button
            type="button"
            className="flex-1"
            iconLeft={<Microphone />}
            iconRight={<ArrowRight />}
            onClick={onProceed}
          >
            Proceed
          </Button>
          <Button
            type="button"
            variant="subtle"
            className="flex-1"
            onClick={onDismiss}
          >
            Dismiss
          </Button>
        </div>
      </div>
    </div>
  );
}

/** The live camera with a box around every face the model recognises. */
export function CameraPanel({
  videoRef,
  canvasRef,
  isCameraOn,
  isLiveMode,
  detections,
  inferenceMs,
  recognitionError,
  verifiedUser,
  verifiedSnapshot,
  autoRedirectCountdown,
  onStart,
  onStop,
  onProceed,
  onDismiss,
}: {
  videoRef: RefObject<HTMLVideoElement | null>;
  canvasRef: RefObject<HTMLCanvasElement | null>;
  isCameraOn: boolean;
  isLiveMode: boolean;
  detections: FaceDetection[];
  inferenceMs: number | null;
  recognitionError: string | null;
  verifiedUser: VerifiedUser | null;
  verifiedSnapshot: string | null;
  autoRedirectCountdown: number | null;
  onStart(): void;
  onStop(): void;
  onProceed(user: VerifiedUser): void;
  onDismiss(): void;
}) {
  // the camera decides the picture's shape; boxes are placed in its pixels
  const [videoSize, setVideoSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    const read = () =>
      setVideoSize({ width: video.videoWidth, height: video.videoHeight });
    video.addEventListener("loadedmetadata", read);
    video.addEventListener("resize", read);
    return () => {
      video.removeEventListener("loadedmetadata", read);
      video.removeEventListener("resize", read);
    };
  }, [videoRef]);

  const aspect =
    videoSize.width && videoSize.height
      ? videoSize.width / videoSize.height
      : DEFAULT_ASPECT;
  const scanning = isLiveMode && isCameraOn;

  return (
    <section
      aria-label="Camera"
      className="flex flex-col gap-vesper-4 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary"
    >
      <div className="flex flex-wrap items-center justify-between gap-vesper-3">
        <div className="flex items-center gap-vesper-4">
          <StatusIndicator
            state={scanning ? "ready" : "queued"}
            label={scanning ? "Scanning" : "Ready"}
            animated={scanning}
          />
          {inferenceMs && scanning && (
            <Typography
              variant="label-xs-mono"
              className="tabular-nums text-vesper-text-tertiary"
            >
              {(1000 / inferenceMs).toFixed(1)} fps
            </Typography>
          )}
        </div>
        <div className="flex items-center gap-vesper-3">
          <TextButton
            as={Link}
            to="/voice-agent"
            size="sm"
            variant="subtle"
            iconRight={<ArrowRight />}
          >
            Skip
          </TextButton>
          {isCameraOn ? (
            <Button type="button" size="sm" variant="danger" onClick={onStop}>
              Stop camera
            </Button>
          ) : (
            <Button type="button" size="sm" onClick={onStart}>
              Start camera
            </Button>
          )}
        </div>
      </div>

      <div
        className="relative w-full overflow-hidden rounded-vesper-2 bg-vesper-background-static-black"
        style={{ aspectRatio: aspect }}
      >
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          aria-label="Camera preview"
          className="w-full h-full object-contain"
        />
        <canvas ref={canvasRef} className="hidden" />
        {scanning && (
          <FaceBoxes detections={detections} videoSize={videoSize} />
        )}
        {!isCameraOn && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-vesper-4 text-center">
            <span className="w-8 h-8 flex items-center justify-center rounded-vesper-1 bg-vesper-alpha-white-200">
              <Eye
                className="w-5 h-5 text-vesper-text-static-white"
                aria-hidden
              />
            </span>
            <Typography
              variant="copy-sm"
              className="text-vesper-text-static-white"
            >
              The camera is off
            </Typography>
            <Button type="button" size="sm" onClick={onStart}>
              Start camera
            </Button>
          </div>
        )}
        {isCameraOn &&
          isLiveMode &&
          detections.length === 0 &&
          !verifiedUser && (
            <div className="absolute bottom-0 inset-x-0 flex items-center justify-center px-vesper-4 py-vesper-3 pointer-events-none bg-vesper-background-static-black/70">
              <Typography
                variant="label-sm"
                className="text-vesper-text-static-white"
              >
                Position a face in the frame
              </Typography>
            </div>
          )}
        {verifiedUser && (
          <VerifiedOverlay
            user={verifiedUser}
            snapshot={verifiedSnapshot}
            countdown={autoRedirectCountdown}
            onProceed={() => onProceed(verifiedUser)}
            onDismiss={onDismiss}
          />
        )}
      </div>

      {recognitionError && (
        <Admonition variant="danger" size="sm">
          Recognition request failed: {recognitionError}
        </Admonition>
      )}
    </section>
  );
}
