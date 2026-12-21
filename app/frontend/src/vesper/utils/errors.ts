// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { getErrorMessage } from "@/src/utils/errors";

/**
 * The backend's own reason for a failed request, when it gave one. Otherwise
 * `fallback`, or the error's own message.
 */
export function describeRequestError(err: unknown, fallback?: string): string {
  if (axios.isAxiosError(err)) {
    const data: unknown = err.response?.data;
    if (data && typeof data === "object" && "error" in data) {
      const reason = (data as { error?: unknown }).error;
      if (typeof reason === "string" && reason) return reason;
    }
  }
  return fallback ?? getErrorMessage(err);
}

/** A reason a person can act on when the browser refuses the camera. */
export function describeCameraError(err: unknown): string {
  if (typeof navigator !== "undefined" && !navigator.mediaDevices) {
    return "The camera needs a secure page: open TT-Studio over HTTPS or on localhost.";
  }
  if (err instanceof DOMException) {
    switch (err.name) {
      case "NotAllowedError":
      case "SecurityError":
        return "Camera access was blocked. Allow it in your browser's site settings and try again.";
      case "NotFoundError":
      case "OverconstrainedError":
        return "No camera was found on this device.";
      case "NotReadableError":
        return "The camera is in use by another application.";
    }
  }
  return getErrorMessage(err);
}
