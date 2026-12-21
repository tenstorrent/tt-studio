// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import axios from "axios";
import { addToast } from "@tenstorrent/vesper/toast";
import {
  describeCameraError,
  describeRequestError,
} from "@/src/vesper/utils/errors";

export const RECOGNITION_THRESHOLD = 0.65;
export const REDIRECT_DELAY_SECONDS = 5;

export interface FaceDetection {
  /** [x1, y1, x2, y2] in video pixels */
  box?: number[];
  bbox?: number[];
  identity: string;
  similarity: number;
  confidence?: number;
}

export interface VerifiedUser {
  name: string;
  similarity: number;
}

/**
 * Everything the face recognition page does: runs the camera, sends frames to
 * the model as fast as it answers, keeps the list of enrolled faces, and hands
 * a recognised person on to the Voice Agent.
 */
export function useFaceRecognition(modelID: string | null) {
  const navigate = useNavigate();
  // Camera & recognition state
  const [isCameraOn, setIsCameraOn] = useState(false);
  const [isLiveMode, setIsLiveMode] = useState(false);
  const [detections, setDetections] = useState<FaceDetection[]>([]);
  const [inferenceMs, setInferenceMs] = useState<number | null>(null);
  const [recognitionError, setRecognitionError] = useState<string | null>(null);
  // Registration state
  const [registeredFaces, setRegisteredFaces] = useState<string[]>([]);
  const [newFaceName, setNewFaceName] = useState("");
  const [isRegistering, setIsRegistering] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  // Verified face & auto-redirect state
  const [verifiedUser, setVerifiedUser] = useState<VerifiedUser | null>(null);
  const [verifiedSnapshot, setVerifiedSnapshot] = useState<string | null>(null);
  const [autoRedirectCountdown, setAutoRedirectCountdown] = useState<
    number | null
  >(null);
  const verifiedUserRef = useRef<VerifiedUser | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const isLiveRef = useRef(false);
  const processingRef = useRef(false);

  // Fetch registered faces
  const fetchRegisteredFaces = useCallback(async () => {
    if (!modelID) return;
    try {
      const response = await axios.get(
        `/models-api/face-recognition/faces/?deploy_id=${modelID}`
      );
      setRegisteredFaces(response.data.faces || []);
    } catch (error) {
      console.error("Failed to fetch registered faces:", error);
    }
  }, [modelID]);
  useEffect(() => {
    fetchRegisteredFaces();
  }, [fetchRegisteredFaces]);

  // Start camera and recognition
  const startCamera = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { width: 640, height: 480, facingMode: "user" },
      });
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        streamRef.current = stream;
        setIsCameraOn(true);
        // Start recognition after a short delay
        setTimeout(() => {
          isLiveRef.current = true;
          setIsLiveMode(true);
        }, 500);
      } else {
        // the page went away while the browser asked for permission
        stream.getTracks().forEach((track) => track.stop());
      }
    } catch (error) {
      addToast({
        variant: "danger",
        content: `Failed to access camera: ${describeCameraError(error)}`,
      });
      console.error(error);
    }
  }, []);

  // Stop camera
  const stopCamera = useCallback(() => {
    isLiveRef.current = false;
    setIsLiveMode(false);
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    setIsCameraOn(false);
    setDetections([]);
  }, []);

  // Auto-start camera on mount (with delay to ensure DOM is ready)
  useEffect(() => {
    if (modelID) {
      const timer = setTimeout(() => {
        startCamera();
      }, 500);
      return () => {
        clearTimeout(timer);
        stopCamera();
      };
    }
  }, [modelID, startCamera, stopCamera]);

  // Dismiss the verified-user overlay and cancel auto-redirect
  const dismissVerification = useCallback(() => {
    verifiedUserRef.current = null;
    setVerifiedUser(null);
    setVerifiedSnapshot(null);
    setAutoRedirectCountdown(null);
  }, []);

  // Navigate immediately to voice agent
  const goToVoiceAgent = useCallback(
    (user: VerifiedUser) => {
      navigate("/voice-agent", {
        state: {
          recognizedUser: user.name,
          recognizedSimilarity: user.similarity,
        },
      });
    },
    [navigate]
  );

  // Run recognition
  const runRecognition = useCallback(
    async (imageBlob: Blob) => {
      if (!modelID) return;
      const formData = new FormData();
      formData.append("deploy_id", modelID);
      formData.append("image", imageBlob, "frame.jpg");
      try {
        const response = await axios.post(
          "/models-api/face-recognition/recognize/",
          formData,
          { headers: { "Content-Type": "multipart/form-data" } }
        );
        const faces: FaceDetection[] = response.data.faces || [];
        setDetections(faces);
        setInferenceMs(response.data.inference_ms);
        setRecognitionError(null);
        // Trigger verified-user flow on first high-confidence known face
        if (!verifiedUserRef.current) {
          const verified = faces.find(
            (d) =>
              d.identity &&
              d.identity !== "Unknown" &&
              d.similarity >= RECOGNITION_THRESHOLD
          );
          if (verified) {
            const user = {
              name: verified.identity,
              similarity: verified.similarity,
            };
            verifiedUserRef.current = user;
            // Capture face snapshot from current video frame
            if (videoRef.current && canvasRef.current) {
              const snapCanvas = canvasRef.current;
              const video = videoRef.current;
              snapCanvas.width = video.videoWidth;
              snapCanvas.height = video.videoHeight;
              const ctx = snapCanvas.getContext("2d");
              if (ctx) {
                ctx.drawImage(video, 0, 0);
                setVerifiedSnapshot(snapCanvas.toDataURL("image/jpeg", 0.85));
              }
            }
            setVerifiedUser(user);
          }
        }
      } catch (error) {
        console.error("Recognition failed:", error);
        setRecognitionError(describeRequestError(error));
      }
    },
    [modelID]
  );

  // Recognition loop
  const processFrame = useCallback(async () => {
    if (!isLiveRef.current || processingRef.current || !videoRef.current)
      return;
    processingRef.current = true;
    try {
      const canvas = canvasRef.current;
      const video = videoRef.current;
      if (!canvas || !video) return;
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(video, 0, 0);
      const blob = await new Promise<Blob | null>((resolve) => {
        canvas.toBlob((b) => resolve(b), "image/jpeg", 0.8);
      });
      if (blob) {
        await runRecognition(blob);
      }
    } catch (error) {
      console.error("Error processing frame:", error);
    } finally {
      processingRef.current = false;
      if (isLiveRef.current) {
        requestAnimationFrame(processFrame);
      }
    }
  }, [runRecognition]);

  // Start processing when live mode enabled
  useEffect(() => {
    if (isLiveMode && isCameraOn) {
      processFrame();
    }
  }, [isLiveMode, isCameraOn, processFrame]);

  // Start countdown when a verified user is detected
  useEffect(() => {
    if (!verifiedUser) return;
    setAutoRedirectCountdown(REDIRECT_DELAY_SECONDS);
    const interval = setInterval(() => {
      setAutoRedirectCountdown((prev) => {
        if (prev === null || prev <= 1) {
          clearInterval(interval);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, [verifiedUser]);

  // Auto-navigate when countdown reaches zero
  useEffect(() => {
    if (autoRedirectCountdown === 0 && verifiedUser) {
      goToVoiceAgent(verifiedUser);
    }
  }, [autoRedirectCountdown, verifiedUser, goToVoiceAgent]);

  // Register a face from a photo or from the current frame
  const register = async (image: Blob, fileName?: string) => {
    if (!modelID) return false;
    setIsRegistering(true);
    try {
      const formData = new FormData();
      formData.append("deploy_id", modelID);
      formData.append("name", newFaceName.trim());
      if (fileName) formData.append("image", image, fileName);
      else formData.append("image", image);
      await axios.post("/models-api/face-recognition/register/", formData, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      addToast({
        variant: "success",
        content: `Registered: ${newFaceName.trim()}`,
        timeout: 4000,
      });
      setNewFaceName("");
      fetchRegisteredFaces();
      return true;
    } catch (error: unknown) {
      addToast({
        variant: "danger",
        content: describeRequestError(error, "Registration failed"),
      });
      return false;
    } finally {
      setIsRegistering(false);
    }
  };

  // Register face from file
  const registerFace = async () => {
    if (!modelID || !newFaceName.trim() || !selectedFile) {
      addToast({
        variant: "warning",
        content: "Please enter a name and select an image",
        timeout: 5000,
      });
      return;
    }
    if (await register(selectedFile)) setSelectedFile(null);
  };

  // Register face from current frame
  const registerFromCamera = async () => {
    if (
      !modelID ||
      !newFaceName.trim() ||
      !videoRef.current ||
      !canvasRef.current
    ) {
      addToast({
        variant: "warning",
        content: "Please enter a name first",
        timeout: 5000,
      });
      return;
    }
    const canvas = canvasRef.current;
    const video = videoRef.current;
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0);

    canvas.toBlob(
      (blob) => {
        if (blob) void register(blob, "capture.jpg");
      },
      "image/jpeg",
      0.9
    );
  };

  // Delete face
  const deleteFace = async (name: string) => {
    if (!modelID) return;
    try {
      await axios.delete(
        `/models-api/face-recognition/faces/${name}/?deploy_id=${modelID}`
      );
      addToast({
        variant: "success",
        content: `Deleted: ${name}`,
        timeout: 4000,
      });
      fetchRegisteredFaces();
    } catch {
      addToast({ variant: "danger", content: "Failed to delete face" });
    }
  };

  return {
    videoRef,
    canvasRef,
    isCameraOn,
    isLiveMode,
    detections,
    inferenceMs,
    recognitionError,
    registeredFaces,
    newFaceName,
    setNewFaceName,
    isRegistering,
    selectedFile,
    setSelectedFile,
    verifiedUser,
    verifiedSnapshot,
    autoRedirectCountdown,
    startCamera,
    stopCamera,
    dismissVerification,
    goToVoiceAgent,
    fetchRegisteredFaces,
    registerFace,
    registerFromCamera,
    deleteFace,
  };
}
