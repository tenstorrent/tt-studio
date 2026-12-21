// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC
import { useState, useRef, useCallback, useEffect } from "react";
import { startCapture, stopCapture, sendSnapshot } from "./webcam-utils";
import type { Detection, DetectionMetadata } from "./types";

export const useWebcam = (
  setDetections: (data: {
    boxes: Detection[];
    metadata: DetectionMetadata;
  }) => void,
  setLiveMode: (mode: boolean) => void,
  setIsLoading: (isLoading: boolean) => void,
  setIsStreaming: (isStreaming: boolean) => void,
  setIsCameraOn: (isCameraOn: boolean) => void,
  modelID: string,
  /** Told about camera and inference failures so the page can show them */
  onError?: (error: unknown) => void,
  /** Told when a frame was processed without a failure */
  onFrameOk?: () => void
) => {
  const [isCapturing, setIsCapturing] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const isLiveRef = useRef(false);
  const processingRef = useRef(false);
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // read by the frame loop, so picking another model takes effect mid-stream
  const modelIDRef = useRef(modelID);
  modelIDRef.current = modelID;

  const processFrame = useCallback(async () => {
    if (!isLiveRef.current || processingRef.current || !videoRef.current)
      return;

    processingRef.current = true;
    try {
      await sendSnapshot(videoRef, setDetections, modelIDRef.current);
      onFrameOk?.();
    } catch (error) {
      console.error("Error sending snapshot:", error);
      onError?.(error);
    } finally {
      processingRef.current = false;
      if (isLiveRef.current) {
        requestAnimationFrame(processFrame);
      }
    }
  }, [setDetections, onError, onFrameOk]);

  const handleStartCapture = useCallback(async () => {
    setIsCapturing(true);
    setLiveMode(true);
    setIsLoading(true);
    setIsStreaming(true);
    setIsCameraOn(true);
    isLiveRef.current = true;

    try {
      await startCapture(videoRef, setDetections, setIsLoading);
      setIsLoading(false);
      processFrame();
    } catch (error) {
      console.error("Error accessing webcam:", error);
      setIsLoading(false);
      isLiveRef.current = false;
      // fall back to the start state instead of an empty video
      setIsCapturing(false);
      setLiveMode(false);
      setIsStreaming(false);
      setIsCameraOn(false);
      onError?.(error);
    }
  }, [
    setDetections,
    setLiveMode,
    setIsLoading,
    setIsStreaming,
    setIsCameraOn,
    processFrame,
    onError,
  ]);

  const handleStopCapture = useCallback(() => {
    setIsCapturing(false);
    setLiveMode(false);
    setIsStreaming(false);
    setIsCameraOn(false);
    stopCapture(videoRef);
    if (intervalRef.current !== null) {
      clearInterval(intervalRef.current);
      intervalRef.current = null;
    }

    isLiveRef.current = false;
    // Reset detections
    setDetections({
      boxes: [],
      metadata: { width: 0, height: 0, inferenceTime: 0 },
    });
  }, [setLiveMode, setIsStreaming, setIsCameraOn, setDetections]);

  useEffect(() => {
    return () => {
      handleStopCapture();
    };
  }, [handleStopCapture]);

  return { isCapturing, handleStartCapture, handleStopCapture, videoRef };
};
