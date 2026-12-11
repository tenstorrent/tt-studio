// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useState } from "react";
import { Eye, Upload } from "@tenstorrent/vesper/icons";
import {
  TabPanel,
  TabsList,
  TabsRoot,
  TabTrigger,
} from "@tenstorrent/vesper/tabs";
import { Typography } from "@tenstorrent/vesper/typography";
import { ModelToolbar } from "@/src/vesper/components/model-toolbar";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { FileSource } from "./components/file-source";
import { ResultsPanel } from "./components/results-panel";
import { WebcamSource } from "./components/webcam-source";
import type { DetectionMetadata, DetectionResult } from "./types";

type SourceTab = "file" | "webcam";

const NO_RESULT: DetectionResult = { boxes: [], metadata: null };

const EMPTY_TEXT: Record<SourceTab, string> = {
  file: "Detections for the image appear here.",
  webcam: "Live detections appear here once the webcam is on.",
};

/** A run that reports no size is the "cleared" state, not a result. */
const toResult = (data: {
  boxes: DetectionResult["boxes"];
  metadata: DetectionMetadata | null;
}): DetectionResult =>
  data.metadata && data.metadata.width > 0
    ? { boxes: data.boxes, metadata: data.metadata }
    : NO_RESULT;

export default function ObjectDetectionPage() {
  const { models, isLoading, selected, setSelectedId } = useHealthyModels([
    "object_detection",
    "cnn",
  ]);
  const [tab, setTab] = useState<SourceTab>("webcam");
  const [fileResult, setFileResult] = useState(NO_RESULT);
  const [webcamResult, setWebcamResult] = useState(NO_RESULT);
  const [hovered, setHovered] = useState<number | null>(null);

  const handleFileResult = useCallback(
    (data: Parameters<typeof toResult>[0]) => setFileResult(toResult(data)),
    []
  );
  const handleWebcamResult = useCallback(
    (data: Parameters<typeof toResult>[0]) => setWebcamResult(toResult(data)),
    []
  );

  const changeTab = (next: string) => {
    if (next !== "file" && next !== "webcam") return;
    // leaving a source drops what it found; its media unmounts with it
    setFileResult(NO_RESULT);
    setWebcamResult(NO_RESULT);
    setHovered(null);
    setTab(next);
  };

  const modelID = selected?.id ?? null;
  const result = tab === "file" ? fileResult : webcamResult;

  return (
    <div className="h-full flex flex-col text-left">
      <ModelToolbar
        models={models}
        isLoading={isLoading}
        value={modelID}
        onChange={setSelectedId}
        emptyText="No object detection model is ready."
      />
      <div className="flex-1 min-h-0 overflow-auto">
        <div className="w-full max-w-6xl mx-auto flex flex-col gap-vesper-8 px-vesper-6 py-vesper-8">
          <header className="flex flex-col gap-vesper-2">
            <Typography
              as="h2"
              variant="heading-md"
              className="text-vesper-text-primary"
            >
              Object Detection
            </Typography>
            <Typography
              variant="copy-md"
              className="text-vesper-text-secondary"
            >
              Find and label objects in an image or a live webcam feed with a
              deployed detection model
            </Typography>
          </header>

          <TabsRoot value={tab} onValueChange={changeTab}>
            <div className="grid items-start gap-vesper-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
              <section className="flex flex-col gap-vesper-6 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary">
                <TabsList aria-label="Image source">
                  <TabTrigger value="file" icon={<Upload />}>
                    File upload
                  </TabTrigger>
                  <TabTrigger value="webcam" icon={<Eye />}>
                    Webcam
                  </TabTrigger>
                </TabsList>
                <TabPanel value="file">
                  <FileSource
                    modelID={modelID}
                    boxes={fileResult.boxes}
                    hoveredIndex={hovered}
                    onHover={setHovered}
                    onResult={handleFileResult}
                  />
                </TabPanel>
                <TabPanel value="webcam">
                  <WebcamSource
                    modelID={modelID}
                    boxes={webcamResult.boxes}
                    hoveredIndex={hovered}
                    onHover={setHovered}
                    onResult={handleWebcamResult}
                  />
                </TabPanel>
              </section>

              <ResultsPanel
                result={result}
                hoveredIndex={hovered}
                onHover={setHovered}
                emptyText={EMPTY_TEXT[tab]}
              />
            </div>
          </TabsRoot>
        </div>
      </div>
    </div>
  );
}
