// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** One detected object. Coordinates are fractions (0-1) of the image size. */
export interface Detection {
  xmin: number;
  ymin: number;
  xmax: number;
  ymax: number;
  confidence: number;
  class: number;
  name: string;
}

export interface DetectionMetadata {
  width: number;
  height: number;
  inferenceTime: number;
}

export interface DetectionResult {
  boxes: Detection[];
  metadata: DetectionMetadata | null;
}

export interface InferenceRequest {
  deploy_id: string | null;
  imageSource: Blob | File;
}
